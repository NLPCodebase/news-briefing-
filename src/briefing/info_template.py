"""信息收集.docx 模板填充模块。

读取 信息收集.docx 作为模板,根据 Claude 处理后的 3 类数据填充,
生成 data/info/info_collection_{date}.docx。

模板结构(已实测):
    Table 0  招标动态·意向公告    5 行 8 列 (1 表头 + 4 示例)
    Table 1  招标动态·采购公告    5 行 8 列 (1 表头 + 4 示例, C7 无表头)
    Table 2  主要竞争对手·采购公告 5 行 8 列 (1 表头 + 3 已预填 + 1 空)

改造要点:
    - 模板默认纵向 A4 → 改横向 A4 + 左右边距 1.5cm
    - 列宽从 1.75~1.90cm 等宽 → 重分配到 [1.0, 2.8, 3.0, 4.2, 6.6, 1.8, 1.6, 2.4]
      (C4 摘要列加宽到 6.6cm 是关键,装 100 字不爆行)
    - R0 加 w:tblHeader → Word 跨页自动重复表头
    - Table 1 第 8 列补 "备注" 表头
    - 清空 R1~R4 示例行 → 按数据条数 add_row

行数策略:
    - Table 0/1 凡是相关的都填 (由调用方控制, 上限 100)
    - Table 2 按 profile.competitor_procurement 配置决定行数
"""
from __future__ import annotations

import logging
from copy import deepcopy
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_ORIENTATION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

logger = logging.getLogger("briefing.info_template")


# ===== 模板路径 =====
TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "信息收集.docx"

# ===== 列宽分配 (横向 A4, 总宽 23.4cm, 1cm = 567 twips) =====
_NEW_WIDTHS_CM = [1.0, 2.8, 3.0, 4.2, 6.6, 1.8, 1.6, 2.4]

# ===== Table 1 第 8 列模板无表头, 补 "备注" =====
_TABLE1_HEADER_PATCH = {7: "备注"}

# ===== Table 0 列顺序 =====
_TABLE0_COLS = [
    "seq", "sector", "keywords", "project_name", "summary",
    "budget", "expected_purchase_time", "source_platform",
]

# ===== Table 1 列顺序 =====
_TABLE1_COLS = [
    "seq", "sector", "keywords", "project_name", "summary",
    "max_price", "source_platform", "remark",
]

# ===== Table 2 列顺序 =====
_TABLE2_COLS = [
    "seq", "group", "unit", "market", "product", "tech",
    "sensitive_event", "source_platform",
]


