"""采集器基类。"""
from __future__ import annotations

import abc
from typing import Any

import httpx

from ..models import NewsItem

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    )
}


class BaseCollector(abc.ABC):
    name: str
    url: str
    category: str

    def __init__(self, name: str, url: str, category: str = "other") -> None:
        self.name = name
        self.url = url
        self.category = category

    @abc.abstractmethod
    async def collect(self) -> list[NewsItem]: ...

    async def _get(self, url: str, **kwargs: Any) -> str:
        async with httpx.AsyncClient(
            timeout=20,
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
            **kwargs,
        ) as client:
            r = await client.get(url)
            r.raise_for_status()
            return r.text
