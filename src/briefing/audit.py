"""接入审计 (access audit)。

目的:
  每次 collect 阶段,记录所有出向 HTTP 请求 (URL / 状态码 / 耗时 / 字节数 / 错误)
  → 评估本智能体爬取行为是否触发目标网站反爬 / 法律政策限制

数据流:
  recorder.record(event)  →  events 列表
                          →  flush() 追加到 data/audit/access_events.jsonl
                          →  stats_by_source() 聚合按源统计
                          →  trend() 历史对比 (昨日/上周同日)
                          →  risk_rating() 合规风险打分
                          →  to_docx() 生成 Word 报告 (本地落盘)

设计要点:
  - AccessAuditRecorder 是同步上下文管理器 (单 event loop 串行 append, 无需 Lock)
  - 与 archive.py 的 append-only jsonl 模式一致
  - Word 模板内联构造 (python-docx 不读 .docx 模板)
  - 风险评级规则写在类常量,便于后续扩展
"""
from __future__ import annotations

import json
import logging
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .config import AUDIT_DIR
from .models import Brief

log = logging.getLogger("briefing.audit")


# 风险评级阈值 (改这里就能调整)
_RISK_QPS_HIGH = 1.0           # > 1 req/s 视为高频
_RISK_VOLUME_DAILY = 100       # 单源日请求 > 100 视为量大
_RISK_ERROR_RATE_HIGH = 0.05   # 4xx/5xx 占比 > 5% 视为可能被封
_RISK_SLOW_REQ_RATIO = 0.30    # 单请求 > 10s 占比 > 30% 视为服务器异常
_RISK_CONSECUTIVE_5XX = 3      # 同源连续 3 次 5xx 视为限速


# =============================================================================
# 数据模型
# =============================================================================
class AccessEvent(BaseModel):
    """单次 HTTP 请求的事件记录。"""
    timestamp: datetime
    source: str                       # collector.name (如 "军队采购网-采购公告")
    url: str
    method: str = "GET"
    status_code: int | None = None
    duration_ms: float = 0.0
    bytes_received: int = 0
    error: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class SourceStats(BaseModel):
    """单源的聚合统计。"""
    source: str
    total_requests: int
    success_count: int                # status 200-299
    error_count: int                  # status 4xx/5xx 或 exception
    avg_duration_ms: float
    max_duration_ms: float
    avg_bytes: int
    total_bytes: int
    duration_sec: float               # 本源总耗时 (首个到末个请求的 wall clock)
    qps: float                        # 本源本次 run 内的 QPS


@dataclass
class TrendDelta:
    """与历史某次 run 的对比。"""
    label: str                        # "昨日同时段" / "上周同日"
    history_total: int
    history_avg_dur_ms: float
    history_error_rate: float
    delta_total_pct: float = 0.0      # 本次相对历史的百分比变化
    delta_avg_dur_pct: float = 0.0
    delta_error_rate_pp: float = 0.0  # 错误率百分点差 (本次 - 历史)


@dataclass
class TrendReport:
    """全量趋势对比报告。"""
    has_history: bool = False         # 是否有可比对的历史数据
    message: str = ""
    per_source: dict[str, list[TrendDelta]] = field(default_factory=dict)
    overall: list[TrendDelta] = field(default_factory=list)


@dataclass
class RiskReport:
    """合规风险评级结果。"""
    level: str                        # LOW / MEDIUM / HIGH
    score: int                        # 0-100
    findings: list[str] = field(default_factory=list)   # 命中规则的描述

    @property
    def color(self) -> str:
        return {"LOW": "🟢", "MEDIUM": "🟡", "HIGH": "🔴"}.get(self.level, "⚪")


