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


# =============================================================================
# 信息收集模板数据模型 (0.5.x 新增)
# =============================================================================
class IntentTenderItem(BaseModel):
    """Table 0 单条: 招标动态·意向公告。"""

    sector: str                       # 板块: 数据与信息系统 / 网络安全 / 软件测评 / 计算机
    keywords: str = ""                # 命中该板块的核心关键词 (用"、"分隔)
    project_name: str                 # 项目名称
    requirement: str = ""             # ≤100 字需求概括 (Table 0 C4 列)
    budget: str = ""                  # 预算金额 (Table 0 C5 列)
    publish_date: str = ""            # 信息发布时间 / 发布日期 (Table 0 C6 列, 字段名保持向后兼容)
    source_platform: str = ""         # 信息来源平台 (Table 0 C7 列)
    url: str = ""                     # 来源 URL (enrich 阶段访问此 URL 补全 budget)


class PurchaseTenderItem(BaseModel):
    """Table 1 单条: 招标动态·采购公告。"""

    sector: str                       # 板块
    keywords: str = ""
    project_name: str
    summary: str = ""                 # ≤100 字项目概况 (Table 1 C4 列)
    max_price: str = ""               # 最高限价 (Table 1 C5 列)
    source_platform: str = ""         # 信息来源平台 (Table 1 C6 列)
    remark: str = ""                  # 备注 (Table 1 C7 列, 模板原本无表头, 已补 "备注")
    url: str = ""                     # 来源 URL (enrich 阶段访问此 URL 补全 max_price)


class CompetitorProcurement(BaseModel):
    """Table 2 单条: 主要竞争对手采购动态。"""

    group: str                        # 所属集团
    unit: str                         # 单位名称
    market: str = ""                  # 市场动态 (Table 2 C3 列)
    product: str = ""                 # 产品动态 (Table 2 C4 列)
    tech: str = ""                    # 技术动态 (Table 2 C5 列)
    sensitive_event: str = ""         # 敏感事件 (Table 2 C6 列, 查军采网-监督管理)
    source_platform: str = ""         # 信息来源平台 (Table 2 C7 列)


class WechatArticleItem(BaseModel):
    """Table 4+ 单条: 全军武器装备采购信息网 公众号文章 (0.7.x 新增)。

    表格呈现方式: 每篇文章在 docx 里是 1 个独立的 Table 块
      - 第 1 行 (合并): 文章标题
      - 第 2..N+1 行: table_rows 1:1 还原 (RSS 原表结构)

    数据流:
      1. WechatRssCollector 拉 RSS → NewsItem.extra["table_rows"] = [[..],[..]]
      2. processor 喂给 Claude 标题 + 表格预览 (≤200字), Claude 输出 sector/keywords/summary
      3. pipeline 把 table_rows 从原始 NewsItem 透传回 WechatArticleItem
      4. fill_info_template → append_wechat_blocks → 每个 WechatArticleItem = 1 个独立 Table
    """

    title: str                                # 文章标题 (去掉 [公众号名] 前缀)
    title_date: str = ""                      # 标题里的日期 YYYY-MM-DD
    sector: str = ""                          # 4 大板块之一 / "其他"
    keywords: str = ""                        # 命中该板块的核心关键词 (用"、"分隔)
    summary: str = ""                         # 60-80 字商机摘要 (Claude 输出)
    table_rows: list[list[str]] = Field(default_factory=list)  # RSS 原表, Claude 输出后从 NewsItem 透传
    url: str = ""                             # 文章原文链接
    source_platform: str = "全军武器装备采购信息网-公众号"


class OmittedCount(BaseModel):
    """被 100 条硬上限截掉的条目计数。"""

    intent_omitted: int = 0
    purchase_omitted: int = 0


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

    # ===== 0.5.x: 信息收集模板字段 (Table 0/1/2) =====
    intent_tenders: list[IntentTenderItem] = Field(default_factory=list)
    purchase_tenders: list[PurchaseTenderItem] = Field(default_factory=list)
    competitor_procurement: list[CompetitorProcurement] = Field(default_factory=list)
    omitted_count: OmittedCount = Field(default_factory=OmittedCount)

    # ===== 0.7.x: 公众号文章 (Table 4+, 每篇文章 1 个独立 Table 块) =====
    wechat_articles: list[WechatArticleItem] = Field(default_factory=list)