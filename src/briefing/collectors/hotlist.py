"""热搜榜单 HTML 抓取。"""
from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..models import NewsItem
from .base import BaseCollector


class HotListCollector(BaseCollector):
    def __init__(self, name: str, url: str, category: str, selector: str, attr: str = "text") -> None:
        super().__init__(name, url, category)
        self.selector = selector
        self.attr = attr

    async def collect(self) -> list[NewsItem]:
        html = await self._get(self.url)
        soup = BeautifulSoup(html, "lxml")
        nodes = soup.select(self.selector)
        items: list[NewsItem] = []
        for i, node in enumerate(nodes[:20], start=1):
            if self.attr == "text":
                title = node.get_text(strip=True)
                href = node.get("href", self.url) if hasattr(node, "get") else self.url
            else:
                title = (node.get(self.attr) or "").strip()
                href = node.get("href", self.url) if hasattr(node, "get") else self.url
            if not title or len(title) < 3 or len(title) > 100:
                continue
            url = urljoin(self.url, href) if href else self.url
            items.append(NewsItem(
                title=f"[{i}] {title}",
                url=url,
                source=self.name,
                category=self.category,
                summary="热搜话题（无摘要）",
            ))
        return items
