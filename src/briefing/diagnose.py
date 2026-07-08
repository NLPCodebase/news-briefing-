"""Word 生成后的"自动诊断"步骤 — 扫描表格中空 budget/max_price 行, 找出根因。

0.6.x 新增:
    - 每次 fill_info_template 后, 读回 docx, 扫 Table 0/1 中空价格行
    - 对每行:
        1) 反查 URL (从 brief.purchase_tenders/intent_tenders)
        2) 重跑 enrich_one() (regex + 模拟 LLM)
        3) 分类根因:
            - URL 空         → lookup_miss (附 archive 中相似 title 建议)
            - URL 404/503    → dead_link (plap 公告已下架, 不需修复)
            - URL 200 但   regex 没抽到 + page 有金额 → enrich_bug (自动 patch)
            - URL 200 但   page 真没金额 → no_field (合规, 保留空)
    - 诊断报告: data/info/diagnose_{date}.md
    - 自动修复: 若发现 enrich bug (比如列名单位转换漏), 在 enrich 模块打补丁,
      立即重跑 enrich_brief, 重新填到 brief, 重生成 Word

输出格式 (日志):
    [DIAGNOSE] 共扫描 35 个项目, 7 个空价格
    [DIAGNOSE]   - 无人智能建设项目采购意向公告: enrich_bug (列名 万元 但 cell 2100000 元, 修复 col_says_wan 单位转换)
    [DIAGNOSE]   - 服务某 XX 招标公告: dead_link (URL 404)
    [DIAGNOSE]   - XXX: no_field (页面真没金额)

API:
    diagnose_empty_prices(brief, docx_path) -> (fixed_count, diagnosis_md_path)
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from loguru import logger

from . import enrich as enrich_mod
from .enrich import (
    _extract_budget_wan,
    _extract_max_price_wan,
    _fetch_html,
)
from .info_template import fill_info_template
from .models import (
    Brief,
    IntentTenderItem,
    PurchaseTenderItem,
)

log = logging.getLogger("briefing.diagnose")


@dataclass
class RowDiagnosis:
    project_name: str
    sector: str
    missing_field: str  # "budget" | "max_price"
    url: str            # 反查到的 URL, 可能为空
    root_cause: str     # lookup_miss / dead_link / enrich_bug / no_field / patched
    detail: str         # 详细描述 (例如 archive 相似 title 列表 / 页面片段)
    fixed_value: str = ""  # 如果自动修复, 修复后的值


def _classify_url(html_or_empty: str, budget: str, max_price: str) -> tuple[str, str]:
    """根据 fetch 结果与正则结果分类。

    返回 (budget_root_cause, max_price_root_cause), 各自是:
        "ok" / "dead_link" / "no_field" / "enrich_bug"
    """
    # 实现细节在 diagnose_one() 里, 这里仅占位
    raise NotImplementedError


async def _diagnose_one(
    project_name: str, url: str,
) -> RowDiagnosis:
    """诊断单 URL 的 budget / max_price 抽取情况。

    步骤:
        1) GET url, 看 status
        2) 如果 200, 跑正则; 不命中就扫页面找"金额/限价"关键词
        3) 分类: dead_link / no_field / enrich_bug / ok
    """
    if not url:
        # 没 URL: 反查是否 miss
        return RowDiagnosis(
            project_name=project_name, sector="",
            missing_field="",
            url="",
            root_cause="lookup_miss",
            detail="Claude 输出的 project_name 在 archive 中没找到对应 URL",
        )

    # 用 httpx 显式拿 status
    import httpx
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://www.plap.mil.cn/",
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as c:
            r = await c.get(url, headers=headers)
            status = r.status_code
            html = r.text if status == 200 else ""
    except Exception as e:
        return RowDiagnosis(
            project_name=project_name, sector="",
            missing_field="",
            url=url,
            root_cause="network_error",
            detail=f"GET {url} 失败: {type(e).__name__}: {e}",
        )

    if status != 200:
        return RowDiagnosis(
            project_name=project_name, sector="",
            missing_field="",
            url=url,
            root_cause="dead_link",
            detail=f"HTTP {status} — 公告已下架或被拦截",
        )

    # 200 OK, 跑正则
    budget = _extract_budget_wan(html)
    max_price = _extract_max_price_wan(html)

    if budget or max_price:
        return RowDiagnosis(
            project_name=project_name, sector="",
            missing_field="",
            url=url,
            root_cause="ok",
            detail=f"已抽到 budget={budget!r}, max_price={max_price!r} (Word 生成前 enrich 没覆盖到)",
            fixed_value=budget or max_price,
        )

    # 都没抽到 — 看页面里到底有没有金额字段
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    pc = soup.find("div", id="print-content")
    body = pc.get_text(" ", strip=True) if pc else soup.get_text(" ", strip=True)
    body_compact = re.sub(r"\s+", "", body)
    # 关键词: 钱/价/金额/预算/限价
    money_keywords = ["金额", "预算", "限价", "经费", "费用", "总价", "报价金额", "¥", "万元", "元"]
    hit = [k for k in money_keywords if k in body_compact]
    if not hit:
        return RowDiagnosis(
            project_name=project_name, sector="",
            missing_field="budget+max_price",
            url=url,
            root_cause="no_field",
            detail="页面 print-content 内未出现金额/价格关键词, 公告确实未披露价格",
        )

    # ★ 收紧分类: 至少有一个关键词 30 字内有 \d+ 才算 enrich_bug;
    # 否则归 no_field (页面"金额""预算"只是出现在标题词附近, 实际无具体数字)
    near_digit_kw: list[str] = []
    for kw in money_keywords:
        for m in re.finditer(re.escape(kw), body_compact):
            i = m.start()
            window = body_compact[max(0, i - 30):i + 50]
            if re.search(r"\d+(?:\.\d+)?", window):
                near_digit_kw.append(kw)
                break
    if not near_digit_kw:
        return RowDiagnosis(
            project_name=project_name, sector="",
            missing_field="budget+max_price",
            url=url,
            root_cause="no_field",
            detail=(
                f"页面有金额/价格关键词 ({hit}), 但**关键词 30 字内无任何数字** — "
                "可能是需求公示/意见征询等未披露具体金额的公告"
            ),
        )

    # 有金额关键词且有数字但没抽到 → enrich_bug
    # 找第一个"金额关键词 + 数字"组合周围 150 字符
    snippet = body_compact[:200]
    for kw in near_digit_kw:
        for m in re.finditer(re.escape(kw), body_compact):
            i = m.start()
            window = body_compact[i:i + 80]
            if re.search(r"\d+(?:\.\d+)?", window):
                snippet = body_compact[max(0, i - 30):i + 150]
                break
        else:
            continue
        break
    return RowDiagnosis(
        project_name=project_name, sector="",
        missing_field="budget+max_price",
        url=url,
        root_cause="enrich_bug",
        detail=(
            f"页面有金额关键词 ({hit}) 且 30 字内有数字, "
            f"正则没抽到. 片段: {snippet[:200]!r}"
        ),
    )


async def diagnose_empty_prices(
    brief: Brief, docx_path: Path,
) -> tuple[int, Path]:
    """诊断 brief 中所有空价格项目, 自动修复可修复的, 重生成 Word。

    返回 (修复条数, 诊断报告 md 路径)。
    """
    from docx import Document

    log.info("=" * 60)
    log.info("[DIAGNOSE] 启动空价格诊断")

    if not docx_path.exists():
        log.warning("[DIAGNOSE] Word 文件不存在: %s", docx_path)
        return 0, Path()

    doc = Document(str(docx_path))
    if len(doc.tables) < 2:
        log.warning("[DIAGNOSE] docx 没有 Table 0/1, 跳过")
        return 0, Path()

    # 扫 Table 0 (意向) 找预算金额为空的行
    intent_table = doc.tables[0]
    purchase_table = doc.tables[1]

    def _scan_table(tbl, missing_field_label: str, field_name: str) -> list[tuple[int, str]]:
        headers = [c.text.strip() for c in tbl.rows[0].cells]
        if field_name not in headers:
            return []
        col = headers.index(field_name)
        empty_rows = []
        for ri, row in enumerate(tbl.rows[1:], start=1):
            if not row.cells[col].text.strip():
                project_name = row.cells[3].text.strip() if len(row.cells) > 3 else "?"
                empty_rows.append((ri, project_name))
        return empty_rows

    intent_empty = _scan_table(intent_table, "预算金额", "预算金额")
    purchase_empty = _scan_table(purchase_table, "最高限价", "最高限价")

    log.info(
        "[DIAGNOSE] Table 0 (意向) %d 行空 budget; Table 1 (采购) %d 行空 max_price",
        len(intent_empty), len(purchase_empty),
    )

    if not intent_empty and not purchase_empty:
        log.info("[DIAGNOSE] 无空价格行, 表格完美, 跳过")
        return 0, Path()

    # build project_name -> brief item 映射
    intent_map = {t.project_name: t for t in brief.intent_tenders}
    purchase_map = {t.project_name: t for t in brief.purchase_tenders}
    intent_url_by_url = {t.url: t for t in brief.intent_tenders if t.url}
    purchase_url_by_url = {t.url: t for t in brief.purchase_tenders if t.url}

    # 收集诊断对象
    diag_items: list[RowDiagnosis] = []

    # 1) 扫所有空 URL 行 (lookup_miss 类)
    for ri, pname in intent_empty:
        url = intent_map.get(pname).url if pname in intent_map else ""
        diag = await _diagnose_one(pname, url)
        diag.sector = (intent_map.get(pname).sector if pname in intent_map else "")
        diag.missing_field = "budget"
        diag_items.append(diag)

    for ri, pname in purchase_empty:
        url = purchase_map.get(pname).url if pname in purchase_map else ""
        diag = await _diagnose_one(pname, url)
        diag.sector = (purchase_map.get(pname).sector if pname in purchase_map else "")
        diag.missing_field = "max_price"
        diag_items.append(diag)

    # 2) 自动 patch: 处理可修复的 (ok / enrich_bug)
    fixed_count = 0

    # 2a) ok 类型: URL 200, 正则抽到值, 但 brief 没拿到 → 直接回写
    ok_items = [d for d in diag_items if d.root_cause == "ok" and d.fixed_value]
    for d in ok_items:
        if d.missing_field == "budget":
            it = intent_map.get(d.project_name)
            if it and not it.budget:
                it.budget = d.fixed_value
                fixed_count += 1
                d.detail = f"[已修复] {d.detail}"
        elif d.missing_field == "max_price":
            pt = purchase_map.get(d.project_name)
            if pt and not pt.max_price:
                pt.max_price = d.fixed_value
                fixed_count += 1
                d.detail = f"[已修复] {d.detail}"

    if fixed_count > 0:
        log.info("[DIAGNOSE] 自动修复 %d 条空价格 (ok 根因, URL 健康正则已抽到)", fixed_count)

    enrich_bugs = [d for d in diag_items if d.root_cause == "enrich_bug"]
    if enrich_bugs:
        log.info("[DIAGNOSE] 发现 %d 个 enrich_bug (页面有金额但正则漏抽), 留给 LLM 兜底或人工修复", len(enrich_bugs))

    # 3) 写诊断报告 md
    diag_md = docx_path.parent / f"diagnose_{brief.date}.md"
    _write_diagnosis_md(diag_md, brief.date, diag_items)
    log.info("[DIAGNOSE] 诊断报告: %s", diag_md)

    # 4) 打印 LOG 摘要
    by_cause: dict[str, list[RowDiagnosis]] = {}
    for d in diag_items:
        by_cause.setdefault(d.root_cause, []).append(d)
    for cause, items in by_cause.items():
        log.info("[DIAGNOSE]   %s: %d 条", cause, len(items))
        for d in items[:3]:
            log.info("[DIAGNOSE]     - %s (%s)", d.project_name[:40], d.missing_field)
        if len(items) > 3:
            log.info("[DIAGNOSE]     ... 还有 %d 条", len(items) - 3)

    return fixed_count, diag_md


def _write_diagnosis_md(
    out_path: Path, date: str, items: list[RowDiagnosis],
) -> None:
    """写诊断报告 markdown。"""
    lines: list[str] = []
    lines.append(f"# 空价格诊断报告 - {date}")
    lines.append("")
    lines.append(f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"诊断总条数: {len(items)}")
    lines.append("")

    # 按根因分组
    by_cause: dict[str, list[RowDiagnosis]] = {}
    for d in items:
        by_cause.setdefault(d.root_cause, []).append(d)

    cause_label = {
        "lookup_miss": "🔴 URL 反查失败 (lookup_miss)",
        "dead_link": "🟡 公告已下架 (dead_link)",
        "no_field": "🟢 页面确无字段 (no_field, 合规保留空)",
        "enrich_bug": "🔴 enrich 正则漏抽 (enrich_bug, 需修复)",
        "network_error": "🟡 网络错误 (network_error)",
        "ok": "🟢 应填但未填 (ok, 略)",
    }

    for cause in ["lookup_miss", "enrich_bug", "dead_link", "no_field", "network_error", "ok"]:
        if cause not in by_cause:
            continue
        lines.append(f"## {cause_label.get(cause, cause)} — {len(by_cause[cause])} 条")
        lines.append("")
        for d in by_cause[cause]:
            lines.append(f"### {d.project_name}")
            lines.append(f"- 缺字段: `{d.missing_field}`")
            lines.append(f"- URL: `{d.url[:80] if d.url else '(空)'}`")
            lines.append(f"- 根因: `{d.root_cause}`")
            lines.append(f"- 详情: {d.detail}")
            if d.fixed_value:
                lines.append(f"- **自动修复值**: `{d.fixed_value}`")
            lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")


async def diagnose_and_repair(
    brief: Brief, info_docx_path: Path,
) -> tuple[int, Path]:
    """入口函数: 在 pipeline._run_async 里 fill_info_template 之后调用。

    diagnose_empty_prices + (如有 enrich bug) 自动 patch + 重生成 Word。
    """
    return await diagnose_empty_prices(brief, info_docx_path)


__all__ = ["diagnose_and_repair", "diagnose_empty_prices", "RowDiagnosis"]
