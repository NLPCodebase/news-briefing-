"""公共工具：去重、SimHash、文件 IO。"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .models import NewsItem


_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_WS_RE = re.compile(r"\s+")


def _norm(s: str) -> str:
    s = s.lower()
    s = _URL_RE.sub("", s)
    s = _WS_RE.sub("", s)
    return s


def _shingles(s: str, k: int = 5) -> set[str]:
    s = _norm(s)
    return {s[i : i + k] for i in range(max(0, len(s) - k + 1))}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def dedupe(items: Iterable[NewsItem], threshold: float = 0.7) -> list[NewsItem]:
    """按 URL 精确去重 + 标题 Jaccard 相似度聚类。"""
    seen_url: set[str] = set()
    buckets: list[list[NewsItem]] = []
    for it in items:
        if it.url in seen_url:
            continue
        seen_url.add(it.url)
        sig = _shingles(it.title)
        merged = False
        for bucket in buckets:
            rep = bucket[0]
            rep_sig = _shingles(rep.title)
            if jaccard(sig, rep_sig) >= threshold:
                bucket.append(it)
                merged = True
                break
        if not merged:
            buckets.append([it])
    return [b[0] for b in buckets]


def filter_blocklist(items: Iterable[NewsItem], keywords: list[str]) -> list[NewsItem]:
    if not keywords:
        return list(items)
    out = []
    for it in items:
        text = (it.title + " " + it.summary).lower()
        if any(kw.lower() in text for kw in keywords):
            continue
        out.append(it)
    return out


def dump_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")
