"""数据模型 — 七〇六所市场商机日报。

四层结构:
    NewsItem                 原始抓取条目(任意源)
    CompetitorSignal         Claude 处理后的单条竞品信号
    TenderItem               单条招标商机
    ActionItem               单条建议行动
    CompetitorBlock          单个竞品的段(2-3 条信号 + 金矿判断)
    Brief                    最终邮件渲染结构

Brief 字段命名约定:
    - today_*  当天最新段(必填, 每天都有内容)
    - weekly_* 近一周重要段(可选, weekly_* 字段默认 None, BRIEF_MODE=today_only 时不渲染)
    - 8 字段平行结构, 回退零成本 (只需 BRIEF_MODE=today_only)
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


# =============================================================================
# 原始抓取层
# =============================================================================
class NewsItem(BaseModel):
    """单条原始抓取条目。

    published: 来源给的时间戳(可能为 None, 如纯 HTML 列表页)
    collected_at: 累积库写入时间(archive.append 时自动填, 用于无 published 的归桶)
    """

    title: str
    url: str
    source: str
    category: str = "other"
    published: Optional[datetime] = None
    summary: str = ""
    collected_at: Optional[datetime] = None
    extra: dict = Field(default_factory=dict)


# =============================================================================
# Claude 处理后的细分项
# =============================================================================
class CompetitorSignal(BaseModel):
    """单条竞品信号。"""

    title: str
    url: str
    signal_type: str = ""          # 新签合同 / 产品发布 / 高层动态 / 资质获取 / 战略合作 / ...
    published: Optional[str] = None  # 字符串,Claude 输出格式不可控,保留 ISO 字符串
    summary: str                   # 60-100 字中文商机摘要


class TenderItem(BaseModel):
    """单条招标商机。"""

    title: str
    url: str
    deadline: Optional[str] = None    # "YYYY-MM-DD" 或原文
    budget: Optional[str] = None      # "¥123万"
    buyer: str = ""                   # 采购方
    domain: str = ""                  # 计算机 / 大数据 / 网络安全 / 软件测评
    match_score: int = 0              # 1-10
    summary: str = ""                 # 60-100 字


class ActionItem(BaseModel):
    """一条今日建议行动。"""

    action: str           # 具体动作
    priority: str = "P1"  # P0 / P1 / P2
    rationale: str = ""   # 为什么


# =============================================================================
# 邮件渲染结构
# =============================================================================
class CompetitorBlock(BaseModel):
    """单个竞品的段(2-3 条信号 + 金矿判断)。"""

    name: str
    signals: list[CompetitorSignal] = Field(default_factory=list)
    gold_mine: str = ""     # 2-3 句商机判断


class Brief(BaseModel):
    """Claude 生成的结构化商机日报。

    字段分组:
      - date / week_range / snapshot:    元信息
      - today_* (4 个):                  第一段"当日最新"
      - weekly_* (4 个, 默认 None):      第二段"近一周重要", 可选

    weekly_* 默认 None 的好处:
      - BRIEF_MODE=today_only 时不传这两字段即可
      - 渲染层用 `{% if brief.weekly_summary %}` 守护即可隐藏整段
    """

    # ===== 元信息 =====
    date: str
    week_range: str = ""                                  # "YYYY-MM-DD ~ YYYY-MM-DD"
    snapshot: dict = Field(default_factory=dict)           # 替代原 brief.__dict__["snapshot"] hack

    # ===== 第一段: 当日最新 =====
    today_headline: list[str] = Field(default_factory=list)
    today_competitors: list[CompetitorBlock] = Field(default_factory=list)
    today_tenders_by_domain: dict[str, list[TenderItem]] = Field(default_factory=dict)
    today_actions: list[ActionItem] = Field(default_factory=list)

    # ===== 第二段: 近一周重要 (可选, 回退零成本) =====
    weekly_summary: Optional[list[str]] = None
    weekly_competitors: Optional[list[CompetitorBlock]] = None
    weekly_tenders_by_domain: Optional[dict[str, list[TenderItem]]] = None
    weekly_themes: Optional[list[str]] = None