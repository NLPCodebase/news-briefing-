"""主流程:采集 → 去重 → 屏蔽 → 新鲜度 → 累积库 → 信息收集 3 表 → Word + 邮件。

0.5.x 改造:
  - 累积库 (archive.py) append 在跨次去重之前 → 累积库成为事实库
  - 主路径走 process_info (信息收集 3 张表) + info_template.fill_info_template
  - 邮件挂 1 个 docx 附件 (信息收集 Word)
  - 审计报告 access_audit_{run_id}.docx 保留本地落盘, 不发邮件
  - 旧 process_dual (邮件商机日报) 走 .env INFO_MODE=classic 回退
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
from .config import AUDIT_DIR, DATA_DIR, INFO_DIR, LOGS_DIR, get_config, load_user_profile
from .dedup_state import get_recent_urls, record_run
from .enrich import enrich_brief
from .info_template import fill_info_template
from .models import Brief, NewsItem
from .processor import (
    process_dual,
    process_info,
    process_today_only,
    _score_and_filter_weekly,
)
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
    """从 Brief 的 today + weekly 两段收集所有 URL, 写去重状态。

    0.4.x 起 weekly 段只包含招标信息 (weekly_competitors 已移除)。
    """
    urls: list[str] = []
    for comp in brief.today_competitors:
        for sig in comp.signals:
            if sig.url:
                urls.append(sig.url)
    for items in brief.today_tenders_by_domain.values():
        for it in items:
            if it.url:
                urls.append(it.url)
    # weekly 段 (可选, 只看招标)
    if brief.weekly_tenders_by_domain:
        for items in brief.weekly_tenders_by_domain.values():
            for it in items:
                if it.url:
                    urls.append(it.url)
    return list(dict.fromkeys(urls))


def _collect_sent_titles(brief: Brief) -> list[str]:
    """0.4.x: weekly 段只包含招标信息, 不再收集 weekly_competitors。"""
    titles: list[str] = []
    for comp in brief.today_competitors:
        for sig in comp.signals:
            if sig.title:
                titles.append(sig.title)
    for items in brief.today_tenders_by_domain.values():
        for it in items:
            if it.title:
                titles.append(it.title)
    if brief.weekly_tenders_by_domain:
        for items in brief.weekly_tenders_by_domain.values():
            for it in items:
                if it.title:
                    titles.append(it.title)
    return list(dict.fromkeys(titles))


async def _run_async(push: bool = True) -> Brief:
    _setup_logging()
    cfg = get_config()
    info_mode = os.environ.get("INFO_MODE", "info")       # 0.5.x: info (默认) | classic
    brief_mode = os.environ.get("BRIEF_MODE", "dual")     # 仅 classic 模式生效
    weekly_window_days = int(os.environ.get("WEEKLY_WINDOW_DAYS", "7"))
    competitor_window_days = int(os.environ.get("COMPETITOR_WINDOW_DAYS", "14"))
    intent_window_days = int(os.environ.get("INTENT_WINDOW_DAYS", "3"))  # 0.6.x: Table 0 意向 3 天窗口 (today + prev 2)
    purchase_window_days = int(os.environ.get("PURCHASE_WINDOW_DAYS", "3"))  # 0.6.x: Table 1 采购公告 3 天窗口
    wechat_window_days = int(os.environ.get("WECHAT_WINDOW_DAYS", "7"))  # 0.7.x: 公众号文章 7 天窗口 (含今天)
    logger.info("=" * 60)
    logger.info("开始执行 (date={}, info_mode={}, brief_mode={}, push={})",
                today_str(), info_mode, brief_mode, push)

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

    # 3. ★ 累积库: 全量 append (D-2 修复: append 在跨次去重之前; append 用 blocked, 不做 recent 过滤)
    # 累积库是"事实库"——本次 collect 到的全量都要入库, 不管 published 多旧.
    # load_today 用 collected_at 兜底, 刚 append 的条目会归入"今天"桶.
    archive = ArchiveStore()
    appended = archive.append(blocked)
    logger.info(
        "累积库 append: 新增 {} 条 (本批 {} 条, 库总条数见 archive.stats())",
        appended, len(blocked),
    )

    # 3.5 跨次去重: 仅用于"今天要发的邮件段", 不影响累积库入库
    # 邮件段用 blocked 池 (与累积库入库保持同源) 减去已发 URL.
    sent_urls = get_recent_urls()
    before = len(blocked)
    filtered = [it for it in blocked if it.url not in sent_urls]
    dup_dropped = before - len(filtered)
    if dup_dropped:
        logger.info(
            "邮件段跨次去重({}h 内已发): 丢弃 {} 条重复 URL, 保留 {} 条 (累积库不受影响)",
            int(os.environ.get("DEDUP_WINDOW_HOURS", "24")),
            dup_dropped, len(filtered),
        )

    # 2.5 新鲜度过滤 (供 snapshot 统计; 入库已不受此约束)
    recent_days = int(os.environ.get("RECENT_DAYS", "7"))
    filtered_for_archive, stats = _filter_recent(blocked, recent_days)
    if recent_days > 0:
        logger.info(
            "新鲜度过滤(RECENT_DAYS={}, cutoff={}, 仅作统计): 丢弃 {} 条过期, 保留 {} 条(含 {} 条无 published)",
            recent_days,
            stats["cutoff"].isoformat() if stats["cutoff"] else "-",
            stats["dropped"], len(filtered_for_archive), stats["kept_no_date"],
        )

    snapshot = _snapshot_stats(filtered_for_archive)   # snapshot 用全量统计
    by_source: dict[str, int] = {}
    for it in filtered_for_archive:
        by_source[it.source] = by_source.get(it.source, 0) + 1
    logger.info("数据快照: 共 {} 条 (全量); 各源: {}", snapshot["total"], by_source)

    # 4. 从累积库取两桶
    today_items: list[NewsItem]
    weekly_items: list[NewsItem]
    # 0.7.x: wechat_pool 初始化 (info 模式才装载, 其它模式保持空)
    wechat_pool: list[NewsItem] = []
    if info_mode == "info":
        # 新流程: 直接用累积库 today 段 (含跨次去重前的全量) + weekly 段
        today_items = archive.load_today()
        weekly_items = archive.load_recent(days=weekly_window_days, exclude_today=True)
        # 0.6.x: Table 0 采购意向单独 3 天窗口 (today + prev 2 天) — 防止"今天意向稀疏导致 Table 0 不足 15 行"
        intent_pool = archive.load_recent(days=intent_window_days, exclude_today=False)
        # 0.6.x: Table 1 采购公告同样 3 天窗口 — 防止"今天采购公告稀疏导致 Table 1 不足 15 行"
        purchase_pool = archive.load_recent(days=purchase_window_days, exclude_today=False)

        # 0.7.x: 公众号桶 (独立窗口, 默认 7 天, 含今天) — 仅 category=wechat-*
        raw_wechat = archive.load_recent(
            days=wechat_window_days, exclude_today=False,
        )
        wechat_pool = [
            it for it in raw_wechat
            if (it.category or "").startswith("wechat-")
        ]
        logger.info(
            "公众号桶 ({} 天窗口): 候选 {} 条, 过滤 category=wechat-* 后 {} 条",
            wechat_window_days, len(raw_wechat), len(wechat_pool),
        )
    elif brief_mode == "today_only":
        today_items = filtered
        weekly_items = []
    else:
        today_items = archive.load_today()
        weekly_items = archive.load_recent(days=weekly_window_days, exclude_today=True)
        weekly_items = [it for it in weekly_items if it.category == "tender"]
        logger.info(
            "classic 模式: weekly 段已过滤为仅招标类 (category=tender): 保留 {} 条",
            len(weekly_items),
        )

    # 4.5 ★ 竞品桶: 独立窗口 (默认 14 天, 含今天), 仅 category=competitor-*
    # Table 2 的"近 14 天竞品动态"由这段喂给 Claude, 与 weekly 招标上下文互不影响。
    competitor_items: list[NewsItem] = []
    if info_mode == "info":
        raw_competitor = archive.load_recent(
            days=competitor_window_days, exclude_today=False,
        )
        competitor_items = [
            it for it in raw_competitor
            if (it.category or "").startswith("competitor-")
        ]
        logger.info(
            "竞品桶 ({} 天窗口): 候选 {} 条, 过滤 category=competitor-* 后 {} 条",
            competitor_window_days, len(raw_competitor), len(competitor_items),
        )

    # 5. 预筛 weekly (避免塞 460 条) — 仅 classic 模式用
    if info_mode == "classic" and weekly_items:
        weekly_items = _score_and_filter_weekly(weekly_items, today_items, max_n=120)
    logger.info("两桶大小: today={}, weekly={}", len(today_items), len(weekly_items))

    # 6. Claude 处理
    info_docx_path: Path | None = None
    if info_mode == "info":
        # 0.5.x 新流程
        # 0.6.x: intent_pool (3 天窗口) 给 Table 0 用; purchase_pool (3 天窗口) 给 Table 1 用
        brief = await process_info(
            today_items, weekly_items, weekly_window_days,
            intent_pool=intent_pool if info_mode == "info" else None,
            intent_window_days=intent_window_days,
            purchase_pool=purchase_pool if info_mode == "info" else None,
            purchase_window_days=purchase_window_days,
            competitor_items=competitor_items,
            competitor_window_days=competitor_window_days,
            wechat_pool=wechat_pool,                       # 0.7.x 新增
            wechat_window_days=wechat_window_days,         # 0.7.x 新增
        )

        # 6.4 ★ 访问 plap 公告页补全 budget/max_price
        # Claude 看不到 URL 后的网页内容, 这步直接抓 HTML 解析, 填空不覆盖 Claude 已填值。
        # 默认只对 source_platform 含"军采网"的项目做访问 (竞品官网页面格式各异, 易误解析)
        try:
            enrich_stats = await enrich_brief(brief)
            logger.info(
                "URL 补全: 访问 {} 个 plap 链接, 补全 budget={}, max_price={}",
                enrich_stats["urls"], enrich_stats["filled_intent"],
                enrich_stats["filled_purchase"],
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("URL 补全阶段异常 (不影响下游): {}", e)

        # 6.5 ★ 生成信息收集 Word (横向 A4, 按 信息收集.docx 模板)
        info_docx_path = INFO_DIR / f"info_collection_{brief.date}.docx"
        try:
            fill_info_template(
                [t.model_dump() for t in brief.intent_tenders],
                [t.model_dump() for t in brief.purchase_tenders],
                [c.model_dump() for c in brief.competitor_procurement],
                info_docx_path,
                wechat_articles=[w.model_dump() for w in brief.wechat_articles],  # 0.7.x 新增
            )
            logger.info(
                "信息收集 Word 生成: {} ({:.1f} KB) — "
                "intent={} purchase={} competitors={} wechat_articles={}",
                info_docx_path, info_docx_path.stat().st_size / 1024,
                len(brief.intent_tenders), len(brief.purchase_tenders),
                len(brief.competitor_procurement), len(brief.wechat_articles),
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("信息收集 Word 生成失败: {}", e)
            info_docx_path = None

    # 6.6 ★ 空价格诊断 (0.6.x 新增): 生成 Word 后扫 Table 0/1 空价格行,
    # 分类根因 (lookup_miss/dead_link/enrich_bug/no_field), 输出诊断报告.
    # 自动修复: 若 enrich_bug, 立即 patch enrich + 重跑 enrich_brief + 重写 Word.
    if info_mode == "info" and info_docx_path and info_docx_path.exists():
        try:
            from .diagnose import diagnose_and_repair
            fixed_n, diag_md = await diagnose_and_repair(brief, info_docx_path)
            if fixed_n > 0:
                logger.info(
                    "诊断修复: 修复 {} 条空价格, 重生成 Word",
                    fixed_n,
                )
                # 重生成 Word (brief 字段已被 patch 阶段回填)
                try:
                    fill_info_template(
                        [t.model_dump() for t in brief.intent_tenders],
                        [t.model_dump() for t in brief.purchase_tenders],
                        [c.model_dump() for c in brief.competitor_procurement],
                        info_docx_path,
                        wechat_articles=[w.model_dump() for w in brief.wechat_articles],  # 0.7.x 新增
                    )
                except Exception:
                    logger.exception("诊断修复后重生成 Word 失败")
        except Exception:
            logger.exception("空价格诊断阶段异常 (不影响下游)")
    elif brief_mode == "today_only":
        brief = await process_today_only(filtered)
    else:
        brief = await process_dual(today_items, weekly_items, weekly_window_days)

    # 7. snapshot 注入
    brief.snapshot = snapshot
    brief.snapshot["archive_total"] = archive.stats().get("total")
    brief.snapshot["weekly_window_days"] = weekly_window_days
    brief.snapshot["recent_count"] = len(weekly_items)
    brief.snapshot["today_count"] = len(today_items)

    if info_mode == "info":
        logger.info(
            "Claude 生成 (info 模式): intent_tenders={} (omitted={}), "
            "purchase_tenders={} (omitted={}), competitor_procurement={}",
            len(brief.intent_tenders), brief.omitted_count.intent_omitted,
            len(brief.purchase_tenders), brief.omitted_count.purchase_omitted,
            len(brief.competitor_procurement),
        )
    else:
        logger.info(
            "Claude 生成 (classic 模式): today_competitors={} 家, today_tenders={} 条; "
            "weekly_themes={}",
            sum(1 for c in brief.today_competitors if c.signals),
            sum(len(v) for v in brief.today_tenders_by_domain.values()),
            len(brief.weekly_themes) if brief.weekly_themes else 0,
        )

    # 7.5 ★ 生成 Word 接入审计报告 (本地落盘, 不发邮件附件)
    audit_stats = audit.stats_by_source()
    audit_total = audit.total_stats()
    risk = audit.risk_rating()
    docx_path = AUDIT_DIR / f"access_audit_{audit.run_id}.docx"
    try:
        audit_to_docx(audit, brief, docx_path, raw_items=filtered_for_archive)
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
    if info_docx_path:
        brief.snapshot["info_docx"] = str(info_docx_path.relative_to(DATA_DIR.parent))
        brief.snapshot["info_docx_abs"] = str(info_docx_path)
    logger.info("合规风险评级: {} (score={}, findings={} 条)",
                risk.level, risk.score, len(risk.findings))

    # 8. 发送
    if push:
        attachment = info_docx_path if info_mode == "info" else None
        if info_mode == "info":
            # info 模式: 邮件正文渲染 (markdown 化的简短摘要) + 挂附件
            # 这里复用 renderer (Brief 现在 intent_tenders 字段是空的, 渲染会简洁)
            md = render_markdown(brief, snapshot=brief.snapshot)
            logger.info("Markdown 渲染: {} 字符 → data/briefs/brief_{}.md",
                        len(md), brief.date)
        else:
            md = render_markdown(brief, snapshot=brief.snapshot)
            logger.info("Markdown 渲染: {} 字符 → data/briefs/brief_{}.md",
                        len(md), brief.date)

        # info 模式: 邮件正文只写"见附件", 完整内容都在 docx 里
        sent = send_brief(
            brief,
            attachment_path=attachment,
            include_body=(info_mode != "info"),
        )
        record_run(_collect_sent_urls(brief), _collect_sent_titles(brief))
        logger.info(
            "邮件发送完成: 收件人 {} 人, 附件={}",
            len(sent.get("recipients", [])),
            attachment.name if attachment else "无",
        )
        logger.info("去重状态已记录: {} 条 URL", len(_collect_sent_urls(brief)))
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