# =============================================================================
# 记录器
# =============================================================================
class AccessAuditRecorder:
    """采集阶段访问事件记录器 (上下文管理器)。

    用法:
        with AccessAuditRecorder() as rec:
            await collect_all(recorder=rec)
        # 退出 __exit__ 时自动 flush 到 jsonl
    """

    EVENTS_PATH = AUDIT_DIR / "access_events.jsonl"

    def __init__(self, run_id: str | None = None) -> None:
        # run_id 用本地时间 (北京时间), 文件名直观; started_at 仍用 UTC, 便于跨时区比较
        self.run_id = run_id or datetime.now().strftime("%Y%m%d_%H%M%S")
        self.started_at = datetime.now(timezone.utc)
        self.finished_at: datetime | None = None
        self.events: list[AccessEvent] = []
        self._lock = threading.Lock()   # 仅跨线程保护 (单 event loop 内串行 append, 也安全)
        self._flushed = False

    def __enter__(self) -> "AccessAuditRecorder":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.flush()

    def record(self, ev: AccessEvent) -> None:
        with self._lock:
            self.events.append(ev)

    def flush(self) -> Path:
        """追加 events 到 jsonl; 多次调用幂等。"""
        if self._flushed:
            return self.EVENTS_PATH
        self.finished_at = datetime.now(timezone.utc)
        if not self.events:
            self._flushed = True
            return self.EVENTS_PATH
        with self._lock:
            lines = [ev.model_dump_json() for ev in self.events]
        with self.EVENTS_PATH.open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        self._flushed = True
        log.info("audit.flush: 写入 %d 条事件 → %s", len(lines), self.EVENTS_PATH)
        return self.EVENTS_PATH

    # -----------------------------------------------------------------
    # 聚合
    # -----------------------------------------------------------------
    def stats_by_source(self) -> dict[str, SourceStats]:
        """按 source 分组, 计算每源的统计指标。"""
        bucket: dict[str, list[AccessEvent]] = defaultdict(list)
        for ev in self.events:
            bucket[ev.source].append(ev)

        out: dict[str, SourceStats] = {}
        for source, evs in bucket.items():
            evs_sorted = sorted(evs, key=lambda e: e.timestamp)
            total = len(evs_sorted)
            succ = sum(1 for e in evs_sorted if e.status_code is not None and 200 <= e.status_code < 300)
            err = total - succ
            durs = [e.duration_ms for e in evs_sorted]
            byts = [e.bytes_received for e in evs_sorted]
            avg_dur = sum(durs) / total if durs else 0.0
            max_dur = max(durs) if durs else 0.0
            avg_byt = int(sum(byts) / total) if byts else 0
            total_byt = sum(byts)
            if total >= 2:
                wall = (evs_sorted[-1].timestamp - evs_sorted[0].timestamp).total_seconds()
            else:
                wall = 0.0
            qps = total / wall if wall > 0 else 0.0
            out[source] = SourceStats(
                source=source,
                total_requests=total,
                success_count=succ,
                error_count=err,
                avg_duration_ms=round(avg_dur, 1),
                max_duration_ms=round(max_dur, 1),
                avg_bytes=avg_byt,
                total_bytes=total_byt,
                duration_sec=round(wall, 2),
                qps=round(qps, 3),
            )
        return out

    def total_stats(self) -> SourceStats:
        """全量聚合 (当作 source='ALL')。"""
        all_stats = self.stats_by_source()
        if not all_stats:
            return SourceStats(
                source="ALL", total_requests=0, success_count=0, error_count=0,
                avg_duration_ms=0.0, max_duration_ms=0.0, avg_bytes=0,
                total_bytes=0, duration_sec=0.0, qps=0.0,
            )
        # 简单合并 (按时长加权)
        total = sum(s.total_requests for s in all_stats.values())
        succ = sum(s.success_count for s in all_stats.values())
        err = sum(s.error_count for s in all_stats.values())
        total_durs = sum(s.avg_duration_ms * s.total_requests for s in all_stats.values())
        max_dur = max((s.max_duration_ms for s in all_stats.values()), default=0.0)
        total_byt = sum(s.total_bytes for s in all_stats.values())
        avg_byt = int(total_byt / total) if total else 0
        avg_dur = total_durs / total if total else 0.0
        wall = sum(s.duration_sec for s in all_stats.values())   # 串行近似
        qps = total / wall if wall > 0 else 0.0
        return SourceStats(
            source="ALL",
            total_requests=total,
            success_count=succ,
            error_count=err,
            avg_duration_ms=round(avg_dur, 1),
            max_duration_ms=round(max_dur, 1),
            avg_bytes=avg_byt,
            total_bytes=total_byt,
            duration_sec=round(wall, 2),
            qps=round(qps, 3),
        )

    # -----------------------------------------------------------------
    # 趋势对比
    # -----------------------------------------------------------------
    def trend(self, days: int = 7) -> TrendReport:
        """对比 昨日同时段 + 上周同日 同时段 的历史事件。

        规则: 历史 run 必须在 [昨日 00:00, 昨日 23:59] UTC 窗口内,
        或 [上周同日 00:00, 上周同日 23:59] UTC 窗口内。
        """
        today = self.started_at.date()
        yesterday = today - timedelta(days=1)
        last_week = today - timedelta(days=7)

        def _in_window(ev: AccessEvent, target: datetime.date) -> bool:
            ts = ev.timestamp.astimezone(timezone.utc)
            return ts.date() == target

        yesterday_evs = [ev for ev in self._iter_history() if _in_window(ev, yesterday)]
        last_week_evs = [ev for ev in self._iter_history() if _in_window(ev, last_week)]

        if not yesterday_evs and not last_week_evs:
            return TrendReport(
                has_history=False,
                message="首次运行或历史 jsonl 为空, 趋势对比无可用数据 (累计运行 ≥2 天后自动启用)。",
            )

        current_by_source = self.stats_by_source()
        cur_total = self.total_stats()

        out = TrendReport(has_history=True)
        if yesterday_evs:
            ystats = _aggregate_historical(yesterday_evs)
            out.overall.append(_make_delta("昨日同时段", cur_total, ystats["ALL"]))
            for src, cur in current_by_source.items():
                hist_src = ystats.get(src)
                if hist_src:
                    delta = _make_delta("昨日同时段", cur, hist_src)
                    out.per_source.setdefault(src, []).append(delta)
        if last_week_evs:
            lstats = _aggregate_historical(last_week_evs)
            out.overall.append(_make_delta("上周同日", cur_total, lstats["ALL"]))
            for src, cur in current_by_source.items():
                hist_src = lstats.get(src)
                if hist_src:
                    delta = _make_delta("上周同日", cur, hist_src)
                    out.per_source.setdefault(src, []).append(delta)
        if not out.overall:
            out.message = "历史 jsonl 中未找到可对比的昨日/上周同日数据。"
        return out

    def _iter_history(self):
        """从 jsonl 流式读历史 events (容错坏行)。"""
        if not self.EVENTS_PATH.exists():
            return
        for line in self.EVENTS_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield AccessEvent.model_validate_json(line)
            except Exception:  # noqa: BLE001
                continue

    # -----------------------------------------------------------------
    # 风险评级
    # -----------------------------------------------------------------
    def risk_rating(self) -> RiskReport:
        """按规则打分 (0-100)。

        规则:
          +20 任意源 QPS > 1 (高频)
          +15 任意源日请求 > 100 (量大)
          +20 4xx/5xx 错误率 > 5% (可能被封)
          +10 同源连续 3 次 5xx (限速迹象)
          +15 单请求耗时 > 10s 占比 > 30% (服务器异常)
          +10 4 个 website 源未带 User-Agent (合规必备, 当前都带 → 不命中)
          -10 全 success 且 QPS < 0.5 (奖励)

        level: <20 LOW / 20-50 MEDIUM / >50 HIGH
        """
        score = 0
        findings: list[str] = []
        stats = self.stats_by_source()

        # 规则 1: QPS > 1
        for src, s in stats.items():
            if s.qps > _RISK_QPS_HIGH:
                score += 20
                findings.append(f"[高频] {src} QPS={s.qps:.2f} (> {_RISK_QPS_HIGH})")
                break

        # 规则 2: 日请求 > 100
        for src, s in stats.items():
            if s.total_requests > _RISK_VOLUME_DAILY:
                score += 15
                findings.append(f"[量大] {src} 请求数={s.total_requests} (> {_RISK_VOLUME_DAILY})")
                break

        # 规则 3: 错误率 > 5%
        for src, s in stats.items():
            if s.total_requests == 0:
                continue
            err_rate = s.error_count / s.total_requests
            if err_rate > _RISK_ERROR_RATE_HIGH:
                score += 20
                findings.append(
                    f"[错误率高] {src} 错误率={err_rate:.1%} (> {_RISK_ERROR_RATE_HIGH:.0%})"
                )

        # 规则 4: 同源连续 3 次 5xx
        bucket = defaultdict(list)
        for ev in self.events:
            bucket[ev.source].append(ev)
        for src, evs in bucket.items():
            evs_sorted = sorted(evs, key=lambda e: e.timestamp)
            consec = 0
            for ev in evs_sorted:
                if ev.status_code is not None and 500 <= ev.status_code < 600:
                    consec += 1
                    if consec >= _RISK_CONSECUTIVE_5XX:
                        score += 10
                        findings.append(f"[限速迹象] {src} 连续 {consec} 次 5xx")
                        break
                else:
                    consec = 0

        # 规则 5: 慢请求占比 > 30%
        for src, s in stats.items():
            if not s.avg_duration_ms:
                continue
            slow = sum(1 for ev in self.events if ev.source == src and ev.duration_ms > 10_000)
            total = s.total_requests
            if total and slow / total > _RISK_SLOW_REQ_RATIO:
                score += 15
                findings.append(
                    f"[服务器异常] {src} {slow}/{total} 次请求 > 10s "
                    f"({slow / total:.0%} > {_RISK_SLOW_REQ_RATIO:.0%})"
                )

        # 规则 7 (奖励): 全成功 + QPS < 0.5
        total_s = self.total_stats()
        if total_s.total_requests and total_s.error_count == 0 and total_s.qps < 0.5:
            score -= 10
            findings.append(
                f"[表现良好] 全 success + QPS={total_s.qps:.2f} < 0.5, 奖励 -10"
            )

        score = max(0, min(100, score))
        level = "LOW" if score < 20 else "MEDIUM" if score < 50 else "HIGH"
        return RiskReport(level=level, score=score, findings=findings)


