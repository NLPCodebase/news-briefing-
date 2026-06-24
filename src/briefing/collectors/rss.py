"""RSS 采集器。"""
from __future__ import annotations

from datetime import datetime, timezone

import feedparser

from ..models import NewsItem
from .base import BaseCollector


class RSSCollector(BaseCollector):
    async def collect(self) -> list[NewsItem]:
        # feedparser 是同步的；为不阻塞事件循环，丢到默认 executor
        import asyncio

        loop = asyncio.get_event_loop()
        feed = await loop.run_in_executor(None, feedparser.parse, self.url)

        items: list[NewsItem] = []
        for e in feed.entries[:30]:
            url = e.get("link", "").strip()
            title = (e.get("title") or "").strip()
            if not url or not title:
                continue
            published = None
            if hasattr(e, "published_parsed") and e.published_parsed:
                published = datetime(*e.published_parsed[:6], tzinfo=timezone.utc)
            summary = (e.get("summary") or e.get("description") or "").strip()
            # 去掉 HTML 标签
            if summary and "<" in summary:
                import re
                summary = re.sub(r"<[^>]+>", "", summary)[:300]
            items.append(NewsItem(
                title=title,
                url=url,
                source=self.name,
                category=self.category,
                published=published,
                summary=summary,
            ))
        return items
