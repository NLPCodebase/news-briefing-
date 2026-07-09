"""采集器集合。

支持 5 种 source.type:
  - hotlist:       CSS selector 抓热搜(预留)
  - github_trending: GitHub Trending(预留)
  - website:       HTML + CSS selector 抓任意官网(本期竞品采集)
  - plap:          军队采购网 freecms 分页爬虫(本期招标采集)
  - wechat_rss:    微信公众号 RSS 订阅 (0.7.x 新增: 全军武器装备采购信息网-公众号)
"""
from __future__ import annotations

import asyncio
import logging
from typing import Iterable

from ..audit import AccessAuditRecorder
from ..config import load_sources
from ..models import NewsItem
from .base import BaseCollector
from .github import GitHubTrendingCollector
from .hotlist import HotListCollector
from .plap import PlapCollector
from .website import WebsiteCollector
from .wechat_rss import WechatRssCollector

log = logging.getLogger("briefing.collectors")


def _build_collector(src: dict) -> BaseCollector | None:
    t = src.get("type")
    if t == "hotlist":
        return HotListCollector(
            name=src["name"],
            url=src["url"],
            category=src.get("category", "hotlist"),
            selector=src["selector"],
            attr=src.get("attr", "text"),
        )
    if t == "github_trending":
        return GitHubTrendingCollector(name=src["name"], url=src["url"], category=src.get("category", "ai"))
    if t == "website":
        return WebsiteCollector(
            name=src["name"],
            url=src["url"],
            category=src.get("category", "competitor"),
            list_selector=src.get("list_selector", ""),
            title_selector=src.get("title_selector", ""),
            link_selector=src.get("link_selector", "a"),
            date_selector=src.get("date_selector", ""),
            base_url=src.get("base_url", ""),
            max_pages=int(src.get("max_pages", 1)),
            sleep=float(src.get("sleep", 0.0)),
            detail_summary=bool(src.get("detail_summary", False)),
        )
    if t == "plap":
        return PlapCollector(
            name=src["name"],
            url=src.get("url", PlapCollector.DEFAULT_LIST_URL),
            category=src.get("category", "tender"),
            site_id=src.get("site_id", ""),
            channel=src.get("channel", "c5bff13f-21ca-4dac-b158-cb40accd3035"),
            max_pages=int(src.get("max_pages", 3)),
            page_size=int(src.get("page_size", 20)),
            sleep=float(src.get("sleep", 2.0)),
        )
    if t == "wechat_rss":
        # 0.7.x: 微信公众号 RSS 中转 (sources.yaml 里 url 字段就是 rss_url)
        rss_url = src.get("url", "")
        return WechatRssCollector(
            name=src["name"],
            url=rss_url,
            category=src.get("category", "wechat"),
            rss_url=rss_url,
            date_from=src.get("date_from") or None,
            date_to=src.get("date_to") or None,
            max_articles=int(src.get("max_articles", 50)),
            sleep=float(src.get("sleep", 1.5)),
        )
    log.warning("未知采集类型: %s (source=%s)", t, src.get("name"))
    return None


async def collect_all(
    per_source_concurrency: int = 4,
    *,
    recorder: AccessAuditRecorder | None = None,
) -> list[NewsItem]:
    """并发抓取所有 enabled 源;失败源不影响整体。

    recorder 透传给各 collector (WebsiteCollector / PlapCollector),
    内部每次 HTTP 请求会 record 一条 AccessEvent。
    """
    sources = [s for s in load_sources() if s.get("enabled", True)]
    log.info("待采集源数: %d", len(sources))
    log.info("源清单: %s", ", ".join(s.get("name", "?") for s in sources))

    sem = asyncio.Semaphore(per_source_concurrency)

    async def run_one(src: dict) -> list[NewsItem]:
        c = _build_collector(src)
        if c is None:
            return []
        async with sem:
            try:
                return await c.collect(recorder=recorder)
            except Exception as e:  # noqa: BLE001
                log.exception("采集源 %s 失败: %s", src.get("name"), e)
                return []

    results = await asyncio.gather(*(run_one(s) for s in sources))
    items: list[NewsItem] = []
    for batch in results:
        items.extend(batch)
    log.info("采集完成,总条目: %d", len(items))
    return items


def collect_all_sync(
    *,
    recorder: AccessAuditRecorder | None = None,
) -> list[NewsItem]:
    return asyncio.run(collect_all(recorder=recorder))


__all__ = ["collect_all", "collect_all_sync", "NewsItem", "BaseCollector"]