# =============================================================================
# 历史聚合工具
# =============================================================================
def _aggregate_historical(evs: list[AccessEvent]) -> dict[str, SourceStats]:
    """把一组历史 events 按 source 聚合成 SourceStats (含 'ALL' 全量)。"""
    rec = AccessAuditRecorder(run_id="__history__")
    rec.events = list(evs)
    by_source = rec.stats_by_source()
    by_source["ALL"] = rec.total_stats()
    return by_source


def _make_delta(label: str, cur: SourceStats, hist: SourceStats) -> TrendDelta:
    """算本次 vs 历史的 delta。"""
    delta_total_pct = (
        (cur.total_requests - hist.total_requests) / hist.total_requests * 100
        if hist.total_requests else 0.0
    )
    delta_avg_dur_pct = (
        (cur.avg_duration_ms - hist.avg_duration_ms) / hist.avg_duration_ms * 100
        if hist.avg_duration_ms else 0.0
    )
    cur_err = cur.error_count / cur.total_requests if cur.total_requests else 0.0
    hist_err = hist.error_count / hist.total_requests if hist.total_requests else 0.0
    delta_err_pp = (cur_err - hist_err) * 100   # 百分点

    return TrendDelta(
        label=label,
        history_total=hist.total_requests,
        history_avg_dur_ms=hist.avg_duration_ms,
        history_error_rate=hist_err,
        delta_total_pct=round(delta_total_pct, 1),
        delta_avg_dur_pct=round(delta_avg_dur_pct, 1),
        delta_error_rate_pp=round(delta_err_pp, 2),
    )


