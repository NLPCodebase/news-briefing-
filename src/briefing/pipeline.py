"""主流程:采集 → 去重 → 屏蔽 → 新鲜度 → 累积库 → 两段式简报 → 邮件。

适配本期「七〇六所市场商机日报」:
  - 累积库 (archive.py): 每天 collect 后 append, 给 weekly 段提供数据源
  - 两段式 Brief: today_* (当天) + weekly_* (近一周重要)
  - BRIEF_MODE=dual (默认) | today_only (回退)
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from datetime import datetime, timezone, timedelta

from loguru import logger

from .archive import ArchiveStore
from .audit import AccessAuditRecorder, to_docx as audit_to_docx
from .collectors import collect_all
from .config import AUDIT_DIR, DATA_DIR, LOGS_DIR, get_config, load_user_profile
from .dedup_state import get_recent_urls, record_run
from .models import Brief, NewsItem
from .processor import process_dual, process_today_only, _score_and_filter_weekly
from .push.mail import send_brief, send_error_notice
from .renderer import render_markdown
from .utils import dedupe, dump_json, filter_blocklist, today_str


def _setup_logging() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.add(sys.stderr, level="INFO",
               format="<green>{time:HH:mm:ss}</green> | <level>{level:<5}</level> | {message}")
    logger.add(LOGS_DIR / "briefing.log", level="DEBUG", rotation="10 MB", retention=14,
               encoding="utf-8", enqueue=True)

    class _InterceptHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            try:
                level = logger.level(record.levelname).name
            except ValueError:
                level = record.levelno
            logger.opt(depth=6, exception=record.exc_info).log(level, record.getMessage())

    logging.basicConfig(handlers=[_InterceptHandler()], level=0, force=True)


def _filter_recent(items: list[NewsItem], recent_days: int) -> tuple[list[NewsItem], dict]:
    """按 published 时间过滤掉 N 天前的条目。

    - 有 published 且 < cutoff：丢弃
    - 有 published 且 >= cutoff：保留
    - 没有 published：保留（很多政府采购页 / 官网 HTML 不带发布时间）
      但会计入 "无 published" 统计。
    """
    if recent_days <= 0:
        return items, {"dropped": 0, "kept_no_date": 0, "cutoff": None}
    cutoff = datetime.now(timezone.utc) - timedelta(days=recent_days)
    kept, dropped, no_date = [], 0, 0
    for it in items:
        if it.published is None:
            kept.append(it)
            no_date += 1
        elif it.published >= cutoff:
            kept.append(it)
        else:
            dropped += 1
    return kept, {"dropped": dropped, "kept_no_date": no_date, "cutoff": cutoff}


def _snapshot_stats(items: list[NewsItem]) -> dict:
    """简报头的「数据快照」:总条数、最新条目本地时间、无 published 的条数。"""
    published = [it.published for it in items if it.published is not None]
    if published:
        norm = [p if p.tzinfo else p.replace(tzinfo=timezone.utc) for p in published]
        latest_local = max(norm).astimezone(timezone(timedelta(hours=8)))
        latest_str = latest_local.strftime("%Y-%m-%d %H:%M")
    else:
        latest_str = None
    return {
        "total": len(items),
        "latest": latest_str,
        "no_date": len(items) - len(published),
    }


def _collect_sent_urls(brief: Brief) -> list[str]:
    """从 Brief 的 today + weekly 两段收集所有 URL, 写去重状态。"""
    urls: list[str] = []
    for comp in brief.today_competitors:
        for sig in comp.signals:
            if sig.url:
                urls.append(sig.url)
    for items in brief.today_tenders_by_domain.values():
        for it in items:
            if it.url:
                urls.append(it.url)
    # weekly 段 (可选)
    if brief.weekly_competitors:
        for comp in brief.weekly_competitors:
            for sig in comp.signals:
                if sig.url:
                    urls.append(sig.url)
    if brief.weekly_tenders_by_domain:
        for items in brief.weekly_tenders_by_domain.values():
            for it in items:
                if it.url:
                    urls.append(it.url)
    return list(dict.fromkeys(urls))


def _collect_sent_titles(brief: Brief) -> list[str]:
    titles: list[str] = []
    for comp in brief.today_competitors:
        for sig in comp.signals:
            if sig.title:
                titles.append(sig.title)
    for items in brief.today_tenders_by_domain.values():
        for it in items:
            if it.title:
                titles.append(it.title)
    if brief.weekly_competitors:
        for comp in brief.weekly_competitors:
            for sig in comp.signals:
                if sig.title:
                    titles.append(sig.title)
    if brief.weekly_tenders_by_domain:
        for items in brief.weekly_tenders_by_domain.values():
            for it in items:
                if it.title:
                    titles.append(it.title)
    return list(dict.fromkeys(titles))


async def _run_async(push: bool = True) -> Brief:
    _setup_logging()
    cfg = get_config()
    brief_mode = os.environ.get("BRIEF_MODE", "dual")
    weekly_window_days = int(os.environ.get("WEEKLY_WINDOW_DAYS", "7"))
    logger.info("=" * 60)
    logger.info("开始执行市场商机日报任务 (date={}, mode={}, push={})",
                today_str(), brief_mode, push)

    # 1. 采集 (4 个竞品 + 1 个招标) —— 同时接入审计
    audit = AccessAuditRecorder()
    raw: list[NewsItem] = []
    try:
        with audit:
            raw = await collect_all(recorder=audit)
    except Exception as e:  # noqa: BLE001
        logger.exception("采集阶段异常: {}", e)
        raise
    raw_path = DATA_DIR / "raw_items.json"
    dump_json(raw_path, [r.model_dump(mode="json") for r in raw])
    logger.info("原始条目: {}, 审计事件: {}, 写入 {}", len(raw), len(audit.events), raw_path)

    # 2. 去重 + 屏蔽词
    profile = load_user_profile()
    deduped = dedupe(raw, threshold=0.7)
    blocked = filter_blocklist(deduped, profile.get("ignore_keywords", []))
    logger.info("去重后: {}, 屏蔽词过滤后: {}", len(deduped), len(blocked))

    # 2.5 新鲜度过滤 (今天抓到的 published 都应是今天, 这步主要兜底老条目)
    recent_days = int(os.environ.get("RECENT_DAYS", "7"))
    filtered, stats = _filter_recent(blocked, recent_days)
    if recent_days > 0:
        logger.info(
            "新鲜度过滤(RECENT_DAYS={}, cutoff={}): 丢弃 {} 条过期, 保留 {} 条(含 {} 条无 published)",
            recent_days,
            stats["cutoff"].isoformat() if stats["cutoff"] else "-",
            stats["dropped"], len(filtered), stats["kept_no_date"],
        )

    # 2.6 跨次简报去重 (sent_history.json 保留 72h 跨次去重)
    sent_urls = get_recent_urls()
    before = len(filtered)
    filtered = [it for it in filtered if it.url not in sent_urls]
    dup_dropped = before - len(filtered)
    if dup_dropped:
        logger.info("跨次去重({}h 内已发): 丢弃 {} 条重复 URL, 保留 {} 条",
                    int(os.environ.get("DEDUP_WINDOW_HOURS", "24")), dup_dropped, len(filtered))

    snapshot = _snapshot_stats(filtered)
    by_source: dict[str, int] = {}
    for it in filtered:
        by_source[it.source] = by_source.get(it.source, 0) + 1
    logger.info("数据快照: 共 {} 条; 各源: {}", snapshot["total"], by_source)

    # 3. 累积库: 把今天抓到的 (含跨次去重后剩下的) append 进 archive
    archive = ArchiveStore()
    appended = archive.append(filtered)
    logger.info("累积库 append: 新增 {} 条 (去重前 {} 条, 库总条数见 archive.stats())",
                appended, len(filtered))

    # 4. 从累积库取两桶
    today_items: list[NewsItem]
    weekly_items: list[NewsItem]
    if brief_mode == "today_only":
        # 回退路径: 不查累积库, 直接用今天过滤后的
        today_items = filtered
        weekly_items = []
    else:
        today_items = archive.load_today()
        weekly_items = archive.load_recent(days=weekly_window_days, exclude_today=True)

    # 5. 预筛 weekly (避免塞 460 条)
    if weekly_items:
        weekly_items = _score_and_filter_weekly(weekly_items, today_items, max_n=120)
    logger.info("两桶大小: today={}, weekly={}", len(today_items), len(weekly_items))

    # 6. Claude 处理
    if brief_mode == "today_only":
        brief = await process_today_only(filtered)
    else:
        brief = await process_dual(today_items, weekly_items, weekly_window_days)

    # 7. snapshot 注入 (现在显式是 Brief 字段, 不再用 __dict__ hack)
    brief.snapshot = snapshot
    brief.snapshot["archive_total"] = archive.stats().get("total")
    brief.snapshot["weekly_window_days"] = weekly_window_days
    brief.snapshot["recent_count"] = len(weekly_items)
    brief.snapshot["today_count"] = len(today_items)

    logger.info(
        "Claude 生成: today_competitors={} 家, today_tenders={} 条, today_actions={} 条; "
        "weekly_competitors={}, weekly_themes={}",
        sum(1 for c in brief.today_competitors if c.signals),
        sum(len(v) for v in brief.today_tenders_by_domain.values()),
        len(brief.today_actions),
        len(brief.weekly_competitors) if brief.weekly_competitors else 0,
        len(brief.weekly_themes) if brief.weekly_themes else 0,
    )

    # 7.5 ★ 生成 Word 接入审计报告 (本地落盘, 不发邮件附件)
    audit_stats = audit.stats_by_source()
    audit_total = audit.total_stats()
    risk = audit.risk_rating()
    docx_path = AUDIT_DIR / f"access_audit_{brief.date}.docx"
    try:
        audit_to_docx(audit, brief, docx_path, raw_items=filtered)
        logger.info("Word 审计报告生成: {} ({:.1f} KB)",
                    docx_path, docx_path.stat().st_size / 1024)
    except Exception as e:  # noqa: BLE001
        logger.exception("Word 审计报告生成失败: {}", e)

    brief.snapshot["audit"] = {
        "events": len(audit.events),
        "sources": len(audit_stats),
        "total_requests": audit_total.total_requests,
        "success_count": audit_total.success_count,
        "error_count": audit_total.error_count,
        "avg_duration_ms": audit_total.avg_duration_ms,
        "qps": audit_total.qps,
        "docx": str(docx_path.relative_to(DATA_DIR.parent)),
        "docx_abs": str(docx_path),
        "risk_level": risk.level,
        "risk_score": risk.score,
        "risk_findings": risk.findings,
    }
    logger.info("合规风险评级: {} (score={}, findings={} 条)",
                risk.level, risk.score, len(risk.findings))

    # 8. 渲染
    md = render_markdown(brief, snapshot=brief.snapshot)
    logger.info("Markdown 渲染: {} 字符 → data/briefs/brief_{}.md", len(md), brief.date)

    # 9. 发送
    if push:
        sent = send_brief(brief)
        record_run(_collect_sent_urls(brief), _collect_sent_titles(brief))
        logger.info("去重状态已记录: {} 条 URL, 收件人 {} 人",
                    len(_collect_sent_urls(brief)), len(sent.get("recipients", [])))
    logger.info("任务完成")
    return brief


def run(push: bool = True) -> Brief:
    return asyncio.run(_run_async(push=push))


def run_with_retry(max_retries: int = 3) -> Brief | None:
    """带 3 次重试的入口;全部失败后发异常通知。"""
    last_err: Exception | None = None
    for i in range(1, max_retries + 1):
        try:
            return run(push=True)
        except Exception as e:  # noqa: BLE001
            last_err = e
            logger.exception("第 %d 次执行失败: %s", i, e)
    if last_err is not None:
        try:
            send_error_notice(str(last_err))
        except Exception:
            logger.exception("连错误通知都发送失败了")
    return None