def fill_info_template(
    items0: list[dict[str, Any]],
    items1: list[dict[str, Any]],
    competitors: list[dict[str, Any]],
    output: Path,
    *,
    template_path: Path | None = None,
    wechat_articles: list[dict[str, Any]] | None = None,
) -> Path:
    """填充 信息收集.docx 模板, 保存到 output 路径。

    Args:
        items0:          Table 0 招标动态·意向公告 (按预算倒序, 调用方负责截断到 ≤100)
        items1:          Table 1 招标动态·采购公告 (同上)
        competitors:     Table 2 主要竞争对手采购 (按 profile 配置顺序, 默认 3 行)
        output:          输出 .docx 路径, 父目录会自动创建
        template_path:   可选自定义模板路径, 默认用 信息收集.docx
        wechat_articles: 0.7.x 新增 Table 4+ 公众号文章列表, 每篇对应 1 个独立 Table
                          (标题合并 + RSS 原表 1:1 还原)。空列表 / None = 不追加。

    Returns:
        output 路径

    数据格式 (item 字典可含字段, 见 _TABLE0_COLS / _TABLE1_COLS / _TABLE2_COLS):
        Table 0/1 的 summary 字段自动截断到 100 字 (防止单元格爆行)
        Table 2 的 sensitive_event 默认填 "无"
    """
    template = template_path or TEMPLATE_PATH
    doc = Document(str(template))

    _set_landscape_a4(doc)

    tables = doc.tables
    assert len(tables) >= 3, f"信息收集.docx 模板必须含 3 张表, 实际 {len(tables)}"

    # 三张表统一: 改列宽 + 强制 R0 tblHeader
    for ti in range(3):
        _set_column_widths(tables[ti], _NEW_WIDTHS_CM)
        _enable_header_row(tables[ti])

    # Table 1 第 8 列补 "备注" 表头
    _patch_table_headers(tables[1], _TABLE1_HEADER_PATCH)

    # 清空 R1~R4 示例行
    for ti in range(3):
        _clear_template_rows(tables[ti])

    # 填数据
    for idx, item in enumerate(items0, 1):
        _append_data_row(doc, tables[0], [
            str(idx),
            item.get("sector", ""),
            item.get("keywords", ""),
            item.get("project_name", ""),
            _truncate(item.get("summary") or item.get("requirement", ""), 100),
            item.get("budget", ""),
            item.get("expected_purchase_time") or item.get("publish_date", ""),
            item.get("source_platform", ""),
        ], hyperlink_col=3, hyperlink_url=item.get("url", ""))
    for idx, item in enumerate(items1, 1):
        _append_data_row(doc, tables[1], [
            str(idx),
            item.get("sector", ""),
            item.get("keywords", ""),
            item.get("project_name", ""),
            _truncate(item.get("summary") or item.get("overview", ""), 100),
            item.get("max_price") or item.get("budget", ""),
            item.get("source_platform", ""),
            item.get("remark", ""),
        ], hyperlink_col=3, hyperlink_url=item.get("url", ""))
    for idx, item in enumerate(competitors, 1):
        _append_data_row(doc, tables[2], [
            str(idx),
            item.get("group", ""),
            item.get("unit", ""),
            item.get("market", ""),
            item.get("product", ""),
            item.get("tech", ""),
            item.get("sensitive_event") or "无",
            item.get("source_platform", ""),
        ], hyperlink_col=2, hyperlink_url=item.get("url", ""))

    # 表格自适应: 根据内容自动调整列宽 (auto-fit to content)
    for ti in range(3):
        _autofit_table(tables[ti])

    # 0.7.x: 公众号表格块 (Table 4+) — 在 docx 末尾追加 N 个独立 Table
    if wechat_articles:
        wechat_stats = append_wechat_blocks(doc, wechat_articles)
        logger.info(
            "公众号表格块: 追加 %d 篇 (跳过 %d 个空表格), 章节标题已加",
            wechat_stats["added"], wechat_stats["skipped_empty"],
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output))
    return output


# =============================================================================
# 内部工具函数
# =============================================================================

def _set_landscape_a4(doc: Document) -> None:
    """模板默认纵向 A4 → 改横向 A4 + 减小左右边距。

    A4 横向 29.7 × 21 cm, 左右边距 1.5cm → 有效宽 26.7cm (列宽总宽 23.4cm 留余量)。
    """
    sec = doc.sections[0]
    sec.orientation = WD_ORIENTATION.LANDSCAPE
    sec.page_width = Cm(29.7)
    sec.page_height = Cm(21.0)
    sec.left_margin = Cm(1.5)
    sec.right_margin = Cm(1.5)
    sec.top_margin = Cm(2.0)
    sec.bottom_margin = Cm(2.0)


def _set_column_widths(tbl, widths_cm: list[float]) -> None:
    """改 tblGrid 的 w:w (1cm = 567 twips)。

    只改 gridCol 节点的 w:w, 不动 tblW (表格总宽跟着列宽自动重算)。
    """
    grid = tbl._tbl.find(qn("w:tblGrid"))
    if grid is None:
        return
    cols = grid.findall(qn("w:gridCol"))
    for i, w in enumerate(widths_cm):
        if i >= len(cols):
            break
        cols[i].set(qn("w:w"), str(int(round(w * 567))))


def _enable_header_row(tbl) -> None:
    """R0 加 w:tblHeader, Word 跨页时自动重复表头。

    幂等: 多次调用安全。
    """
    tr0 = tbl.rows[0]._tr
    trPr = tr0.find(qn("w:trPr"))
    if trPr is None:
        trPr = OxmlElement("w:trPr")
        tr0.insert(0, trPr)
    existing = trPr.find(qn("w:tblHeader"))
    if existing is not None:
        trPr.remove(existing)
    trPr.append(OxmlElement("w:tblHeader"))


def _patch_table_headers(tbl, patches: dict[int, str]) -> None:
    """修改表头指定列的文本。"""
    hdr = tbl.rows[0]
    for col_idx, text in patches.items():
        _set_cell_text(hdr.cells[col_idx], text, bold=True)