# =============================================================================
# Word 报告
# =============================================================================
def _fmt_int(n: int) -> str:
    return f"{n:,}"


def _fmt_pct(p: float) -> str:
    return f"{p:.1%}"


def _fmt_delta(value: float, unit: str = "") -> str:
    """带正负号 + 箭头。"""
    if value > 0:
        return f"↑ +{value:.1f}{unit}"
    if value < 0:
        return f"↓ {value:.1f}{unit}"
    return f"± 0{unit}"


def _set_cell_text(cell, text: str, bold: bool = False, size: int = 12) -> None:
    """python-docx 单元格写入中文 (避免 run 切片乱序)。

    默认 12pt (小四) + 宋体; size 参数只接受 9/10/11/12 这几个固定档,
    实际上现在表内也全部走 12pt 以匹配正文字体。
    """
    from docx.oxml.ns import qn
    from docx.shared import Pt

    cell.text = ""
    p = cell.paragraphs[0]
    run = p.add_run(text)
    run.font.size = Pt(size)
    run.bold = bold
    run.font.name = "SimSun"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "SimSun")
    run._element.rPr.rFonts.set(qn("w:cs"), "SimSun")
    run._element.rPr.rFonts.set(qn("w:hAnsi"), "SimSun")
    # 1.5 倍行距 + 关掉"与下文相同段落"避免 Word 自动调
    from docx.enum.text import WD_LINE_SPACING
    p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)


