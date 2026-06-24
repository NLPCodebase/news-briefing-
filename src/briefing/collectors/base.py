"""采集器基类。"""
from __future__ import annotations

import abc
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from ..audit import AccessAuditRecorder, AccessEvent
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

    async def _get(
        self,
        url: str,
        *,
        recorder: AccessAuditRecorder | None = None,
        **kwargs: Any,
    ) -> str:
        """统一的 HTTP GET,自动接入审计记录。

        recorder 不传则不记录(向后兼容 collect_only 调试)。
        """
        started = time.monotonic()
        ev = AccessEvent(
            timestamp=datetime.now(timezone.utc),
            source=self.name,
            url=url,
            method="GET",
        )
        try:
            async with httpx.AsyncClient(
                timeout=20,
                headers=DEFAULT_HEADERS,
                follow_redirects=True,
                **kwargs,
            ) as client:
                r = await client.get(url)
                ev.status_code = r.status_code
                ev.bytes_received = len(r.content)
                r.raise_for_status()
                return r.text
        except Exception as e:  # noqa: BLE001
            ev.error = f"{type(e).__name__}: {e}"[:200]
            raise
        finally:
            ev.duration_ms = (time.monotonic() - started) * 1000
            if recorder is not None:
                recorder.record(ev)