def _clear_template_rows(tbl) -> None:
    """删除 R1~末尾示例行, 只留 R0 (表头)。"""
    for tr in list(tbl._tbl.findall(qn("w:tr")))[1:]:
        tbl._tbl.remove(tr)


def _append_data_row(
    doc: Document,
    tbl,
    cells_text: list[str],
    *,
    hyperlink_col: int | None = None,
    hyperlink_url: str = "",
) -> None:
    """复制 R0 的 w:tr XML 节点, 清空内容后写入新文本。

    这样做的好处:
        - 新行自动继承 R0 的 trPr / tcPr / tblPr 样式 (列宽、对齐、边框)
        - 不需要从零构造 w:tc, 降低 XML 出错风险

    Args:
        doc:           Document 对象 (hyperlink 注册到 doc.part 关系, 必须传)
        hyperlink_col: 要做超链接的列索引 (None=不做)
        hyperlink_url: 链接 URL (空字符串=不做)
    """
    ref_tr = tbl.rows[0]._tr

    # 1. 复制 R0 的 tr 节点 (含 trPr)
    template_tr = deepcopy(ref_tr)

    # 2. 删除所有 tc
    for tc in list(template_tr.findall(qn("w:tc"))):
        template_tr.remove(tc)

    # 3. 移除 tblHeader 标记 (新数据行不是表头)
    trPr = template_tr.find(qn("w:trPr"))
    if trPr is not None:
        tblHeader = trPr.find(qn("w:tblHeader"))
        if tblHeader is not None:
            trPr.remove(tblHeader)

    # 4. 按 cells_text 重建 tc
    ref_tcs = ref_tr.findall(qn("w:tc"))
    for col_idx, (text, ref_tc) in enumerate(zip(cells_text, ref_tcs)):
        tc = deepcopy(ref_tc)
        # 清空 tc 内所有 w:t
        for t_el in list(tc.iter(qn("w:t"))):
            t_el.text = ""
        # 清空第一个 w:p 的所有 w:r
        p = tc.find(qn("w:p"))
        if p is not None:
            for r in list(p.findall(qn("w:r"))):
                p.remove(r)
            # 决定是否做超链接
            if hyperlink_col is not None and col_idx == hyperlink_col and hyperlink_url:
                link_run = _build_hyperlink_run_xml(doc, text or "", hyperlink_url)
                p.append(link_run)
            else:
                # 写入新 run
                r = _build_run_xml(text or "")
                p.append(r)
        template_tr.append(tc)

    tbl._tbl.append(template_tr)


def _build_run_xml(text: str):
    """构造一个 w:r 节点: SimSun 10pt + 保留空格的 w:t。"""
    r = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")

    # 字体 (eastAsia 关键, 否则中文 fallback)
    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:ascii"), "SimSun")
    rFonts.set(qn("w:eastAsia"), "SimSun")
    rFonts.set(qn("w:hAnsi"), "SimSun")
    rFonts.set(qn("w:cs"), "SimSun")
    rPr.append(rFonts)

    # 字号 20 (10pt)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), "20")
    rPr.append(sz)

    r.append(rPr)

    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    r.append(t)
    return r


def _set_cell_text(cell, text: str, *, bold: bool = False, size: int = 10) -> None:
    """表头单元格文本写入 (复用 audit._set_cell_text 字体处理)。"""
    cell.text = ""
    p = cell.paragraphs[0]
    run = p.add_run(text)
    run.font.size = Pt(size)
    run.bold = bold
    run.font.name = "SimSun"
    rPr = run._element.rPr
    rPr.rFonts.set(qn("w:eastAsia"), "SimSun")
    rPr.rFonts.set(qn("w:cs"), "SimSun")
    rPr.rFonts.set(qn("w:hAnsi"), "SimSun")


# =============================================================================
# 超链接 (项目名称 → URL)
# =============================================================================

