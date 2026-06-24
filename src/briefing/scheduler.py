"""守护进程内的定时调度。

2026-06-15 升级:支持一天多次触发(早 8 / 午 12 / 晚 18),由 DAILY_RUN_HOURS(逗号分隔整点)控制。
未设置 DAILY_RUN_HOURS 时,回退到老的 DAILY_RUN_HOUR/MINUTE 单次触发。
"""
from __future__ import annotations

import asyncio
import os
from typing import List

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import get_config
from .pipeline import run_with_retry


def _parse_run_hours() -> List[int]:
    """从环境变量读 DAILY_RUN_HOURS,失败回退到 DAILY_RUN_HOUR。"""
    raw = os.environ.get("DAILY_RUN_HOURS", "").strip()
    if raw:
        try:
            hours = [int(x.strip()) for x in raw.split(",") if x.strip()]
            hours = [h for h in hours if 0 <= h <= 23]
            if hours:
                return sorted(set(hours))
        except ValueError:
            pass
    # 回退老格式
    cfg = get_config()
    return [cfg.daily_run_hour]


def start_daemon() -> None:
    cfg = get_config()
    hours = _parse_run_hours()
    minute = cfg.daily_run_minute

    sched = BlockingScheduler(timezone=cfg.timezone)
    for h in hours:
        sched.add_job(
            lambda: asyncio.run(_safe_run()),
            CronTrigger(hour=h, minute=minute, timezone=cfg.timezone),
            id=f"daily_brief_{h:02d}{minute:02d}",
            name=f"每日市场商机日报 {h:02d}:{minute:02d}",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )
    times_str = ", ".join(f"{h:02d}:{minute:02d}" for h in hours)
    print(f"[scheduler] 任务已注册：每天 {times_str} {cfg.timezone} (共 {len(hours)} 次)")
    sched.start()


async def _safe_run() -> None:
    try:
        run_with_retry(max_retries=3)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("briefing.scheduler").exception("守护调度任务异常")