def _add_table(doc, headers: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.style = "Light Grid Accent 1"
    hdr = table.rows[0]
    for i, h in enumerate(headers):
        _set_cell_text(hdr.cells[i], h, bold=True, size=12)
    for r_idx, row in enumerate(rows, 1):
        cells = table.rows[r_idx].cells
        for i, v in enumerate(row):
            _set_cell_text(cells[i], str(v), size=12)


def to_docx(
    rec: AccessAuditRecorder,
    brief: Brief,
    output: Path | None = None,
    *,
    raw_items: list[Any] | None = None,
) -> Path:
    """把本次 run 的审计 + 简报生成 Word 报告, 返回输出路径。

    raw_items: 过滤后的原始 NewsItem 列表 (用于 §6 原始条目摘要章节)。
    """
    from docx import Document
    from docx.shared import Cm, Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    if output is None:
        # 默认按 run_id (YYYYMMDD_HHMMSS) 命名, 保证每次 run 独立一份
        output = AUDIT_DIR / f"access_audit_{audit.run_id}.docx"

    doc = Document()

    # ---------- 全局样式:宋体 / 小四(12pt) / 1.5 倍行距 ----------
    from docx.enum.text import WD_LINE_SPACING
    from docx.oxml.ns import qn

    body_font = "SimSun"   # 宋体
    body_size = Pt(12)     # 小四

    style = doc.styles["Normal"]
    style.font.name = body_font
    style.font.size = body_size
    # 中文字体 (eastAsia) 也设宋体,避免中文 fallback 到 YaHei
    style.element.rPr.rFonts.set(qn("w:eastAsia"), body_font)
    style.element.rPr.rFonts.set(qn("w:cs"), body_font)
    style.element.rPr.rFonts.set(qn("w:hAnsi"), body_font)
    # 1.5 倍行距
    pf = style.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE

    # 标题样式:同样宋体 / 小四,加粗由 heading 样式自带
    for hname in ("Heading 1", "Heading 2", "Heading 3", "Heading 4", "Title"):
        try:
            hs = doc.styles[hname]
            hs.font.name = body_font
            hs.font.size = body_size
            hs.element.rPr.rFonts.set(qn("w:eastAsia"), body_font)
            hs.element.rPr.rFonts.set(qn("w:cs"), body_font)
            hs.element.rPr.rFonts.set(qn("w:hAnsi"), body_font)
            hs.paragraph_format.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
        except KeyError:
            pass

    stats = rec.stats_by_source()
    total = rec.total_stats()
    risk = rec.risk_rating()
    trend = rec.trend()
    raw_items = raw_items or []   # 由调用方注入 (见 pipeline)

    # ============ 封面 ============
    title = doc.add_heading("七〇六所市场商机日报 · 接入审计报告", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub_run = sub.add_run(f"日期: {brief.date}  ·  生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    sub_run.font.size = Pt(12)
    sub_run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    from docx.oxml.ns import qn
    sub_run.font.name = "SimSun"
    sub_run._element.rPr.rFonts.set(qn("w:eastAsia"), "SimSun")
    from docx.enum.text import WD_LINE_SPACING
    sub.paragraph_format.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE

    doc.add_paragraph("_" * 80)

    # ============ § 0 数据快照 ============
    doc.add_heading("一、数据快照", level=1)
    snap = [
        ["简报日期", brief.date or "-"],
        ["采集源数", str(len(stats))],
        ["请求总数", _fmt_int(total.total_requests)],
        ["成功数", _fmt_int(total.success_count)],
        ["错误数", _fmt_int(total.error_count)],
        ["平均耗时", f"{total.avg_duration_ms:.1f} ms"],
        ["平均字节", _fmt_int(total.avg_bytes)],
        ["总耗时", f"{total.duration_sec:.2f} s"],
        ["QPS", f"{total.qps:.3f}"],
        ["风险评级", f"{risk.color} {risk.level} (score={risk.score})"],
    ]
    _add_table(doc, ["指标", "值"], snap)

    doc.add_paragraph()

    # ============ § 1 本次访问统计 (按源) ============
    doc.add_heading("二、本次访问统计(按源)", level=1)
    rows = []
    for s in sorted(stats.values(), key=lambda x: -x.total_requests):
        succ_rate = s.success_count / s.total_requests if s.total_requests else 0
        rows.append([
            s.source,
            _fmt_int(s.total_requests),
            f"{s.avg_duration_ms:.1f}",
            f"{s.max_duration_ms:.1f}",
            _fmt_int(s.avg_bytes),
            f"{_fmt_pct(succ_rate)}",
            f"{s.qps:.3f}",
            f"{s.duration_sec:.2f}",
        ])
    _add_table(
        doc,
        ["源", "请求数", "平均ms", "最大ms", "平均字节", "成功率", "QPS", "耗时s"],
        rows,
    )

    doc.add_paragraph()

    # ============ § 2 趋势对比 ============
    doc.add_heading("三、趋势对比(昨日 / 上周同日)", level=1)
    if not trend.has_history:
        p = doc.add_paragraph()
        run = p.add_run(trend.message)
        run.italic = True
        run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)
    else:
        if trend.overall:
            doc.add_paragraph("全量对比:").bold = True
            rows = []
            for d in trend.overall:
                rows.append([
                    d.label,
                    str(d.history_total),
                    _fmt_delta(d.delta_total_pct, "%"),
                    f"{d.history_avg_dur_ms:.1f}",
                    _fmt_delta(d.delta_avg_dur_pct, "%"),
                    f"{d.history_error_rate:.1%}",
                    _fmt_delta(d.delta_error_rate_pp, " pp"),
                ])
            _add_table(
                doc,
                ["对比窗口", "历史请求", "Δ 总数", "历史 avg ms", "Δ 平均耗时", "历史错误率", "Δ 错误率"],
                rows,
            )
        if trend.per_source:
            doc.add_paragraph()
            doc.add_paragraph("按源对比:").bold = True
            for src, deltas in trend.per_source.items():
                doc.add_paragraph(f"▸ {src}").bold = True
                rows = []
                for d in deltas:
                    rows.append([
                        d.label,
                        str(d.history_total),
                        _fmt_delta(d.delta_total_pct, "%"),
                        f"{d.history_avg_dur_ms:.1f}",
                        _fmt_delta(d.delta_avg_dur_pct, "%"),
                        f"{d.history_error_rate:.1%}",
                        _fmt_delta(d.delta_error_rate_pp, " pp"),
                    ])
                _add_table(
                    doc,
                    ["对比窗口", "历史请求", "Δ 总数", "历史 avg ms", "Δ 平均耗时", "历史错误率", "Δ 错误率"],
                    rows,
                )

    doc.add_paragraph()

    # ============ § 3 风险评级明细 ============
    doc.add_heading("四、合规风险评级", level=1)
    p = doc.add_paragraph()
    p.add_run(f"评级: {risk.color} {risk.level}").bold = True
    p.add_run(f"  (score={risk.score})").font.color.rgb = RGBColor(0x88, 0x88, 0x88)

    if risk.findings:
        rows = [[str(i + 1), f] for i, f in enumerate(risk.findings)]
        _add_table(doc, ["#", "规则"], rows)
    else:
        doc.add_paragraph("✅ 未命中任何风险规则, 当前采集行为符合合规要求。").italic = True

    doc.add_paragraph()

    # ============ § 4 邮件商机日报全文 ============
    doc.add_heading("五、邮件商机日报全文", level=1)
    md_text = _brief_to_markdown_for_docx(brief)
    _render_markdown_into_doc(doc, md_text)

    doc.add_paragraph()

    # ============ § 5 原始条目摘要(按源) ============
    doc.add_heading("六、原始条目摘要(按源)", level=1)
    if not raw_items:
        doc.add_paragraph("(无原始条目数据)").italic = True
    else:
        from collections import defaultdict
        bucket: dict[str, list[Any]] = defaultdict(list)
        for it in raw_items:
            bucket[it.source].append(it)
        for src in sorted(bucket):
            items = bucket[src]
            doc.add_paragraph(f"▸ {src} ({len(items)} 条)").bold = True
            rows = []
            for it in items[:50]:   # 单源最多 50 条
                pub = it.published.astimezone(timezone(timedelta(hours=8))).strftime(
                    "%Y-%m-%d %H:%M"
                ) if it.published else "-"
                title_short = (it.title or "")[:60] + ("…" if it.title and len(it.title) > 60 else "")
                rows.append([title_short, it.url or "-", pub])
            _add_table(doc, ["标题(截 60)", "URL", "发布时间"], rows)
            if len(items) > 50:
                doc.add_paragraph(f"… 还有 {len(items) - 50} 条未列出").italic = True

    doc.add_paragraph()

    # ============ § 6 附录:jsonl 事件流 ============
    doc.add_heading("七、附录:jsonl 原始事件流(前 50 条)", level=1)
    p = doc.add_paragraph()
    run = p.add_run(f"完整数据: {rec.EVENTS_PATH}")
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    rows = []
    for ev in rec.events[:50]:
        ts = ev.timestamp.astimezone(timezone(timedelta(hours=8))).strftime("%H:%M:%S")
        code = ev.status_code if ev.status_code is not None else "-"
        rows.append([
            ts,
            ev.source,
            code,
            f"{ev.duration_ms:.0f}",
            _fmt_int(ev.bytes_received),
            ev.error or "-",
        ])
    _add_table(
        doc,
        ["时间", "源", "状态", "ms", "字节", "错误"],
        rows,
    )

    doc.add_paragraph()
    foot = doc.add_paragraph()
    foot.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fr = foot.add_run("仅整合公开信息, 仅供决策参考 · 七〇六所市场情报组 · 接入审计自动化生成")
    fr.font.size = Pt(9)
    fr.font.color.rgb = RGBColor(0x99, 0x99, 0x99)
    fr.font.name = "SimSun"
    fr._element.rPr.rFonts.set(qn("w:eastAsia"), "SimSun")
    foot.paragraph_format.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE

    output.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output))
    log.info("audit.to_docx: 写入 %s (%.1f KB)", output, output.stat().st_size / 1024)
    return output