def _build_hyperlink_run_xml(doc: Document, text: str, url: str):
    """构造一个超链接 run: 蓝色下划线, 点击跳转到 url。

    Word OOXML 写法:
        <w:hyperlink r:id="rIdN">
            <w:r>
                <w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr>
                <w:t>项目名称</w:t>
            </w:r>
        </w:hyperlink>
    """
    part = doc.part
    # 1. 在 /word/_rels/document.xml.rels 添加 External 关系
    rId = part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )

    # 2. 构造 w:hyperlink 节点
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), rId)

    # 3. 构造 run (蓝色下划线)
    r = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")
    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:ascii"), "SimSun")
    rFonts.set(qn("w:eastAsia"), "SimSun")
    rFonts.set(qn("w:hAnsi"), "SimSun")
    rFonts.set(qn("w:cs"), "SimSun")
    rPr.append(rFonts)
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    rPr.append(color)
    u = OxmlElement("w:u")
    u.set(qn("w:val"), "single")
    rPr.append(u)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), "20")
    rPr.append(sz)
    r.append(rPr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    r.append(t)

    hyperlink.append(r)
    return hyperlink


# =============================================================================
# 表格自适应 (auto-fit to content)
# =============================================================================

def _autofit_table(tbl) -> None:
    """让 Word 表格根据内容自动调整列宽 + 行高。

    设置:
        1) tbl.tblPr 加 <w:tblLayout w:type="autofit"/> → 列宽按内容比例分配
        2) 表格总宽 100% (tblW pct=5000) → 占满页面可用宽度
        3) trHeightRule "atLeast" + 默认行高 → 行高按内容自动撑开 (不固定)
    """
    tblPr = tbl._tbl.find(qn("w:tblPr"))
    if tblPr is None:
        tblPr = OxmlElement("w:tblPr")
        tbl._tbl.insert(0, tblPr)

    # 1) 删旧 tblLayout, 加 autofit
    old_layout = tblPr.find(qn("w:tblLayout"))
    if old_layout is not None:
        tblPr.remove(old_layout)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "autofit")
    tblPr.append(layout)

    # 2) 表格总宽 100% (pct=5000 = 100%)
    old_w = tblPr.find(qn("w:tblW"))
    if old_w is not None:
        tblPr.remove(old_w)
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), "5000")
    tblW.set(qn("w:type"), "pct")
    tblPr.append(tblW)

    # 3) 网格列也按比例重设 (百分比, 总和 5000 = 100%)
    #    从 _NEW_WIDTHS_CM 重算比例
    total = sum(_NEW_WIDTHS_CM)
    grid = tbl._tbl.find(qn("w:tblGrid"))
    if grid is not None:
        cols = grid.findall(qn("w:gridCol"))
        for i, col in enumerate(cols):
            if i < len(_NEW_WIDTHS_CM):
                w_pct = int(round(_NEW_WIDTHS_CM[i] / total * 5000))
                col.set(qn("w:w"), str(w_pct))

    # 4) 行的 trHeight 设 atLeast (按内容自动撑高)
    for tr in tbl._tbl.findall(qn("w:tr")):
        trPr = tr.find(qn("w:trPr"))
        if trPr is None:
            trPr = OxmlElement("w:trPr")
            tr.insert(0, trPr)
        # 不强制行高 → 让 Word 按内容算
        old_h = trPr.find(qn("w:trHeight"))
        if old_h is not None:
            trPr.remove(old_h)
        # atLeast 380 twips ≈ 0.67cm, 一行字的最小高度
        trHeight = OxmlElement("w:trHeight")
        trHeight.set(qn("w:val"), "380")
        trHeight.set(qn("w:hRule"), "atLeast")
        trPr.append(trHeight)


def _truncate(text: str, max_len: int) -> str:
    """字符串截断, 加省略号。"""
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


# =============================================================================
# 0.7.x: 公众号表格块 (Table 4+) — 在 docx 末尾追加若干独立 Table
# =============================================================================

