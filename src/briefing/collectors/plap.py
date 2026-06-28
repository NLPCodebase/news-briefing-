"""军队采购网 (plap.mil.cn) API 采集器。

站点结构:
- 首页公告是 JS 动态加载,直接 GET HTML 拿不到列表
- 数据来自 `/freecms-glht/rest/v1/notice/selectInfoMoreChannel.do`
- 调用前需用 RSA 公钥加密 `getFreecms() + '/rest/v1/notice/statistics.do$$' + Date.now()`,
  结果作为 `nsssjss` 请求头 (freecms 模板的反爬机制)
- 参数 siteId 是每个子站点的 UUID,嵌入在列表页的 inline script 中
- 响应是 JSON 数组,每条含 title / noticeTime / pageurl / openTenderCode /
  regionName / purchaseNature / purchaseManner / channelPagemark / description 等字段

实现要点:
- 不再继承 WebsiteCollector (HTML selector 路线走不通)
- 公钥硬编码 (从公网 JS 文件提取,1024-bit RSA / PKCS#1 v1.5)
- 翻页靠 pageNo + pageSize,默认 3 页 × 20 条 = 60 条/天
- 详情页摘要:description 字段已经是 HTML,可直接取纯文本
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from datetime import datetime, timezone
from typing import Optional

import httpx
from Crypto.Cipher import PKCS1_v1_5
from Crypto.PublicKey import RSA

from ..models import NewsItem
from ..audit import AccessAuditRecorder, AccessEvent
from .base import BaseCollector

log = logging.getLogger("briefing.collectors.plap")

# ===== RSA 公钥(从公网 JS 提取,1024-bit,PKCS#1 v1.5)=====
_RSA_PEM = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCS2TZDs5+orLYCL5SsJ54+bPCV\n"
    "s1ZQQwP2RoPkFQF2jcT0HnNNT8ZoQgJTrGwNi5QNTBDoHC4oJesAVYe6DoxXS9Nl\n"
    "s8WbGE8ZNgOC5tVv1WVjyBw7k2x72C/qjPoyo/kO7TYl6Qnu4jqW/ImLoup/nsJp\n"
    "pUznF0YgbyU/dFFNBQIDAQAB\n"
    "-----END PUBLIC KEY-----"
)
_RSA_KEY = RSA.import_key(_RSA_PEM)


def _make_nsssjss(statistics_path: str = "/rest/v1/notice/statistics.do") -> str:
    """按 freecms 规则生成 `nsssjss` 请求头值。"""
    ts = int(time.time() * 1000)
    target = f"https://www.plap.mil.cn/freecms-glht{statistics_path}$${ts}"
    cipher = PKCS1_v1_5.new(_RSA_KEY)
    ct = cipher.encrypt(target.encode("utf-8"))
    return base64.b64encode(ct).decode("ascii")


# 频道代码 → 中文名(用于补充展示)
_CHANNEL_NAMES = {
    "XXCG": "信息公告",
    "JDJCJGCG": "监督处罚结果",
    "JDJCWSSJ": "监督处理结果",
    "cggg": "采购公告",
}

# 采购性质
_PURCHASE_NATURE = {"1": "公开招标", "2": "邀请招标", "3": "竞争性谈判", "4": "单一来源", "5": "询价"}

# 采购方式
_PURCHASE_MANNER = {
    "1": "公开招标",
    "2": "邀请招标",
    "3": "竞争性谈判",
    "4": "单一来源采购",
    "5": "询价采购",
    "6": "竞争性磋商",
}


class PlapCollector(BaseCollector):
    """军队采购网 API 采集器。

    sources.yaml 必传字段:
        site_id: 该子站点的 UUID(在列表页内嵌 JS 中可查到)
        max_pages: 翻多少页(默认 3)
        page_size: 每页条数(默认 20,服务端允许最大 50)
        sleep:     两次请求间隔秒(默认 2.0)

    可选:
        url:  列表页(仅用于生成 source 标签 / 调试;API 端点是固定的)
    """

    API_BASE = "https://www.plap.mil.cn/freecms-glht/rest/v1/notice/selectInfoMoreChannel.do"
    DEFAULT_LIST_URL = "https://www.plap.mil.cn/freecms-glht/site/juncai/cggg/index.html"

    def __init__(
        self,
        name: str,
        url: str = DEFAULT_LIST_URL,
        category: str = "tender",
        site_id: str = "",
        channel: str = "c5bff13f-21ca-4dac-b158-cb40accd3035",
        max_pages: int = 3,
        page_size: int = 20,
        sleep: float = 2.0,
        # 以下保留以兼容老 sources.yaml 占位字段
        list_selector: str = "",
        title_selector: str = "",
        link_selector: str = "",
        date_selector: str = "",
        base_url: str = "https://www.plap.mil.cn",
        page_param: str = "currPage",
    ) -> None:
        super().__init__(name=name, url=url, category=category)
        if not site_id:
            raise ValueError(
                f"[{name}] PlapCollector 缺少 site_id (UUID, 在列表页内嵌 JS 中可查到)"
            )
        self.site_id = site_id
        self.channel = channel
        self.max_pages = max_pages
        self.page_size = page_size
        self.sleep = sleep

    async def collect(
        self,
        *,
        recorder: AccessAuditRecorder | None = None,
    ) -> list[NewsItem]:
        """采集全量 plap 数据。

        0.5.x 起改为 while + total 驱动:
          - 优先用服务端返回的 total 字段判断是否到底
          - 空页立即停 (兜底)
          - max_pages 作为硬上限 (防死循环, 当前默认 200)
        """
        items: list[NewsItem] = []
        expected_total: int | None = None
        page_no = 1
        async with httpx.AsyncClient(timeout=20.0) as client:
            while page_no <= self.max_pages:
                page_items, total = await self._fetch_page(
                    client, page_no, recorder=recorder
                )
                # 第一次见到 total 时记录下来 (作为终止依据)
                if expected_total is None and total is not None:
                    expected_total = total
                log.info(
                    "[%s] 第 %d 页命中 %d 条, 累计 %d / total=%s",
                    self.name, page_no, len(page_items), len(items), total,
                )
                items.extend(page_items)
                # 终止条件: 空页 或 已覆盖 total
                if not page_items:
                    break
                if expected_total is not None and len(items) >= expected_total:
                    break
                page_no += 1
                if page_no <= self.max_pages and self.sleep > 0:
                    await asyncio.sleep(self.sleep)
        # 按 URL 去重
        seen: set[str] = set()
        unique: list[NewsItem] = []
        for it in items:
            if it.url in seen:
                continue
            seen.add(it.url)
            unique.append(it)
        log.info(
            "[%s] 全量命中 %d 条,去重后 %d 条 (expected_total=%s, max_pages=%d)",
            self.name, len(items), len(unique), expected_total, self.max_pages,
        )
        return unique

    async def _fetch_page(
        self,
        client: httpx.AsyncClient,
        page_no: int,
        *,
        recorder: AccessAuditRecorder | None = None,
    ) -> tuple[list[NewsItem], int | None]:
        """单页采集, 返回 (items, total)。

        total 来自 payload.get("total"), 用于上层 while 循环判断是否已覆盖全量。
        任何异常/解析失败都返回 ([], None), 由上层 while 用 "空页" 终止。
        """
        nsssjss = _make_nsssjss()
        params = {
            "siteId": self.site_id,
            "channel": self.channel,
            "currPage": page_no,           # 注意:接口用 currPage 不是 pageNo
            "pageSize": self.page_size,
            "noticeType": "",
            "regionCode": "",
            "purchaseManner": "",
            "title": "",
            "openTenderCode": "",
            "operationStartTime": "",
            "operationEndTime": "",
            "selectTimeName": "",
            "cityOrArea": "",
            "productCategoryName": "",
            "purchaseNature": "",
            "punishType": "",
        }
        headers = {
            "nsssjss": nsssjss,
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Referer": self.url,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }
        # ===== 接入审计 hook (与 base._get 风格一致) =====
        started = time.monotonic()
        ev = AccessEvent(
            timestamp=datetime.now(timezone.utc),
            source=self.name,
            url=self.API_BASE,
            method="GET",
            extra={"page": page_no, "page_size": self.page_size},
        )
        try:
            r = await client.get(self.API_BASE, params=params, headers=headers)
        except Exception as e:  # noqa: BLE001
            ev.error = f"{type(e).__name__}: {e}"[:200]
            ev.duration_ms = (time.monotonic() - started) * 1000
            if recorder is not None:
                recorder.record(ev)
            log.warning("[%s] 第 %d 页请求失败: %s", self.name, page_no, e)
            return [], None

        ev.status_code = r.status_code
        ev.bytes_received = len(r.content)
        ev.duration_ms = (time.monotonic() - started) * 1000
        if recorder is not None:
            recorder.record(ev)

        if r.status_code != 200:
            log.warning("[%s] 第 %d 页 HTTP %d", self.name, page_no, r.status_code)
            return [], None
        try:
            payload = r.json()
        except Exception as e:  # noqa: BLE001
            log.warning("[%s] 第 %d 页 JSON 解析失败: %s", self.name, page_no, e)
            return [], None

        data = payload.get("data") or []
        total_raw = payload.get("total")
        try:
            total = int(total_raw) if total_raw is not None else None
        except (TypeError, ValueError):
            total = None
        log.info(
            "[%s] 第 %d 页 total=%s, code=%s",
            self.name,
            page_no,
            total,
            payload.get("code"),
        )
        return [self._parse_item(it) for it in data if it.get("title")], total

    def _parse_item(self, raw: dict) -> NewsItem:
        title = (raw.get("title") or "").strip()
        rel_url = raw.get("pageurl") or raw.get("noticeDetailUrl") or ""
        url = rel_url if rel_url.startswith("http") else f"https://www.plap.mil.cn{rel_url}"

        notice_time = raw.get("noticeTime") or ""
        published = _parse_notice_time(notice_time)

        # 摘要:从 description 提纯文本(很多是 HTML 嵌 CSS)
        summary = _clean_summary(raw.get("description") or "")

        # 元信息拼到 source 字段后的尾标里,Claude 可用
        code = raw.get("openTenderCode") or ""
        region = raw.get("regionName") or ""
        chan = raw.get("channelPagemark") or ""
        chan_name = _CHANNEL_NAMES.get(chan, chan)
        nature = _PURCHASE_NATURE.get(raw.get("purchaseNature") or "", "")
        manner = _PURCHASE_MANNER.get(raw.get("purchaseManner") or "", "")
        meta_parts = []
        if chan_name:
            meta_parts.append(chan_name)
        if code:
            meta_parts.append(f"编号 {code}")
        if region and region != "无":
            meta_parts.append(region)
        if nature or manner:
            meta_parts.append("/".join(filter(None, [nature, manner])))
        meta = " · ".join(meta_parts)

        # 把元信息塞到 summary 开头(避免丢信息,Claude 会看到)
        if meta:
            summary = f"[{meta}] {summary}" if summary else f"[{meta}]"

        return NewsItem(
            title=title,
            url=url,
            source=self.name,
            category=self.category,
            published=published,
            summary=summary,
        )


def _parse_notice_time(s: str) -> Optional[datetime]:
    """'2026-06-24 18:06:39' → datetime with UTC tz。"""
    if not s:
        return None
    try:
        dt = datetime.strptime(s.strip(), "%Y-%m-%d %H:%M:%S")
        return dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


_TAG_RE = re.compile(r"<[^>]+>")
_STYLE_BLOCK_RE = re.compile(r"<(style|script)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
# 多选择器 CSS 块: "#a h1, #a h2, #a p { ... }" 贪婪匹配花括号内的全部
_CSS_MULTI_RULE_RE = re.compile(r"[.#][\w-]+(?:[^{}]*?)\{[^{}]*\}")
_WS_RE = re.compile(r"\s+")
# 匹配一段中文文字(包括数字字母)
_ZH_TEXT_RE = re.compile(r"[一-鿿A-Za-z0-9]{6,}")


def _clean_summary(html: str, max_len: int = 400) -> str:
    """从详情 description 字段(通常是含 CSS 的 HTML)里提纯文本。

    军队采购网的 description 经常是「CSS 大块 + 简短正文」结构,简单的正则
    去 CSS 会留尾巴。本函数:剥标签 → 多次扫 CSS 块 → 找第一段连续中文。
    """
    if not html:
        return ""
    # 1. 整段剥 <script> / <style>
    html = _STYLE_BLOCK_RE.sub(" ", html)
    # 2. 去掉所有 HTML 标签
    text = _TAG_RE.sub(" ", html)
    # 3. HTML 实体还原
    text = (
        text.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
    )
    # 4. 多轮剥 CSS 块(贪婪模式,直到没剩余为止)
    for _ in range(5):
        before = text
        text = _CSS_MULTI_RULE_RE.sub(" ", text)
        if text == before:
            break
    # 5. 压缩空白
    text = _WS_RE.sub(" ", text).strip()
    # 6. 跳过开头剩余的 CSS 残渣:从第一段中文字符开始
    m = _ZH_TEXT_RE.search(text)
    if m:
        text = text[m.start():]
    if len(text) > max_len:
        text = text[:max_len].rstrip() + "…"
    return text


__all__ = ["PlapCollector", "_make_nsssjss"]