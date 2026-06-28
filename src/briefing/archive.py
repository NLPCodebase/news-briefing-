"""累积库(append-only archive)。

存储位置:data/archive/items.jsonl

设计目标:
- 每天 collect_all 抓回来的条目去重后 append 进累积库,作为长期"事实库"
- 生成报告时,从累积库按日期范围 load 出 today / recent 两桶
- 单一 jsonl 文件,避免引入 SQLite 等重型依赖
- 进程内 Lock + .tmp + os.replace 保证并发/崩溃下不丢数据

关键约束:
- URL + title(前 100 字)联合去重,防止同源(15 所 + 电科云)URL 相同时进两条
- collected_at 字段在 append 时自动填,用于无 published 的条目按"采集日"归桶
- load_recent(days, exclude_today=True) 默认排除今天,避免 today/recent 双计
"""
from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .models import NewsItem


# 累积库根目录 (项目根 / data / archive)
_ARCHIVE_DIR = Path(__file__).resolve().parents[2] / "data" / "archive"
ARCHIVE_PATH = _ARCHIVE_DIR / "items.jsonl"


class ArchiveStore:
    """append-only 累积库。

    用法:
        store = ArchiveStore()
        n = store.append(items)              # 写入并返回新增条数
        today = store.load_today()            # 今天的
        weekly = store.load_recent(7)         # 过去 7 天(排除今天)
        removed = store.prune(30)             # 删除 30 天前的条目
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or ARCHIVE_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    # =================================================================
    # 写入
    # =================================================================
    def append(self, items: list[NewsItem]) -> int:
        """按 (url, title 前 100 字) 联合键去重, append 新条目。返回实际新增数。"""
        if not items:
            return 0
        now = datetime.now(timezone.utc)
        existing = self._load_key_set()
        new_lines: list[str] = []
        for it in items:
            key = self._key_of(it)
            if key in existing:
                continue
            existing.add(key)
            d = it.model_dump(mode="json")
            # 强制覆盖 collected_at, 以"写入时刻"为准
            d["collected_at"] = now.isoformat()
            # 防 NaN / 非法日期
            if d.get("published") in ("NaT", "nat", ""):
                d["published"] = None
            new_lines.append(json.dumps(d, ensure_ascii=False))
        if new_lines:
            with self._lock:
                with self.path.open("a", encoding="utf-8") as f:
                    f.write("\n".join(new_lines) + "\n")
        return len(new_lines)

    # =================================================================
    # 查询
    # =================================================================
    def load_window(self, start: date, end: date) -> list[NewsItem]:
        """返回 (published 与 collected_at 取较新) 在 [start 00:00 UTC, end+1 00:00 UTC) 内的条目。

        取 max 而非短路:plap 等源返回的条目 published 是发布日(可能很旧),
        但 collected_at 是我们今天采集的时间——只要采集发生在窗口内,就归入窗口。
        例:published=2025-11-01, collected_at=2026-06-28 → 归入 2026-06-28 桶。
        """
        start_dt = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc)
        end_dt = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
        out: list[NewsItem] = []
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        for it in self._iter_items():
            ts_p = it.published if (it.published and it.published.tzinfo) else (
                it.published.replace(tzinfo=timezone.utc) if it.published else epoch
            )
            ts_c = it.collected_at if (it.collected_at and it.collected_at.tzinfo) else (
                it.collected_at.replace(tzinfo=timezone.utc) if it.collected_at else epoch
            )
            ts = max(ts_p, ts_c)
            if start_dt <= ts < end_dt:
                out.append(it)
        return out

    def load_today(self) -> list[NewsItem]:
        return self.load_window(date.today(), date.today())

    def load_recent(self, days: int = 7, exclude_today: bool = True) -> list[NewsItem]:
        """load_recent(7, exclude_today=True): 过去 7 天但**不是今天**(避免与 today_bucket 双计)。

        exclude_today=False: 包含今天 (用于调试/全量 dump)
        """
        today = date.today()
        if days <= 1:
            return self.load_window(today, today)
        start = today - timedelta(days=days - 1)
        if exclude_today:
            return self.load_window(start, today - timedelta(days=1))
        return self.load_window(start, today)

    # =================================================================
    # 维护
    # =================================================================
    def prune(self, retention_days: int) -> int:
        """原子重写文件,只保留 published/collected_at 在 retention_days 内的条目。

        返回删除条数。在 pipeline 视角之外手动调用 (如 `python -m briefing prune-archive`).
        """
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        kept: list[str] = []
        removed = 0
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = _parse_iso(d.get("published")) or _parse_iso(d.get("collected_at"))
                if ts is None:
                    # 没有时间戳, 默认保留 (竞品 HTML 列表常见)
                    kept.append(line)
                    continue
                if ts >= cutoff:
                    kept.append(line)
                else:
                    removed += 1
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
            tmp.replace(self.path)  # 原子
        return removed

    def stats(self) -> dict:
        """诊断用:总条数、按 source 分布、最早/最新 published。"""
        items = list(self._iter_items())
        by_source: dict[str, int] = {}
        for it in items:
            by_source[it.source] = by_source.get(it.source, 0) + 1
        pubs = [it.published for it in items if it.published]
        return {
            "total": len(items),
            "by_source": by_source,
            "earliest_published": min(pubs).isoformat() if pubs else None,
            "latest_published": max(pubs).isoformat() if pubs else None,
            "file": str(self.path),
            "size_kb": round(self.path.stat().st_size / 1024, 1) if self.path.exists() else 0,
        }

    # =================================================================
    # 内部
    # =================================================================
    @staticmethod
    def _key_of(it: NewsItem) -> tuple[str, str]:
        return (it.url.strip(), it.title.strip()[:100])

    def _load_key_set(self) -> set[tuple[str, str]]:
        s: set[tuple[str, str]] = set()
        if not self.path.exists():
            return s
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            s.add((d.get("url", "").strip(), d.get("title", "").strip()[:100]))
        return s

    def _iter_items(self):
        if not self.path.exists():
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            try:
                yield NewsItem.model_validate(d)
            except Exception:  # noqa: BLE001
                # 单条损坏不影响整体
                continue


def _parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


__all__ = ["ArchiveStore", "ARCHIVE_PATH"]