def append_wechat_blocks(
    doc: Document,
    articles: list[dict[str, Any]],
    *,
    section_title: str = "招标动态·全军武器装备采购信息网（公众号）",
) -> dict[str, Any]:
    """在 doc 末尾追加若干个公众号表格块, 每篇 1 个独立 Table (0.7.x 新增)。

    行为:
      1. 加 1 个章节大标题段落 (只在有数据时加)
      2. 每篇文章 = 1 个独立 Table:
         - 第 1 行合并所有单元格, 写文章标题 (Q3)
         - 第 2..N+1 行 RSS 原表 1:1 还原 (Q1 照搬, 不重排)
         - 跳过图片 (Q4): cells 已是纯文本

    Args:
        doc:           Document 对象 (在 fill_info_template 内已 open, 直接 append)
        articles:      公众号文章 records (来自 brief.wechat_articles), 每条格式:
                       {
                         "title": "2026年07月03日...",
                         "table_rows": [["序号", "项目名称", ...], ["1", "...", ...], ...],
                         "sector": "...",
                         "summary": "...",
                         "url": "...",
                       }
        section_title: 整段的章节大标题

    Returns:
        {
          "added": int,            # 实际追加的 Table 数
          "blocks": [{"title": str}],  # 追加的标题列表
          "skipped_empty": int,    # 表格为空的文章数 (跳过)
        }
    """
    if not articles:
        return {"added": 0, "blocks": [], "skipped_empty": 0}

    # 1) 章节大标题段落
    title_p = doc.add_paragraph()
    run = title_p.add_run(section_title)
    run.bold = True
    run.font.size = Pt(14)

    added = 0
    skipped_empty = 0
    blocks: list[dict[str, Any]] = []

    for i, art in enumerate(articles):
        rows = art.get("table_rows") or []
        if not rows:
            skipped_empty += 1
            logger.debug("[wechat-docx] 跳过空表格: article[%d] title=%s", i, art.get("title", "")[:40])
            continue
        title = art.get("title") or ""
        _append_wechat_table(doc, title=title, rows=rows)
        blocks.append({"title": title})
        added += 1

    return {"added": added, "blocks": blocks, "skipped_empty": skipped_empty}


def _append_wechat_table(doc: Document, *, title: str, rows: list[list[str]]) -> None:
    """在 doc 末尾 append 1 个独立 Table, 第 1 行合并单元格写标题 (0.7.x 新增)。

    表格结构 (按 Q1/Q3 决定):
      - 第 1 行: 合并所有单元格, 写文章标题 (Q3)
      - 第 2 行: 原 rows[0] (表头: 序号/项目名称/... 等列名, 完整保留)
      - 第 3..N+1 行: 原 rows[1..] (数据, 原样还原)

    Args:
        doc:   Document 对象
        title: 文章标题 (合并到第 1 行)
        rows:  RSS 原表二维数组 [[col1, col2, ...], ...], 含原表头作为 rows[0]
    """
    if not rows:
        return

    # 统一列数 (取所有行的最大列数, 不足填空字符串)
    col_count = max(len(r) for r in rows)
    norm_rows = [r + [""] * (col_count - len(r)) for r in rows]

    # 创建表格: 1 行标题 + len(rows) 行数据 (含原表头)
    table = doc.add_table(rows=len(norm_rows) + 1, cols=col_count)
    table.style = "Table Grid"

    # 第 1 行: 合并所有单元格, 写文章标题 (Q3)
    first_row = table.rows[0]
    merged_cell = first_row.cells[0]
    for j in range(1, col_count):
        merged_cell.merge(first_row.cells[j])
    merged_cell.text = title
    for para in merged_cell.paragraphs:
        for run in para.runs:
            run.bold = True
            run.font.size = Pt(11)
            run.font.name = "SimSun"
            rPr = run._element.rPr
            if rPr is not None:
                rPr.rFonts.set(qn("w:eastAsia"), "SimSun")
                rPr.rFonts.set(qn("w:cs"), "SimSun")
                rPr.rFonts.set(qn("w:hAnsi"), "SimSun")

    # 第 2..N+1 行: 原 rows 原样还原 (含原表头, Q1 照搬)
    for i, row in enumerate(norm_rows):
        for j, val in enumerate(row):
            cell = table.rows[i + 1].cells[j]
            cell.text = val if val else ""
            for para in cell.paragraphs:
                for run in para.runs:
                    run.font.size = Pt(9)
                    run.font.name = "SimSun"
                    rPr = run._element.rPr
                    if rPr is not None:
                        rPr.rFonts.set(qn("w:eastAsia"), "SimSun")
                        rPr.rFonts.set(qn("w:cs"), "SimSun")
                        rPr.rFonts.set(qn("w:hAnsi"), "SimSun")


__all__ = [
    "fill_info_template",
    "append_wechat_blocks",
    "TEMPLATE_PATH",
    "_NEW_WIDTHS_CM",
]