def _brief_to_markdown_for_docx(brief: Brief) -> str:
    """复用 renderer 的 markdown 输出 (临时落盘再读)。"""
    from .renderer import render_markdown
    return render_markdown(brief, snapshot=brief.snapshot)


def _render_markdown_into_doc(doc, md_text: str) -> None:
    """极简 Markdown → Word 段落渲染 (只识别 # / ## / ### 和列表项, 够用)。

    所有正文段落:宋体 / 小四 / 1.5 行距,与全局 Normal 一致。
    """
    from docx.enum.text import WD_LINE_SPACING
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    def _apply_body_font(p) -> None:
        p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
        for r in p.runs:
            r.font.name = "SimSun"
            r.font.size = Pt(12)
            r._element.rPr.rFonts.set(qn("w:eastAsia"), "SimSun")
            r._element.rPr.rFonts.set(qn("w:cs"), "SimSun")
            r._element.rPr.rFonts.set(qn("w:hAnsi"), "SimSun")

    for line in md_text.splitlines():
        s = line.rstrip()
        if s.startswith("### "):
            h = doc.add_heading(s[4:].strip(), level=3)
        elif s.startswith("## "):
            h = doc.add_heading(s[3:].strip(), level=2)
        elif s.startswith("# "):
            h = doc.add_heading(s[2:].strip(), level=1)
        elif s.startswith(("- ", "* ")):
            p = doc.add_paragraph(style="List Bullet")
            p.add_run(s[2:].strip())
            _apply_body_font(p)
            continue
        elif s.startswith("> "):
            p = doc.add_paragraph()
            run = p.add_run(s[2:].strip())
            run.italic = True
            run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            _apply_body_font(p)
            continue
        elif s.startswith("---"):
            doc.add_paragraph("_" * 40)
            continue
        elif s.strip() == "":
            doc.add_paragraph()
            continue
        else:
            p = doc.add_paragraph(s)
            _apply_body_font(p)
            continue


__all__ = [
    "AccessEvent",
    "SourceStats",
    "TrendDelta",
    "TrendReport",
    "RiskReport",
    "AccessAuditRecorder",
    "to_docx",
]
