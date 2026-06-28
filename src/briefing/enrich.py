"""URL 补全: 访问 plap 公告页 → 提取预算/最高限价 → 回填到 brief。

背景:
    Claude 看不到 URL 后面的实际网页, 所以"预算金额"/"最高限价"经常填空。
    本模块在 fill_info_template 之前访问每个项目的 URL, 抽出"预算/限价",
    覆盖 Claude 输出里的空字段 (不覆盖 Claude 已经填的, 避免误改)。

提取策略:
    预算金额 (万元):
        找含 "预算金额（万元）" 表头的 <table>, 累加第 5 列 (index 4) 的所有包预算
        格式化为 "¥XX.XX万" (如 "¥38.60万")
    最高限价 (元):
        找 "最高限价" 关键词后第一个 "X,XXX,XXX.XX 元" 或 "X.XX 万元"
        元 → 万 除以 10000, 格式化为 "¥XX.XX万"

并发:
    默认 8 并发, 单页 timeout 15s
缓存:
    不做磁盘缓存 — 每次 run 重新拉 (URL 是新的也没事, archive 的 url 经常有新条目)
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Iterable

import httpx
from bs4 import BeautifulSoup

from .models import Brief, IntentTenderItem, PurchaseTenderItem

log = logging.getLogger("briefing.enrich")


# ============================================================
# 单 URL 提取
# ============================================================

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.plap.mil.cn/",
}


def _fetch_html(url: str, timeout: float = 15.0) -> str:
    """同步 GET 一页, 失败返空字符串 (不让 enrich 阶段 crash 主流程)。"""
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as c:
            r = c.get(url, headers=_HEADERS)
            if r.status_code == 200 and "html" in r.headers.get("content-type", ""):
                return r.text
    except Exception as e:  # noqa: BLE001
        log.warning("抓取失败 %s: %s", url[:80], type(e).__name__)
    return ""


def _extract_budget_wan(html: str) -> str:
    """从 plap 网页抽 预算金额(万元), 累加多包, 格式化为 '¥XX.XX万'。

    返回 "" 表示未找到。
    """
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    pc = soup.find("div", id="print-content") or soup
    tables = pc.find_all("table")
    for tbl in tables:
        rows = tbl.find_all("tr")
        if len(rows) < 2:
            continue
        # 找 header 中含"预算金额"的列
        header_cells = [c.get_text(strip=True) for c in rows[0].find_all(["td", "th"])]
        if not any("预算" in h for h in header_cells):
            continue
        # 优先匹配 "预算金额（万元）", 没有就取第一个含"预算"的列
        bi = None
        for i, h in enumerate(header_cells):
            if "预算金额" in h and "万" in h:
                bi = i
                break
        if bi is None:
            for i, h in enumerate(header_cells):
                if "预算" in h:
                    bi = i
                    break
        if bi is None:
            continue
        # 累加数据行
        total = 0.0
        for row in rows[1:]:
            cells = [c.get_text(strip=True) for c in row.find_all(["td", "th"])]
            if bi >= len(cells):
                continue
            raw = cells[bi].replace(",", "").replace("，", "").strip()
            # 抽首个数字 (允许 "3.00 万元" "3" "3.0" "¥3" 等)
            m = re.search(r"\d+(?:\.\d+)?", raw)
            if not m:
                continue
            try:
                v = float(m.group(0))
            except ValueError:
                continue
            # 合理范围: 0.1 ~ 100000 (万元), 排除 0
            if 0.1 <= v <= 100_000:
                total += v
        if total > 0:
            return f"¥{total:.2f}万"
    return ""


def _extract_max_price_wan(html: str) -> str:
    """从 plap 网页抽 最高限价, 转 万元, 格式化为 '¥XX.XX万'。

    返回 "" 表示未找到或"不涉及"。
    """
    if not html:
        return ""
    # 抽 print-content 范围 (避免 footer/侧栏的"最高限价"误匹配)
    m = re.search(
        r'<div[^>]*id="print-content"[^>]*>(.+?)</div>\s*</div>\s*<div',
        html, re.S,
    )
    body = m.group(1) if m else html

    # 找 "最高限价" 后 800 字符
    for m in re.finditer(r"最高限价", body):
        chunk = body[m.start():m.start() + 800]
        # 优先: "X,XXX,XXX.XX 元" (元 单位)
        m1 = re.search(r"([\d,]+\.\d+)\s*元", chunk)
        if m1:
            val = float(m1.group(1).replace(",", ""))
            if val >= 1:
                return f"¥{val / 10000:.2f}万"
        # 备选: "X.XX 万元"
        m2 = re.search(r"([\d.]+)\s*万元", chunk)
        if m2:
            val = float(m2.group(1))
            if val >= 0.01:
                return f"¥{val:.2f}万"
        # 备选: 整数 元 (如 "923 万元")
        m3 = re.search(r"([\d,]+)\s*元", chunk)
        if m3:
            val = float(m3.group(1).replace(",", ""))
            if val >= 100:  # 排除 1-99 的非金额数字
                return f"¥{val / 10000:.2f}万"
    return ""


def enrich_one(url: str) -> tuple[str, str]:
    """访问单 URL, 返回 (预算, 最高限价)。任一空字符串表示未找到。"""
    html = _fetch_html(url)
    if not html:
        return "", ""
    return _extract_budget_wan(html), _extract_max_price_wan(html)


# ============================================================
# 异步并发 (用于 brief 级 enrich)
# ============================================================

async def _enrich_one_async(
    client: httpx.AsyncClient, url: str,
) -> tuple[str, str]:
    """异步版 enrich_one, 复用 client。"""
    try:
        r = await client.get(url, headers=_HEADERS, timeout=15.0)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return "", ""
        html = r.text
    except Exception as e:  # noqa: BLE001
        log.warning("抓取失败 %s: %s", url[:80], type(e).__name__)
        return "", ""
    return _extract_budget_wan(html), _extract_max_price_wan(html)


async def _enrich_urls_async(
    urls: list[str], concurrency: int = 8,
) -> dict[str, tuple[str, str]]:
    """并发访问多个 URL, 返回 {url: (budget, max_price)}。"""
    if not urls:
        return {}
    sem = asyncio.Semaphore(concurrency)
    results: dict[str, tuple[str, str]] = {}

    async def _one(client, url):
        async with sem:
            return url, await _enrich_one_async(client, url)

    async with httpx.AsyncClient(
        timeout=20.0, follow_redirects=True, limits=httpx.Limits(
            max_connections=concurrency,
        ),
    ) as client:
        tasks = [_one(client, u) for u in urls]
        for fut in asyncio.as_completed(tasks):
            url, pair = await fut
            results[url] = pair
    return results


# ============================================================
# Brief 级补全 (主入口)
# ============================================================

def _collect_urls(brief: Brief) -> list[str]:
    """从 brief 收集所有 plap URL (intent + purchase)。"""
    urls: list[str] = []
    for t in brief.intent_tenders:
        if t.source_platform and "军采" in t.source_platform and getattr(t, "url", None):
            urls.append(t.url)
    for t in brief.purchase_tenders:
        if t.source_platform and "军采" in t.source_platform and getattr(t, "url", None):
            urls.append(t.url)
    return list(dict.fromkeys(urls))   # 去重保序


def _apply_to_intent(
    items: list[IntentTenderItem],
    extracted: dict[str, tuple[str, str]],
) -> int:
    """回填 intent_tenders 的 budget (Claude 填空的才补, 不覆盖)。返回补全条数。"""
    n = 0
    for it in items:
        if not it.url or it.url not in extracted:
            continue
        budget, _ = extracted[it.url]
        if budget and not it.budget:
            it.budget = budget
            n += 1
    return n


def _apply_to_purchase(
    items: list[PurchaseTenderItem],
    extracted: dict[str, tuple[str, str]],
) -> int:
    """回填 purchase_tenders 的 max_price (同上规则)。返回补全条数。"""
    n = 0
    for it in items:
        if not it.url or it.url not in extracted:
            continue
        _, max_price = extracted[it.url]
        if max_price and not it.max_price:
            it.max_price = max_price
            n += 1
    return n


async def enrich_brief(brief: Brief, concurrency: int = 8) -> dict:
    """访问 brief 中所有 plap 项目的 URL, 补全 budget / max_price。

    只填空, 不覆盖 Claude 已填的值 (避免误改)。

    async: 在已有的 event loop 内运行 (如 pipeline._run_async), 避免嵌套 asyncio.run 报错。
    同步 fallback: 调用方在 sync 上下文 (如 __main__) 可用 enrich_brief_sync。
    """
    urls = _collect_urls(brief)
    log.info("enrich: 收集到 %d 个唯一 plap URL 待访问", len(urls))
    if not urls:
        return {"urls": 0, "filled_intent": 0, "filled_purchase": 0}

    extracted = await _enrich_urls_async(urls, concurrency=concurrency)
    log.info("enrich: 完成 %d 个 URL 的解析", len(extracted))

    fi = _apply_to_intent(brief.intent_tenders, extracted)
    fp = _apply_to_purchase(brief.purchase_tenders, extracted)
    log.info("enrich: 补全 budget=%d, max_price=%d", fi, fp)
    return {
        "urls": len(urls),
        "filled_intent": fi,
        "filled_purchase": fp,
    }


def enrich_brief_sync(brief: Brief, concurrency: int = 8) -> dict:
    """sync 包装: 在 sync 上下文 (如 __main__ 脚本) 用, 内部调 asyncio.run。

    管道 (pipeline) 里请直接 await enrich_brief, 不要用这个。
    """
    try:
        asyncio.get_running_loop()
        # 若调用方已在 event loop 中, 给出明确错误
        raise RuntimeError(
            "enrich_brief_sync called from a running event loop; "
            "use 'await enrich_brief(brief)' instead."
        )
    except RuntimeError as e:
        if "no running event loop" in str(e).lower() or \
           "no current event loop" in str(e).lower():
            return asyncio.run(enrich_brief(brief, concurrency=concurrency))
        raise


__all__ = ["enrich_brief", "enrich_one"]
