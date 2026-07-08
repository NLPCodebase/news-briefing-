"""URL 补全: 访问 plap 公告页 → 提取预算/最高限价 → 回填到 brief。

背景:
    Claude 看不到 URL 后面的实际网页, 所以"预算金额"/"最高限价"经常填空。
    本模块在 fill_info_template 之前访问每个项目的 URL, 抽出"预算/限价",
    覆盖 Claude 输出里的空字段 (不覆盖 Claude 已经填的, 避免误改)。

混合提取策略 (v0.6.x):
    Layer 1 — 正则 (本模块, _regex_*):
        1) 纯文本: 在 print-content 文本里搜 "项目预算/经费/最高限价" + 数字 + 单位
        2) 表格: 短表头含"预算金额"的 <table>, 累加该列
        覆盖 ~80% 案例, 0 延迟, 0 成本
    Layer 2 — LLM 兜底 (enrich_llm.py):
        只对 Layer 1 没抽到的 URL 调 Claude CLI
        4 路并发, 单次 run 增量成本 ≈ ¥0.1-0.2
        开关: ENRICH_LLM_FALLBACK=0 关闭

并发:
    默认 8 并发 (Layer 1), 4 并发 (Layer 2)
    单页 timeout 15s (httpx)
    LLM 单次 timeout 60s (subprocess)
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

    策略:
        1) 纯文本优先 (fallback 更稳, 直接对 print-content 文本找"项目预算/经费")
        2) 表格兜底 (有些 plap 老模板只把预算放在 <table> 里, fallback 抽不到)
        3) 不做一致性校验 — 文本法已涵盖大多数场景
    """
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    pc = soup.find("div", id="print-content") or soup
    # 1) 纯文本优先 (采购意向/采购公告 channel, "(X)项目预算: N 万元" 段落式)
    body_text = pc.get_text(" ", strip=True)
    result_text = _extract_budget_wan_from_text(body_text)
    if result_text:
        return result_text
    # 2) 表格兜底
    return _extract_budget_wan_from_tables(pc)


def _extract_budget_wan_from_tables(pc) -> str:
    """从 print-content 的 <table> 里抽预算金额 (万元), 累加多包。

    pc: bs4 Tag, 一般是 print-content div。
    返回 '¥XX.XX万' 或 ''。

    保护: plap 部分模板把整篇公告塞进 Table 0 的第一个 <td> (作布局用),
    会误让 "项目预算: 95.00万" 出现在 header cell 里。这里限定 header cell
    长度 <= 30 字符才算真表头。
    """
    tables = pc.find_all("table")
    for tbl in tables:
        rows = tbl.find_all("tr")
        if len(rows) < 2:
            continue
        # 找 header 中含"预算金额"的列 (且 cell 短, 排除"把全文塞进 td"的情况)
        header_cells = [c.get_text(strip=True) for c in rows[0].find_all(["td", "th"])]
        # 任何 header cell 长度 > 30 视为异常布局表, 跳过
        if any(len(h) > 30 for h in header_cells):
            continue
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
        # 检测列名是否声明"万元"/"元" — 部分 plap 公告列头写"预算金额(万元)"
        # 但 cell 里直接写 2,100,000.00 (元),不转换会误认为 2.1M 万元
        header_lc = header_cells[bi]
        col_says_wan = "万元" in header_lc or "（万元）" in header_lc or "(万元)" in header_lc or "万" in header_lc
        # 累加数据行
        total = 0.0
        for row in rows[1:]:
            cells = [c.get_text(strip=True) for c in row.find_all(["td", "th"])]
            if bi >= len(cells):
                continue
            raw = cells[bi].replace(",", "").replace("，", "").replace(" ", "").strip()
            # 抽首个数字 (允许 "3.00 万元" "3" "3.0" "¥3" 等)
            m = re.search(r"\d+(?:\.\d+)?", raw)
            if not m:
                continue
            try:
                v = float(m.group(0))
            except ValueError:
                continue
            # ★ 列名说"万元",但 cell 是大数 (>=10000) — 说明 cell 实际是元,除 10000 转万
            if col_says_wan and v >= 10000:
                v = v / 10000
            # 合理范围: 0.1 ~ 100000 (万元), 排除 0
            if 0.1 <= v <= 100_000:
                total += v
        if total > 0:
            return f"¥{total:.2f}万"
    return ""


