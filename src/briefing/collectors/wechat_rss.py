"""微信公众号「全军武器装备采购信息网」RSS 采集器 (0.7.x 新增)。

数据流:
    1. 拉 RSS (waytomaster 提供的 RSS 中转服务, 一次 GET 拿全量)
    2. feedparser 解析 entry, 提取 title / link / pubDate / summary (HTML)
    3. 按标题正则 `YYYY年MM月DD日` 提取日期 (Q5: 时间过滤按标题里的日期, 不是 RSS pubDate)
    4. 按 [date_from, date_to] 过滤 (默认今日)
    5. 对每篇 entry 的 summary HTML → bs4 找唯一的 <table> → 转 rows (Q1: 1:1 还原 RSS 原表)
    6. 返回 NewsItem 列表 (category="wechat-..."), table_rows 塞 extra 字段

★ 0.7.x 关键设计 (照搬 student-v2 v0.7.2):
    - 不抓公众号文章正文: RSS summary 字段已是完整 HTML, 直接解析即可
    - 表格列数/行数完全动态: 按 RSS HTML 实际结构 1:1 还原
    - 时间过滤按"标题里的日期" (Q5): 不是 RSS pubDate
    - 增量去重 key: 文章 URL (RSS guid)
    - 跳过图片 (Q4): 只搬 <td> 文本, 不下载图片
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Optional

import feedparser
from bs4 import BeautifulSoup

from ..audit import AccessEvent
from ..models import NewsItem
from .base import BaseCollector

log = logging.getLogger("briefing.collectors.wechat")


# 标题前缀 (公众号文章标准格式): "[全军武器装备采购信息网] YYYY年MM月DD日 ..."
_PREFIX_RE = re.compile(r"^\s*\[(.+?)\]\s*(.+)$")
# 日期提取: 2026年07月03日 (也兼容 2026年7月3日)
_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")


def _parse_title(raw_title: str) -> tuple[str, Optional[str]]:
    """解析公众号文章标题.

    Returns:
        (clean_title, title_date_str or None)
        - clean_title: 去掉 `[公众号名]` 前缀的标题
        - title_date_str: 'YYYY-MM-DD' 或 None (标题里没日期, 如公告类)
    """
    m = _PREFIX_RE.match(raw_title)
    body = m.group(2) if m else raw_title
    body = body.strip()

    dm = _DATE_RE.search(body)
    if not dm:
        return body, None
    y, mo, d = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
    try:
        dt = datetime(y, mo, d)
        return body, dt.strftime("%Y-%m-%d")
    except ValueError:
        return body, None


def _parse_time(s: str) -> datetime:
    """'YYYY-MM-DD HH:MM:SS' → datetime. 解析失败抛 ValueError."""
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def _date_in_range(date_str: Optional[str], date_from: str, date_to: str) -> bool:
    """判断 date_str (YYYY-MM-DD) 是否在 [date_from 00:00:00, date_to 23:59:59] 范围内.

    date_str 为 None (无日期标题) → 返回 False, 让上层 caller 决定怎么处理.
    """
    if not date_str:
        return False
    df = _parse_time(date_from).date()
    dt_to = _parse_time(date_to).date()
    target = datetime.strptime(date_str, "%Y-%m-%d").date()
    return df <= target <= dt_to


def _extract_table_rows(html: str) -> list[list[str]]:
    """从 RSS summary HTML 里提取第一个 <table> 的所有行.

    Returns:
        rows: 二维列表, 每行是该行所有单元格的纯文本 (跳过图片, 保留文本)
              例如: [["序号", "项目名称", ...], ["1", "...", ...], ...]

    行为:
      - 取第一个 <table>
      - 跳过 <thead>/<tbody> 等结构标签, 按 <tr> 顺序拿行
      - 每个 <td>/<th>: 用 get_text(strip=True), 跳过 <img>
      - 遇到 rowspan/colspan: 简化处理 (本公众号表格基本无合并单元格, 极少见到)
    """
    soup = BeautifulSoup(html, "html.parser")
    tables = soup.find_all("table")
    if not tables:
        return []
    table = tables[0]

    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells: list[str] = []
        for td in tr.find_all(["td", "th"]):
            # 跳过图片标签 (按 Q4 决定: 表格里二维码/截图等图片只搬文字)
            for img in td.find_all("img"):
                img.decompose()
            text = td.get_text(separator="", strip=True)
            # 折叠连续空白 (公众号表格常有 <span><font> 嵌套, get_text 已合并大部分)
            text = re.sub(r"\s+", " ", text)
            cells.append(text)
        if any(c for c in cells):  # 跳过空行
            rows.append(cells)
    return rows


class WechatRssCollector(BaseCollector):
    """微信公众号「全军武器装备采购信息网」RSS 采集器.

    sources.yaml 字段:
        url (rss_url): RSS feed URL (必填)
        category:         wechat-* (默认 "wechat")
        max_articles:     最多取多少篇 entry (默认 50)
        date_from / date_to: 时间过滤范围, 留空则默认今日 00:00:00 ~ 23:59:59
        sleep:            (预留, 当前 1 次请求用不上)

    ★ 与 BaseCollector 差异: 0.7.x RSS 是 1 次同步 GET, 不用 async 也不用 _get 走 audit。
      这里直接用 httpx.Client 同步抓, 简化代码。如果未来要审计, 可改回 self._get()。
    """

    def __init__(
        self,
        name: str,
        url: str = "",
        category: str = "wechat",
        rss_url: str = "",
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        max_articles: int = 50,
        sleep: float = 1.5,
        **kwargs,
    ) -> None:
        # ★ rss_url 兼容: 传 url 或 rss_url 任一都行 (yaml 里就是 url 字段)
        effective_rss = rss_url or url
        super().__init__(name=name, url=effective_rss, category=category)
        if not effective_rss:
            raise ValueError(f"[{name}] WechatRssCollector 缺少 rss_url (yaml url 字段)")
        self.rss_url = effective_rss
        # 默认今日 00:00:00 ~ 23:59:59
        if not date_from and not date_to:
            from datetime import date as _date
            today = _date.today()
            self.date_from = today.strftime("%Y-%m-%d 00:00:00")
            self.date_to = today.strftime("%Y-%m-%d 23:59:59")
        else:
            self.date_from = date_from or ""
            self.date_to = date_to or ""
            # 校验格式
            if self.date_from:
                _parse_time(self.date_from)
            if self.date_to:
                _parse_time(self.date_to)
        self.max_articles = max_articles
        self.sleep = sleep

    async def collect(self, *, recorder=None, **kwargs) -> list[NewsItem]:
        """主入口: 拉 RSS → 解析 → 时间过滤 → 提取表格 → 返回 NewsItem 列表.

        注意: RSS 拉取本身是同步 IO (1 次 GET), 这里用 run_in_executor 异步化以适配
        collect_all() 的 asyncio.gather 并发调度。

        recorder 接入审计: 与其它 collector 保持一致, 把 RSS 1 次 HTTP 请求
        记录成 1 个 AccessEvent (成功/失败 + 时延 + bytes)。
        """
        import asyncio
        return await asyncio.get_event_loop().run_in_executor(
            None, self._collect_sync, recorder,
        )

    def _collect_sync(self, recorder=None) -> list[NewsItem]:
        """同步实现: 拉 RSS → 解析 → 时间过滤 → 表格提取 → 返回 NewsItem 列表."""
        import time
        import httpx
        log.info(
            "[%s] ★ 拉取 RSS: %s, 时间窗口 %s ~ %s, 最多 %d 篇",
            self.name, self.rss_url, self.date_from, self.date_to, self.max_articles,
        )

        # 1. 拉 RSS (一次性, RSS 通常 5MB 以内) + 接入审计
        ev = AccessEvent(
            timestamp=datetime.now(timezone.utc),
            source=self.name,
            url=self.rss_url,
            method="GET",
        ) if recorder is not None else None
        started = time.monotonic()
        raw_bytes: bytes = b""
        try:
            with httpx.Client(
                timeout=30.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"},
            ) as client:
                resp = client.get(self.rss_url)
                if ev is not None:
                    ev.status_code = resp.status_code
                    ev.bytes_received = len(resp.content)
                if resp.status_code != 200:
                    log.warning("[%s] RSS HTTP %d", self.name, resp.status_code)
                    return []
                raw_bytes = resp.content
        except Exception as e:  # noqa: BLE001
            log.warning("[%s] RSS 请求失败: %s", self.name, e)
            if ev is not None:
                ev.error = f"{type(e).__name__}: {e}"[:200]
            return []
        finally:
            if ev is not None:
                ev.duration_ms = (time.monotonic() - started) * 1000
                recorder.record(ev)

        # 2. 解析 RSS
        feed = feedparser.parse(raw_bytes)
        if not feed.entries:
            log.warning("[%s] RSS 无 entry 或解析失败", self.name)
            return []
        log.info(
            "[%s] RSS 共 %d 条 entry, 取最近 %d 篇",
            self.name, len(feed.entries),
            min(len(feed.entries), self.max_articles),
        )

        # 3. 时间过滤 + 表格提取
        items: list[NewsItem] = []
        for entry in feed.entries[: self.max_articles]:
            raw_title = entry.get("title", "") or ""
            clean_title, title_date = _parse_title(raw_title)

            # 无日期的标题 (公告类) → 跳过 (这类文章不是我们要的日报数据)
            if not title_date:
                log.debug("[%s] 跳过无日期标题: %s", self.name, raw_title[:60])
                continue

            # 时间窗口过滤
            if not _date_in_range(title_date, self.date_from, self.date_to):
                continue

            # 4. 提取表格
            summary_html = entry.get("summary", "") or entry.get("description", "") or ""
            rows = _extract_table_rows(summary_html)
            if not rows:
                log.warning("[%s] 无表格, 跳过: %s", self.name, clean_title[:60])
                continue

            url = entry.get("link", "") or entry.get("id", "") or ""
            guid = entry.get("id", "") or url

            items.append(
                NewsItem(
                    title=clean_title,
                    url=url,
                    source=self.name,
                    category=self.category,
                    published=None,  # 用 title_date 代替, 避免时区混乱
                    summary="",  # 表格里已经有结构化数据, summary 留空
                    extra={
                        # ★ table 数据, 直接搬到 docx
                        "table_rows": rows,
                        "table_row_count": len(rows),
                        "table_col_count": max(len(r) for r in rows) if rows else 0,
                        "title_date": title_date,
                        "guid": guid,
                        "html_len": len(summary_html),  # 用于审计
                    },
                )
            )

        log.info(
            "[%s] 时间窗口 %s ~ %s 内命中 %d 篇",
            self.name, self.date_from, self.date_to, len(items),
        )
        return items


__all__ = [
    "WechatRssCollector",
    "_parse_title",
    "_extract_table_rows",
    "_date_in_range",
]