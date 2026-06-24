"""GitHub Trending 抓取。"""
from __future__ import annotations

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..models import NewsItem
from .base import BaseCollector


class GitHubTrendingCollector(BaseCollector):
    async def collect(self) -> list[NewsItem]:
        html = await self._get(self.url)
        soup = BeautifulSoup(html, "lxml")
        items: list[NewsItem] = []
        for article in soup.select("article.Box-row")[:15]:
            a = article.select_one("h2 a")
            if not a:
                continue
            href = a.get("href", "").strip()
            if not href:
                continue
            full_name = href.lstrip("/")
            url = urljoin("https://github.com/", href)
            desc_node = article.select_one("p.col-9")
            desc = desc_node.get_text(strip=True) if desc_node else ""
            lang_node = article.select_one("span[itemprop='programmingLanguage']")
            lang = lang_node.get_text(strip=True) if lang_node else ""
            stars_node = article.select_one("a[href$='/stargazers']")
            stars = stars_node.get_text(strip=True) if stars_node else ""
            title = f"⭐ {full_name}" + (f" ({lang})" if lang else "")
            summary = (desc + (f"  ⭐ {stars}" if stars else "")).strip()
            items.append(NewsItem(
                title=title,
                url=url,
                source=self.name,
                category=self.category,
                summary=summary[:300],
            ))
        return items
