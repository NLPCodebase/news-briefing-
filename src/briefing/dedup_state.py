"""跨次简报的去重状态：跟踪最近 24 小时内已发送过的条目 URL,避免一天三次的简报之间重复。

- 存储路径:data/state/sent_history.json
- 数据格式:{"runs": [{"at": ISO8601, "urls": [...], "titles": [...]}, ...]}
- 加载时自动剔除 > 24 小时的旧 run
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

from .config import STATE_DIR

HISTORY_PATH = STATE_DIR / "sent_history.json"
WINDOW_HOURS = int(os.environ.get("DEDUP_WINDOW_HOURS", "24"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load() -> dict:
    if not HISTORY_PATH.exists():
        return {"runs": []}
    try:
        return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"runs": []}


def _save(data: dict) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _prune(data: dict) -> dict:
    """剔除超过 WINDOW_HOURS 的 run 记录。"""
    cutoff = _now() - timedelta(hours=WINDOW_HOURS)
    kept = []
    for run in data.get("runs", []):
        try:
            ts = datetime.fromisoformat(run["at"])
        except (KeyError, ValueError):
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts >= cutoff:
            kept.append(run)
    data["runs"] = kept
    return data


def get_recent_urls() -> set[str]:
    """返回最近 WINDOW_HOURS 小时内所有已发送过的 URL 集合(去重后)。"""
    data = _prune(_load())
    _save(data)  # 写回,顺便把过期数据从文件里清掉
    urls: set[str] = set()
    for run in data.get("runs", []):
        for u in run.get("urls", []):
            urls.add(u)
    return urls


def get_recent_titles() -> set[str]:
    """返回最近 WINDOW_HOURS 小时内已发送过的标题规范化集合(用于 URL 缺失场景的兜底去重)。"""
    data = _prune(_load())
    urls: set[str] = set()
    for run in data.get("runs", []):
        for t in run.get("titles", []):
            urls.add(t.strip().lower())
    return urls


def record_run(urls: list[str], titles: list[str] | None = None) -> None:
    """在一次简报成功发送后调用,把这一批 URL/标题写入历史。"""
    data = _load()
    data["runs"].append(
        {
            "at": _now().isoformat(),
            "urls": list(dict.fromkeys(urls)),  # 保序去重
            "titles": list(dict.fromkeys(titles or [])),
        }
    )
    _save(_prune(data))


def stats() -> dict:
    """诊断用:当前历史里有多少 run、覆盖多少 URL。"""
    data = _prune(_load())
    return {
        "runs": len(data.get("runs", [])),
        "urls": sum(len(r.get("urls", [])) for r in data.get("runs", [])),
        "window_hours": WINDOW_HOURS,
        "path": str(HISTORY_PATH),
    }