# 在"项目预算"等关键词后, 数字前可能跟修饰词 (约/不超过/≤/不高于)
_MODIFIER_RE = re.compile(r"约|不超过|不高于|≤|大约|大概|约计|不超过人民币|不高于人民币")
# 数字后如果没有"元/万元"单位 (如 "项目预算：950,000"), 默认按"元"处理
_UNITLESS_RE = re.compile(r"(\d+(?:,\d{3})*(?:\.\d+)?)(?=[,。;；)）\s]|$)")

# 窗口内"截断标记" — 遇到这些字符就停止再吃数字, 防止 "95.00万；3.本项目确定1家" 抽到 1
# 注意: "万/元/百/千" 不在截断列表, 它们是单位字符, 数字+单位一起才是金额
# 全角符号必须包含, plap 公告大量用全角 (；，。：（）)
_WINDOW_BREAK_CHARS = [
    ";", "；", "。", "，", "（", "(", ")", "）",
    "大写", "肆", "伍", "陆", "柒", "捌", "玖", "拾",
    "人民币", "¥", "圆", "元整",
]


def _extract_budget_wan_from_text(body: str) -> str:
    """纯文本 fallback: 适配 '采购意向' / '采购公告' 的 '(X)预算金额: N 万元' 段落格式。

    body: 已抽出的 print-content 纯文本 (允许含换行/空白)。
    返回 '¥XX.XX万' 或 ''。

    典型页面片段 (压缩空白后):
        "...（四）预算金额：100万元（五）预计采购时间：2026年8月..."
        "...2.项目预算：27万元..."              (同义词)
        "...本项目预算：97.4万元..."            (同义词)
        "...经费上限：13.9万元..."              (新: 经费关键词)
        "...项目预算：约50万..."                 (新: 数字前"约"修饰)
        "...项目预算：950,000..."                (新: 数字后无单位, 默认按"元")
        "...该项目预算为：100000元..."           (新: "为：" 全角冒号)
    """
    if not body:
        return ""
    # 压缩空白, 让 "<br>" / 块级元素切开的 "100\n万元" 能匹配
    text = re.sub(r"\s+", "", body)
    # 预算关键词 (含同义词: 经费 / 经费上限)
    if not re.search(r"预算金额|项目预算|本项目预算|总预算|经费", text):
        return ""
    total = 0.0
    found = False
    for m in re.finditer(r"预算金额|项目预算|本项目预算|总预算|经费", text):
        # 关键词后 60 字符窗口 (空白已被压)
        # 跳过"为"字和冒号 (如 "该项目预算为：100000元")
        rest = text[m.end():m.end() + 60]
        # 跳过 "为" 引导词和全/半角冒号
        rest = re.sub(r"^[为:]*(?:人民币)?", "", rest)
        # 跳过数字前的修饰词 (约/不超过/≤...)
        rest = _MODIFIER_RE.sub("", rest, count=1)

        # 在截断标记前取窗口 (避免 "95.00万；3.本项目确定1家" 抽到 1)
        cut = 60
        for ch in _WINDOW_BREAK_CHARS:
            i = rest.find(ch)
            if 0 <= i < cut:
                cut = i
        window = rest[:cut] if cut > 0 else rest[:30]

        # "万元" 优先 (要求紧贴)
        cm = re.search(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*万\s*元?", window)
        if cm:
            v = float(cm.group(1).replace(",", ""))
            if 0.1 <= v <= 100_000:
                total += v
                found = True
                continue
        # "X 万" (无"元", 旧格式)
        cm = re.search(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*万", window)
        if cm:
            v = float(cm.group(1).replace(",", ""))
            if 0.1 <= v <= 100_000:
                total += v
                found = True
                continue
        # "元" 兜底 (除以 10000 转万)
        cm = re.search(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*元", window)
        if cm:
            v = float(cm.group(1).replace(",", "")) / 10000
            if 0.01 <= v <= 100_000:
                total += v
                found = True
                continue
        # 数字后无单位: 默认按"元"算 (如 "项目预算：950,000" "100000元"前的纯数字)
        cm = re.search(r"(\d{2,}(?:,\d{3})*(?:\.\d+)?)$", window)
        if cm:
            v = float(cm.group(1).replace(",", "")) / 10000
            if 0.01 <= v <= 100_000:
                total += v
                found = True
    return f"¥{total:.2f}万" if found else ""


def _extract_max_price_wan(html: str) -> str:
    """从 plap 网页抽 最高限价, 转 万元, 格式化为 '¥XX.XX万'。

    返回 "" 表示未找到或"不涉及"。
    """
    if not html:
        return ""
    # 抽 print-content 范围 (避免 footer/侧栏的"最高限价"误匹配)
    # 用 BS4 get_text 而非 raw HTML, 避免 <span> 等标签切断 "10</span>万元" 这种数字+单位
    m = re.search(
        r'<div[^>]*id="print-content"[^>]*>(.+?)</div>\s*</div>\s*<div',
        html, re.S,
    )
    if m:
        body = BeautifulSoup(m.group(1), "html.parser").get_text(" ", strip=True)
    else:
        body = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    # 压缩空白, 与 _extract_budget_wan_from_text 一致
    body = re.sub(r"\s+", "", body)

    # 找 "最高限价" / "预算限价" / "最高投标限价" 等同义词 后 800 字符
    # 0.6.x: 支持 "超过预算限价金额的投标报价无效" 这类隐式表达
    #        这种句子中限价 == 项目预算,先在 chunk 内找项目预算金额
    # 0.6.x+1: 加 "工程总投资" / "项目总投资" 同义词 (覆盖 "工程总投资约 78.7264 万元")
    for m in re.finditer(r"最高限价|预算限价|最高投标限价|最高响应限价|最高报价限价|工程总投资|项目总投资|总投资", body):
        chunk = body[m.start():m.start() + 800]
        # 跳过"为"字和冒号
        # 优先: "X,XXX,XXX.XX 元" (元 单位)
        m1 = re.search(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*元", chunk)
        if m1:
            val = float(m1.group(1).replace(",", ""))
            if val >= 1:
                return f"¥{val / 10000:.2f}万"
        # 备选: "X.XX 万元" (允许前导修饰词: 约/不超过/≤)
        m2 = re.search(r"(?:约|不超过|不高于|≤)?\s*(\d+(?:\.\d+)?)\s*万\s*元?", chunk)
        if m2:
            val = float(m2.group(1))
            if val >= 0.01:
                return f"¥{val:.2f}万"
        # 备选: 整数 元 (如 "923 万元")
        m3 = re.search(r"(\d+(?:,\d{3})*)\s*元", chunk)
        if m3:
            val = float(m3.group(1).replace(",", ""))
            if val >= 100:  # 排除 1-99 的非金额数字
                return f"¥{val / 10000:.2f}万"
    return ""


def enrich_one(url: str) -> tuple[str, str]:
    """访问单 URL, 返回 (预算, 最高限价)。任一空字符串表示未找到。

    只跑 Layer 1 正则 (用于同步脚本和单测)。
    Layer 2 LLM 兜底由 enrich_brief 在 async 上下文统一调度。
    """
    html = _fetch_html(url)
    if not html:
        return "", ""
    return _extract_budget_wan(html), _extract_max_price_wan(html)


# ============================================================
# 异步并发 (用于 brief 级 enrich)
# ============================================================

async def _enrich_one_async(
    client: httpx.AsyncClient, url: str,
) -> tuple[str, str, str]:
    """异步版 enrich_one, 复用 client。

    返回 (budget, max_price, html):
        - 任一空字符串表示正则没抽到
        - html 是原始页面 (用于 Layer 2 LLM 兜底)
    """
    try:
        r = await client.get(url, headers=_HEADERS, timeout=15.0)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return "", "", ""
        html = r.text
    except Exception as e:  # noqa: BLE001
        log.warning("抓取失败 %s: %s", url[:80], type(e).__name__)
        return "", "", ""
    return _extract_budget_wan(html), _extract_max_price_wan(html), html


async def _enrich_urls_async(
    urls: list[str], concurrency: int = 8,
) -> dict[str, tuple[str, str, str]]:
    """并发访问多个 URL, 返回 {url: (budget, max_price, html)}。

    Layer 1: 正则提取 (本函数)
    Layer 2: 在 enrich_brief 里, 收集 Layer 1 没抽到的 URL, 调 LLM 兜底
    """
    if not urls:
        return {}
    sem = asyncio.Semaphore(concurrency)
    results: dict[str, tuple[str, str, str]] = {}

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
            url, triple = await fut
            results[url] = triple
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

    混合策略 (v0.6.x):
        Layer 1: 正则 (enrich._extract_*) — 8 路并发, 0 成本
        Layer 2: LLM 兜底 (enrich_llm.llm_extract_batch) — 4 路并发, 仅对 Layer 1 漏的 URL

    只填空, 不覆盖 Claude 已填的值 (避免误改)。

    async: 在已有的 event loop 内运行 (如 pipeline._run_async), 避免嵌套 asyncio.run 报错。
    同步 fallback: 调用方在 sync 上下文 (如 __main__) 可用 enrich_brief_sync。
    """
    urls = _collect_urls(brief)
    log.info("enrich: 收集到 %d 个唯一 plap URL 待访问", len(urls))
    if not urls:
        return {"urls": 0, "filled_intent": 0, "filled_purchase": 0}

    # ========== Layer 1: 正则 ==========
    layer1 = await _enrich_urls_async(urls, concurrency=concurrency)
    log.info("enrich: Layer 1 正则完成 %d 个 URL 的解析", len(layer1))
    extracted: dict[str, tuple[str, str]] = {
        u: (b, p) for u, (b, p, _html) in layer1.items()
    }

    # 统计: Layer 1 抽到的 (非空) 数量
    n_budget_l1 = sum(1 for b, _ in extracted.values() if b)
    n_price_l1 = sum(1 for _, p in extracted.values() if p)
    log.info("enrich: Layer 1 命中 budget=%d, max_price=%d", n_budget_l1, n_price_l1)

    # ========== Layer 2: LLM 兜底 + 交叉验证 ==========
    # 触发 LLM 的两种情况:
    #   1) Layer 1 抽到空 (兜底)
    #   2) Layer 1 抽到值但疑似异常 (>2x 差异时, 走 LLM 验证; LLM 较小时用 LLM)
    miss_urls: list[str] = []
    suspect_urls: list[str] = []  # regex 抽到值但想用 LLM 二次确认
    for u, (b, p) in extracted.items():
        if not b or not p:
            miss_urls.append(u)
    # 异常检测: 金额 > 1000 万 (政府单一采购很少上千万, 大概率累加错)
    for u, (b, p) in extracted.items():
        try:
            bv = float(b.replace("¥", "").replace("万", "")) if b else 0
        except ValueError:
            bv = 0
        if bv > 1000:  # > 1000 万视为异常
            suspect_urls.append(u)

    llm_target_urls = list(dict.fromkeys(miss_urls + suspect_urls))
    if llm_target_urls:
        from .enrich_llm import llm_extract_batch
        llm_inputs = [(u, layer1[u][2]) for u in llm_target_urls]
        log.info(
            "enrich: Layer 2 LLM 跑 %d 个 URL (miss=%d, suspect=%d)",
            len(llm_inputs), len(miss_urls), len(suspect_urls),
        )
        llm_results = await llm_extract_batch(llm_inputs)
        for url, (llm_b, llm_p) in llm_results.items():
            cur_b, cur_p = extracted[url]
            new_b, new_p = cur_b, cur_p
            # budget
            if cur_b and llm_b:
                try:
                    cv = float(cur_b.replace("¥", "").replace("万", ""))
                    lv = float(llm_b.replace("¥", "").replace("万", ""))
                    if lv > 0 and cv / lv >= 2:
                        # regex 是 llm 的 2x 以上, regex 累加错了, 用 llm
                        new_b = llm_b
                        log.info("enrich: LLM 纠错 budget %s: %s → %s",
                                 url[-40:], cur_b, llm_b)
                except ValueError:
                    pass
            elif llm_b and not cur_b:
                new_b = llm_b
                log.info("enrich: LLM 补 budget %s: %s", url[-40:], llm_b)
            # max_price 同理
            if cur_p and llm_p:
                try:
                    cv = float(cur_p.replace("¥", "").replace("万", ""))
                    lv = float(llm_p.replace("¥", "").replace("万", ""))
                    if lv > 0 and cv / lv >= 2:
                        new_p = llm_p
                        log.info("enrich: LLM 纠错 max_price %s: %s → %s",
                                 url[-40:], cur_p, llm_p)
                except ValueError:
                    pass
            elif llm_p and not cur_p:
                new_p = llm_p
                log.info("enrich: LLM 补 max_price %s: %s", url[-40:], llm_p)
            extracted[url] = (new_b, new_p)

    # ========== 应用到 brief ==========
    fi = _apply_to_intent(brief.intent_tenders, extracted)
    fp = _apply_to_purchase(brief.purchase_tenders, extracted)
    log.info("enrich: 总补全 budget=%d, max_price=%d", fi, fp)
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
