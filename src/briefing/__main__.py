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
    """七〇六所市场商机日报 CLI"""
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
    parts = []
    if brief.today_headline:
        parts.append(f"今日 {len(brief.today_headline)} 句")
    if brief.today_competitors:
        parts.append(f"{len(brief.today_competitors)} 家竞品")
    n_tenders = sum(len(v) for v in brief.today_tenders_by_domain.values())
    if n_tenders:
        parts.append(f"{n_tenders} 条今日招标")
    if brief.today_actions:
        parts.append(f"{len(brief.today_actions)} 条行动")
    if brief.weekly_summary:
        parts.append("📊 含近一周重要段")
    click.echo(f"[OK] 本地简报已生成: data/briefs/brief_{brief.date}.md")
    click.echo(f"     内容: {', '.join(parts) or '空'}")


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


@cli.command()
@click.option("--days", default=None, type=int,
              help="保留天数（默认读 .env 的 ARCHIVE_RETENTION_DAYS=30）")
def prune_archive(days: int | None) -> None:
    """清理累积库 data/archive/items.jsonl, 删除指定天数前的条目。"""
    from .archive import ArchiveStore
    if days is None:
        days = int(os.environ.get("ARCHIVE_RETENTION_DAYS", "30"))
    removed = ArchiveStore().prune(days)
    click.echo(f"[OK] prune-archive: 删除 {removed} 条, 保留近 {days} 天")
    # 同时打印当前累积库统计
    st = ArchiveStore().stats()
    click.echo(f"     当前累积库: {st['total']} 条 · {st['size_kb']} KB")
    if st.get("earliest_published"):
        click.echo(f"     时间范围: {st['earliest_published']} ~ {st['latest_published']}")


@cli.command()
def archive_stats() -> None:
    """查看累积库统计信息。"""
    from .archive import ArchiveStore
    st = ArchiveStore().stats()
    click.echo(f"累积库路径: {st['file']}")
    click.echo(f"总条数: {st['total']}")
    click.echo(f"文件大小: {st['size_kb']} KB")
    if st.get("earliest_published"):
        click.echo(f"时间范围: {st['earliest_published']} ~ {st['latest_published']}")
    click.echo("按源分布:")
    for src, n in sorted(st.get("by_source", {}).items(), key=lambda x: -x[1]):
        click.echo(f"  {src:20s}  {n}")


@cli.command()
@click.option("--days", default=None, type=int,
              help="保留天数 (默认读 .env 的 AUDIT_RETENTION_DAYS=30)")
def prune_audit(days: int | None) -> None:
    """清理接入审计 jsonl, 删除 N 天前的事件。"""
    from .audit import AccessAuditRecorder
    if days is None:
        days = int(os.environ.get("AUDIT_RETENTION_DAYS", "30"))
    path = AccessAuditRecorder.EVENTS_PATH
    if not path.exists():
        click.echo(f"[OK] 审计文件不存在, 无需清理: {path}")
        return
    cutoff = datetime.now() - timedelta(days=days)
    kept: list[str] = []
    removed = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            ts = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00"))
            if ts >= cutoff:
                kept.append(line)
            else:
                removed += 1
        except Exception:
            kept.append(line)   # 坏行保留
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    tmp.replace(path)
    click.echo(f"[OK] prune-audit: 删除 {removed} 条事件, 保留近 {days} 天")


@cli.command()
def audit_stats() -> None:
    """查看接入审计 jsonl 统计 (按源 / 时间范围 / 风险)。"""
    from .audit import AccessAuditRecorder
    path = AccessAuditRecorder.EVENTS_PATH
    click.echo(f"审计 jsonl: {path}")
    if not path.exists():
        click.echo("  (暂无数据, 先跑一次 preview 或 run_once)")
        return
    click.echo(f"文件大小: {path.stat().st_size / 1024:.1f} KB")
    total = 0
    by_source: dict[str, int] = {}
    earliest = None
    latest = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        total += 1
        src = d.get("source", "?")
        by_source[src] = by_source.get(src, 0) + 1
        ts = d.get("timestamp")
        if ts:
            if earliest is None or ts < earliest:
                earliest = ts
            if latest is None or ts > latest:
                latest = ts
    click.echo(f"事件总数: {total}")
    if earliest:
        click.echo(f"时间范围: {earliest} ~ {latest}")
    click.echo("按源分布:")
    for src, n in sorted(by_source.items(), key=lambda x: -x[1]):
        click.echo(f"  {src:30s}  {n}")


# imports for audit-stats / prune-audit 顶部补丁
from datetime import datetime, timedelta  # noqa: E402
import json  # noqa: E402


if __name__ == "__main__":
    cli()
