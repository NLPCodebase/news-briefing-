"""HTML + CSS selector 采集器,用于无公开 API 的官网 / 公众号文章页。

设计要点:
- 列表页 URL 由 sources.yaml 给定
- 通过 lxml + cssselect 解析列表项
- 每条产出 NewsItem(title, url, published, summary)
- 子类(如 PlapCollector)可继承并重写 collect() 实现分页

注意:页面结构千差万别,sources.yaml 里的 selector 是**占位值**,
首次部署需要用浏览器 F12 实配;若返回 0 条,改 selector 直到 >0。
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Iterable, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from bs4.element import Tag

from ..models import NewsItem
from ..audit import AccessAuditRecorder
from .base import BaseCollector

log = logging.getLogger("briefing.collectors.website")


_DATE_PATTERNS = [
    # 2026-06-23  /  2026/06/23  /  2026.06.23
    re.compile(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})"),
    # 2026年06月23日
    re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日"),
]


def _parse_date(text: str) -> Optional[datetime]:
    """从一段文本里抓出第一个像日期的子串并解析。失败返回 None。"""
    if not text:
        return None
    for pat in _DATE_PATTERNS:
        m = pat.search(text)
        if m:
            try:
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                return datetime(y, mo, d, tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def _abs_url(base: str, href: str) -> str:
    """拼接相对 URL;已是 http(s) 直接返回。"""
    if not href:
        return ""
    if href.startswith(("http://", "https://")):
        return href
    return urljoin(base, href)


def _clean(text: str, max_len: int = 200) -> str:
    """去多余空白 + 截断。"""
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[:max_len].rstrip() + "…"
    return text


class WebsiteCollector(BaseCollector):
    """通用 HTML 列表页采集器。

    必传字段:sources.yaml 里
        list_selector:  列表项容器(每条新闻对应一个元素)
        title_selector: 子节点里取标题的 CSS(默认直接 text)
        link_selector:  子节点里取链接的 CSS(默认 a)
        date_selector:  子节点里取日期的 CSS(可选)

    可选字段:
        base_url:   拼接相对 URL 的基址(默认 = self.url)
        max_pages:  子类可覆盖;基类只爬当前页
        sleep:      子类可覆盖;基类不睡
    """

    def __init__(
        self,
        name: str,
        url: str,
        category: str = "other",
        list_selector: str = "",
        title_selector: str = "",
        link_selector: str = "a",
        date_selector: str = "",
        base_url: str = "",
        max_pages: int = 1,
        sleep: float = 0.0,
        detail_summary: bool = False,
    ) -> None:
        super().__init__(name=name, url=url, category=category)
        if not list_selector:
            raise ValueError(f"[{name}] WebsiteCollector 缺少 list_selector")
        self.list_selector = list_selector
        self.title_selector = title_selector
        self.link_selector = link_selector
        self.date_selector = date_selector
        self.base_url = base_url or url
        self.max_pages = max_pages
        self.sleep = sleep
        self.detail_summary = detail_summary

    async def collect(
        self,
        *,
        recorder: AccessAuditRecorder | None = None,
    ) -> list[NewsItem]:
        return await self._scrape(self.url, recorder=recorder)

    async def _scrape(
        self,
        page_url: str,
        *,
        recorder: AccessAuditRecorder | None = None,
    ) -> list[NewsItem]:
        html = await self._get(page_url, recorder=recorder)
        soup = BeautifulSoup(html, "lxml")
        items: list[NewsItem] = []
        nodes = soup.select(self.list_selector)
        log.info("[%s] %s 命中 %d 个列表项", self.name, page_url, len(nodes))
        for node in nodes[:30]:  # 单页最多取 30 条,防爆破
            try:
                it = self._parse_item(node)
                if it is not None:
                    items.append(it)
            except Exception as e:  # noqa: BLE001
                log.warning("[%s] 解析单条失败: %s", self.name, e)
        if self.detail_summary:
            # 可选:二次抓详情页拿摘要(默认不开启,慢)
            for it in items[:5]:
                try:
                    detail = await self._fetch_summary(it.url, recorder=recorder)
                    if detail:
                        it.summary = detail
                except Exception:  # noqa: BLE001
                    pass
        return items

    def _parse_item(self, node: Tag) -> NewsItem | None:
        # 标题
        title = ""
        if self.title_selector:
            tnode = node.select_one(self.title_selector)
            title = _clean(tnode.get_text(" ", strip=True) if tnode else "")
        else:
            title = _clean(node.get_text(" ", strip=True).split("\n")[0])

        # 链接
        href = ""
        if self.link_selector:
            anode = node.select_one(self.link_selector)
            if anode and anode.has_attr("href"):
                href = anode["href"]
        url = _abs_url(self.base_url, href)

        if not title or not url:
            return None

        # 日期
        published = None
        if self.date_selector:
            dnode = node.select_one(self.date_selector)
            if dnode:
                published = _parse_date(dnode.get_text(" ", strip=True))
        if published is None:
            published = _parse_date(title)  # 兜底:从标题里抓

        # 摘要(可选,本采集器暂取节点全文本)
        summary = ""
        if node.find(["p", "div"]):
            txts = [
                p.get_text(" ", strip=True)
                for p in node.find_all(["p", "div"])
                if p.get_text(" ", strip=True) and p.get_text(" ", strip=True) != title
            ]
            summary = _clean(txts[0]) if txts else ""

        return NewsItem(
            title=title,
            url=url,
            source=self.name,
            category=self.category,
            published=published,
            summary=summary,
        )

    async def _fetch_summary(
        self,
        url: str,
        *,
        recorder: AccessAuditRecorder | None = None,
    ) -> str:
        """子类可重写;基类暂不实现 detail_summary。"""
        return ""


__all__ = ["WebsiteCollector", "_parse_date", "_abs_url", "_clean"]