"""CLI 入口：python -m briefing ..."""
from __future__ import annotations

import sys
import os

# 让 Windows 控制台（GBK）也能输出中文/emoji
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import click

from .pipeline import run, run_with_retry
from .scheduler import start_daemon


@click.group()
def cli() -> None:
    """新闻简报智能体 CLI"""
    pass


@cli.command()
def run_once() -> None:
    """执行一次完整流水线（采集 + Claude + 发送邮件）"""
    brief = run_with_retry(max_retries=3)
    if brief is None:
        sys.exit(1)
    click.echo(f"[OK] 已发送 {brief.date} 简报")


@cli.command()
def preview() -> None:
    """生成本地预览（不发送邮件）"""
    brief = run(push=False)
    click.echo(f"[OK] 本地简报已生成: data/briefs/brief_{brief.date}.md")
    click.echo(f"     分桶: {[s.name for s in brief.sections]}")


@cli.command()
def daemon() -> None:
    """以守护模式运行（按 .env 配置的 DAILY_RUN_HOUR:MINUTE 触发）"""
    click.echo("启动守护调度（Ctrl+C 退出）...")
    start_daemon()


@cli.command()
def collect_only() -> None:
    """只跑采集并打印摘要（调试用）"""
    import asyncio
    from .collectors import collect_all
    items = asyncio.run(collect_all())
    click.echo(f"采集到 {len(items)} 条")
    by_src: dict[str, int] = {}
    for it in items:
        by_src[it.source] = by_src.get(it.source, 0) + 1
    for s, n in sorted(by_src.items(), key=lambda x: -x[1]):
        click.echo(f"  {s:20s}  {n}")


if __name__ == "__main__":
    cli()
