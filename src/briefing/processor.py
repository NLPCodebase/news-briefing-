"""调用 Claude 处理原始条目,输出结构化市场商机日报 JSON。

入口:
    process_today_only(raw_items)   单段(只 today),回退路径 (旧邮件商机日报)
    process_dual(today, weekly)     两段(today + weekly),主路径 (旧邮件商机日报)
    process_info(today, weekly, profile)  0.5.x 新增: 信息收集 3 张表

复用既有基础设施:
  - _extract_json / _repair_inner_quotes  容错中文嵌套引号
  - _call_anthropic / _call_claude_cli     两路 Claude 调用
  - prompts/market_brief.md                prompt 模板 (旧两段输入)
  - prompts/info_collection.md             0.5.x 新 prompt 模板 (信息收集 3 表)
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import get_config, load_user_profile
from .models import (
    ActionItem,
    Brief,
    CompetitorBlock,
    CompetitorProcurement,
    CompetitorSignal,
    IntentTenderItem,
    NewsItem,
    OmittedCount,
    PurchaseTenderItem,
    TenderItem,
)
from .utils import _norm, _shingles, jaccard, today_str

log = logging.getLogger("briefing.processor")

PROMPTS_DIR_NAME = "prompts"
PROMPT_FILE = "market_brief.md"
PROMPT_INFO_FILE = "info_collection.md"   # 0.5.x 新增

DOMAINS = ["计算机", "大数据", "网络安全", "软件测评"]

# 引号/书名号归一化 (用于 _lookup_url 跨 title 等价匹配)
# 覆盖: ASCII " ' | 全角 "" '' | 中文 「」『』 | 《》
_BRACKETS_RE = re.compile(
    r'[“”‘’'   # " " ' '
    r'「」『』'    # 「」 『』
    r'《》'                # 《》
    r'"]'                          # ASCII " "
)


def _norm_title(s: str) -> str:
    """归一化引号/书名号, 用于跨 title 子串匹配。

    例: '「天基物联网」硬件' -> '天基物联网硬件'
        '"天基物联网"硬件' -> '天基物联网硬件'
    """
    return _BRACKETS_RE.sub("", s)

# weekly 段挑选时给"近期/重要招标"加分的关键词
# 0.4.x: weekly 段只关心招标, 删除了原"战略/资质/合作/揭牌/获奖/认证"
#        等竞品向关键词
_WEEKLY_KEYWORDS = (
    "中标", "招标", "采购", "公告", "比选", "竞价", "磋商", "询价",
    "预算", "截止", "报名", "资质要求", "项目编号",
)
_WEEKLY_MAX_N = 120
_WEEKLY_TODAY_JACCARD = 0.7    # 与 today 标题相似度超过此阈值的降权

# 0.5.x: Table 0/1 排除关键词 — 用户要求:
#   "不要把结果公示放进去" — Table 0 (采购意向) 和 Table 1 (采购公告)
#   只保留待投标/待应标的项目, 排除已结束/已变更的公示。
_EXCLUDE_TENDER_KEYWORDS = (
    "中标公示", "中标公告", "结果公示", "成交公示", "成交公告",
    "中选公示", "中选公告", "成交结果",
    "变更公告", "更正公告", "废标公告", "流标公告", "终止公告",
    "合同公示", "合同公告", "终止公示",
)
_COMPETITOR_UNIT_KEYS = (
    # 竞品单位简称, 用于在 plap 中标公告里反查竞品中标
    "15所", "电科15", "中电15",
    "28所", "电科28", "中电28", "莱斯",
    "空天院", "空天信息", "中科院空天",
)

# 0.5.x: 信息收集模板字段硬上限
_MAX_INTENT = 100
_MAX_PURCHASE = 100
_SUMMARY_MAX_LEN = 100


# =============================================================================
# Weekly 预筛
# =============================================================================
def _score_and_filter_weekly(
    weekly: list[NewsItem],
    today: list[NewsItem],
    max_n: int = _WEEKLY_MAX_N,
) -> list[NewsItem]:
    """按"近期 + 关键词 + 与 today 相似度"打分, 取 top max_n。

    评分:
      +5  published 在最近 24h
      +3  published 在 24-48h 内
      +1  published 在 48-72h 内
      +3  标题含 WEEKLY_KEYWORDS 中任意一个
      -3  标题与 today 任何一条 Jaccard > 0.7 (避免与 today 重复)
    """
    today_titles = [_norm(it.title) for it in today]
    now = datetime.now(timezone.utc)
    scored: list[tuple[int, float, NewsItem]] = []
    for it in weekly:
        s = 0
        # 时效性加分
        if it.published:
            age_h = (now - it.published).total_seconds() / 3600
            if age_h < 24:
                s += 5
            elif age_h < 48:
                s += 3
            elif age_h < 72:
                s += 1
        # 关键词加分
        for kw in _WEEKLY_KEYWORDS:
            if kw in it.title:
                s += 3
                break
        # 与 today 相似降权
        norm_title = _norm(it.title)
        sh = _shingles(norm_title, k=3)
        for tt in today_titles:
            if not tt:
                continue
            if jaccard(sh, _shingles(tt, k=3)) > _WEEKLY_TODAY_JACCARD:
                s -= 3
                break
        # 二级排序键:发布时间(降序), 保证稳定
        ts = it.published.timestamp() if it.published else 0.0
        scored.append((s, ts, it))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [it for _, _, it in scored[:max_n]]


# =============================================================================
# Prompt 构建
# =============================================================================
def _load_prompt_template() -> str:
    from .config import PROMPTS_DIR
    return (PROMPTS_DIR / PROMPT_FILE).read_text(encoding="utf-8")


def _dump_items(items: list[NewsItem]) -> str:
    """NewsItem 列表 → JSON 字符串, summary 截 120 字。"""
    return json.dumps(
        [
            {
                "title": it.title,
                "url": it.url,
                "source": it.source,
                "category": it.category,
                "published": it.published.isoformat() if it.published else None,
                "summary": it.summary[:120],
            }
            for it in items
        ],
        ensure_ascii=False,
    )


def _build_user_prompt_single(raw_items: list[NewsItem], max_items: int = 80) -> str:
    """单段 prompt (回退路径 BRIEF_MODE=today_only)."""
    profile = load_user_profile()
    ignore = profile.get("ignore_keywords", [])
    template = _load_prompt_template()

    sorted_items = sorted(
        raw_items,
        key=lambda x: x.published or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )[:max_items]

    return (
        template
        .replace("{user_profile}", json.dumps(profile, ensure_ascii=False))
        .replace("{ignore_keywords}", "、".join(ignore))
        .replace("{today_count}", str(len(sorted_items)))
        .replace("{recent_count}", "0")
        .replace("{weekly_window_days}", "0")
        .replace("{raw_today}", _dump_items(sorted_items))
        .replace("{raw_recent}", "[]")
    )


def _build_user_prompt_dual(
    today_items: list[NewsItem],
    weekly_items: list[NewsItem],
    weekly_window_days: int = 7,
) -> str:
    """两段 prompt (主路径 BRIEF_MODE=dual).

    today_items: 当天抓到的(已含 collected_at 自动填好的)
    weekly_items: 过去 N 天但不是今天的(已预筛到 ≤120 条)
    """
    profile = load_user_profile()
    ignore = profile.get("ignore_keywords", [])
    template = _load_prompt_template()

    # 按 published 倒序; 无 published 的放最后
    sort_key = lambda x: x.published or datetime.min.replace(tzinfo=timezone.utc)
    today_sorted = sorted(today_items, key=sort_key, reverse=True)
    weekly_sorted = sorted(weekly_items, key=sort_key, reverse=True)

    return (
        template
        .replace("{user_profile}", json.dumps(profile, ensure_ascii=False))
        .replace("{ignore_keywords}", "、".join(ignore))
        .replace("{today_count}", str(len(today_sorted)))
        .replace("{recent_count}", str(len(weekly_sorted)))
        .replace("{weekly_window_days}", str(weekly_window_days))
        .replace("{raw_today}", _dump_items(today_sorted))
        .replace("{raw_recent}", _dump_items(weekly_sorted))
    )


# =============================================================================
# JSON 容错
# =============================================================================
def _extract_json(text: str) -> dict[str, Any]:
    """从模型输出中抠出 JSON(容忍前后杂讯 / markdown 围栏 / 字符串内未转义引号)。"""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    if "{" in text and "}" in text:
        text = text[text.index("{") : text.rindex("}") + 1]

    text = text.replace("“", '"').replace("”", '"')
    text = text.replace("‘", "'").replace("’", "'")

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    repaired = _repair_inner_quotes(text)
    try:
        log.info("启发式 JSON 修复成功")
        return json.loads(repaired)
    except json.JSONDecodeError as e:
        debug_path = Path(__file__).resolve().parents[2] / "logs" / "claude_raw_output.txt"
        debug_path.parent.mkdir(parents=True, exist_ok=True)
        debug_path.write_text(text, encoding="utf-8")
        log.error("JSON 解析失败 (%s);原始输出已写入 %s", e, debug_path)
        raise


def _repair_inner_quotes(text: str) -> str:
    """容错中文/嵌套 ASCII 双引号。

    思路: 跟踪"现在是否在 JSON 字符串内"。
    合法关闭引号后面必须是 : , } ] 之一(或文件末尾);
    后面跟中文/字母/数字 → 说明这是嵌套的内层引号, 替换成「」。
    """
    out: list[str] = []
    in_string = False
    escape = False
    # 把 text 转成 list 方便 lookahead
    chars = list(text)
    n = len(chars)
    for i, ch in enumerate(chars):
        if escape:
            out.append(ch)
            escape = False
            continue
        if ch == "\\":
            out.append(ch)
            escape = True
            continue
        if ch == '"':
            if not in_string:
                in_string = True
                out.append(ch)
            else:
                # 看下一个非空白字符
                j = i + 1
                while j < n and chars[j] in " \t\r\n":
                    j += 1
                next_ch = chars[j] if j < n else ""
                if next_ch in ":,}]":
                    # 合法关闭
                    in_string = False
                    out.append(ch)
                else:
                    # 嵌套引号, 替换成「」(奇数次) 或 」(偶数次)
                    out.append("「" if out.count('"') % 2 == 0 else "」")
            continue
        out.append(ch)
    return "".join(out)


# =============================================================================
# Claude 调用
# =============================================================================
async def _call_anthropic(prompt: str) -> dict[str, Any]:
    from anthropic import AsyncAnthropic

    cfg = get_config()
    client = AsyncAnthropic(api_key=cfg.anthropic_api_key)
    msg = await client.messages.create(
        model=cfg.anthropic_model,
        max_tokens=4096,
        temperature=0.3,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
    log.info("Claude 返回 %d 字符,in=%d out=%d",
             len(text), msg.usage.input_tokens, msg.usage.output_tokens)
    return _extract_json(text)


def _call_claude_cli(prompt: str) -> dict[str, Any]:
    import subprocess
    import tempfile
    from pathlib import Path
    from .config import get_config

    cfg = get_config()
    # CLI 模式:以 "# 用户偏好" 切分 system/user, 比单段 prompt 更稳
    system_part, _, user_part = prompt.partition("# 用户偏好")
    if not system_part.strip():
        # fallback: 旧 prompt 用 "# 抓取到的原始条目" 切分
        system_part, _, user_part = prompt.partition("# 抓取到的原始条目")

    # system prompt 和 user prompt 都可能很长(460 条 JSON 拼接),
    # 直接传命令行超 Windows 32K 限制 → 写到临时文件。
    # system: --system-prompt-file 读
    # user:   写到 tmp, 再 cat | claude -p 走 stdin
    tmp_dir = Path(tempfile.gettempdir())
    sys_path = tmp_dir / "briefing_system_prompt.md"
    user_path = tmp_dir / "briefing_user_prompt.md"
    sys_path.write_text(system_part.strip(), encoding="utf-8")
    user_path.write_text(user_part.strip(), encoding="utf-8")

    cmd = [
        "claude", "-p",
        "--model", cfg.anthropic_model,
        "--system-prompt-file", str(sys_path),
        "--output-format", "text",
        "--dangerously-skip-permissions",
    ]
    log.info("调用 claude CLI (model=%s, system=%d 字 → %s, user=%d 字 → %s, stdin)",
             cfg.anthropic_model, len(system_part), sys_path.name, len(user_part), user_path.name)
    with user_path.open("rb") as stdin_f:
        result = subprocess.run(
            cmd,
            stdin=stdin_f,
            capture_output=True,
            timeout=1500,
        )
    if result.returncode != 0:
        err = result.stderr.decode("utf-8", "ignore")[:500]
        raise RuntimeError(f"claude CLI exit {result.returncode}: {err}")
    return _extract_json(result.stdout.decode("utf-8", "ignore"))


# =============================================================================
# 数据组装
# =============================================================================
def _build_competitors(raw: list[dict[str, Any]]) -> list[CompetitorBlock]:
    blocks: list[CompetitorBlock] = []
    for c in raw or []:
        name = (c.get("name") or "").strip()
        if not name:
            continue
        signals = []
        for s in c.get("signals", []) or []:
            if not s.get("title") or not s.get("url"):
                continue
            signals.append(CompetitorSignal(
                title=str(s.get("title", "")).strip(),
                url=str(s.get("url", "")).strip(),
                signal_type=str(s.get("signal_type", "")).strip(),
                published=str(s.get("published", "")).strip() or None,
                summary=str(s.get("summary", "")).strip(),
            ))
        blocks.append(CompetitorBlock(
            name=name,
            signals=signals,
            gold_mine=str(c.get("gold_mine", "")).strip(),
        ))
    return blocks


def _build_tenders(raw: dict[str, Any] | None) -> dict[str, list[TenderItem]]:
    out: dict[str, list[TenderItem]] = {d: [] for d in DOMAINS}
    raw = raw or {}
    for domain in DOMAINS:
        for t in raw.get(domain, []) or []:
            if not t.get("title") or not t.get("url"):
                continue
            try:
                score = int(float(t.get("match_score", 0)))
            except (TypeError, ValueError):
                score = 0
            out[domain].append(TenderItem(
                title=str(t.get("title", "")).strip(),
                url=str(t.get("url", "")).strip(),
                deadline=str(t.get("deadline", "")).strip() or None,
                budget=str(t.get("budget", "")).strip() or None,
                buyer=str(t.get("buyer", "")).strip(),
                domain=domain,
                match_score=score,
                summary=str(t.get("summary", "")).strip(),
            ))
    for d in DOMAINS:
        out[d].sort(key=lambda x: -x.match_score)
        out[d] = out[d][:5]
    return out


def _build_actions(raw: list[dict[str, Any]]) -> list[ActionItem]:
    out: list[ActionItem] = []
    for a in raw or []:
        action = str(a.get("action", "")).strip()
        if not action:
            continue
        prio = str(a.get("priority", "P1")).strip().upper()
        if prio not in {"P0", "P1", "P2"}:
            prio = "P1"
        out.append(ActionItem(
            action=action,
            priority=prio,
            rationale=str(a.get("rationale", "")).strip(),
        ))
    return out


def _drop_weekly_dupes(
    weekly_tenders: dict[str, list[TenderItem]] | None,
    today_urls: set[str],
) -> None:
    """post-process: 从 weekly 招标段里过滤掉 url 在 today_urls 里的条目 (就地修改)。

    0.4.x 起 weekly 段不再包含竞品信号, 这里只看招标。
    不信任 Claude, 重复 URL 不会出现在同一份简报里。
    """
    if weekly_tenders:
        for d in list(weekly_tenders.keys()):
            weekly_tenders[d] = [t for t in weekly_tenders[d] if t.url and t.url not in today_urls]


def _collect_today_urls(brief: Brief) -> set[str]:
    """收集 today_* 段所有 URL, 用于过滤 weekly 重复。"""
    urls: set[str] = set()
    for c in brief.today_competitors:
        for s in c.signals:
            if s.url:
                urls.add(s.url)
    for items in brief.today_tenders_by_domain.values():
        for t in items:
            if t.url:
                urls.add(t.url)
    return urls


# =============================================================================
# 主入口
# =============================================================================
async def _call_claude(prompt: str) -> dict[str, Any]:
    """根据配置选 Anthropic API 或 Claude CLI 通道。"""
    cfg = get_config()
    if cfg.use_claude_cli:
        return _call_claude_cli(prompt)
    return await _call_anthropic(prompt)


async def process_today_only(raw_items: list[NewsItem]) -> Brief:
    """回退路径: 单段, 只 today_*, weekly_* 全部 None。"""
    prompt = _build_user_prompt_single(raw_items)
    data = await _call_claude(prompt)

    return Brief(
        date=data.get("date") or today_str(),
        week_range="",
        snapshot={},
        today_headline=[str(x).strip() for x in (data.get("headline_tldr") or []) if str(x).strip()],
        today_competitors=_build_competitors(data.get("competitors", [])),
        today_tenders_by_domain=_build_tenders(data.get("tenders_by_domain", {})),
        today_actions=_build_actions(data.get("actions", [])),
        # weekly_* 全部 None → 渲染层不渲染
    )


async def process_dual(
    today_items: list[NewsItem],
    weekly_items: list[NewsItem],
    weekly_window_days: int = 7,
) -> Brief:
    """主路径: 两段, today + weekly.

    today_items 来自 archive.load_today()
    weekly_items 来自 archive.load_recent(WEEKLY_WINDOW_DAYS, exclude_today=True) 并经过 _score_and_filter_weekly
    """
    prompt = _build_user_prompt_dual(today_items, weekly_items, weekly_window_days)
    data = await _call_claude(prompt)

    today = Brief.model_validate({
        "date": data.get("date") or today_str(),
        "today_headline": [str(x).strip() for x in (data.get("headline_tldr") or []) if str(x).strip()],
        "today_competitors": _build_competitors(data.get("competitors", [])),
        "today_tenders_by_domain": _build_tenders(data.get("tenders_by_domain", {})),
        "today_actions": _build_actions(data.get("actions", [])),
    })

    # weekly 段 (可选) — 0.4.x 起只包含招标信息, 不再包含 weekly_competitors
    weekly_summary = _clean_list(data.get("weekly_summary"))
    weekly_tenders = _build_tenders(data.get("weekly_tenders_by_domain", {}))
    if not any(weekly_tenders.values()):
        weekly_tenders = None
    weekly_themes = _clean_list(data.get("weekly_themes"))

    # 冷启动: weekly_tenders 与 weekly_themes 都为空时 weekly_summary 也置 None
    if weekly_tenders is None and not weekly_themes:
        weekly_summary = None
        weekly_themes = None

    # post-process: weekly url 去重 today url (只看招标, 竞品已不在 weekly 段)
    today_urls = _collect_today_urls(today)
    _drop_weekly_dupes(weekly_tenders, today_urls)

    # week_range
    from datetime import date, timedelta
    end_d = date.today() - timedelta(days=1)
    start_d = end_d - timedelta(days=weekly_window_days - 1)
    week_range = f"{start_d.isoformat()} ~ {end_d.isoformat()}"

    brief = today.model_copy(deep=True)
    brief.week_range = week_range
    brief.weekly_summary = weekly_summary
    brief.weekly_tenders_by_domain = weekly_tenders
    brief.weekly_themes = weekly_themes
    return brief


def _clean_list(raw: Any) -> list[str] | None:
    """把 Claude 输出的 list 字段清洗成 list[str] 或 None。"""
    if raw is None:
        return None
    if not isinstance(raw, list):
        return None
    out = [str(x).strip() for x in raw if str(x).strip()]
    return out or None


# =============================================================================
# 0.5.x: 信息收集 (3 张表) 处理入口
# =============================================================================
def _load_info_prompt_template() -> str:
    from .config import PROMPTS_DIR
    return (PROMPTS_DIR / PROMPT_INFO_FILE).read_text(encoding="utf-8")


def _build_user_prompt_info(
    today_items: list[NewsItem],
    recent_items: list[NewsItem],
    recent_window_days: int = 7,
    *,
    intent_items: list[NewsItem] | None = None,
    intent_window_days: int = 3,
    purchase_items: list[NewsItem] | None = None,
    purchase_window_days: int = 3,
    competitor_items: list[NewsItem] | None = None,
    competitor_window_days: int = 14,
    competitor_wins: list[NewsItem] | None = None,
    wechat_items: list[NewsItem] | None = None,
    wechat_window_days: int = 7,
) -> str:
    """信息收集 3 张表 prompt。

    today_items:     今天 published 的 (含无 published 但 collected_at 在今天的)
                     — 仅作"今日条目"上下文, 不直接喂 Table 0/1
    recent_items:    过去 N 天但不是今天的招标上下文 (默认 7 天, 给 Claude 看趋势)
    intent_items:    0.6.x 新增: 过去 intent_window_days 天的采购意向候选池
                     (默认 3 天, 含 today + prev 2 天) — 喂 Table 0 用
    intent_window_days: Table 0 意向窗口 (默认 3, 配 .env INTENT_WINDOW_DAYS)
    purchase_items:  0.6.x 新增: 过去 purchase_window_days 天的采购公告候选池
                     (默认 3 天) — 喂 Table 1 用
    purchase_window_days: Table 1 采购窗口 (默认 3, 配 .env PURCHASE_WINDOW_DAYS)
    competitor_items: 过去 competitor_window_days 天的竞品动态
                      (默认 14 天, 独立窗口, 喂 Table 2 用)
    competitor_wins: 从 today+recent 中筛出的"竞品中标/成交"线索,
                     给 Claude 写到 Table 2 对应单位的 market 字段
    wechat_items:    0.7.x 新增: 公众号文章候选 (category=wechat-*)
                     — 喂 Claude 分类用 (title + 表格预览 ≤200字, 完整 table_rows 不喂)
    wechat_window_days: 公众号文章窗口 (默认 7, 配 .env WECHAT_WINDOW_DAYS)
    """
    profile = load_user_profile()
    ignore = profile.get("ignore_keywords", [])
    template = _load_info_prompt_template()

    # 竞争对手清单
    competitor_procurement_cfg = (
        profile.get("focus", {}).get("客户对手", {}) or {}
    ).get("competitor_procurement", [])
    if competitor_procurement_cfg:
        competitor_lines = [
            f"{i+1}. {c['group']} / {c['unit']}"
            for i, c in enumerate(competitor_procurement_cfg)
        ]
        competitor_list = "\n".join(competitor_lines)
    else:
        competitor_list = "1. 中国电子 / 电子15所\n2. 中国电科 / 电科28所\n3. 中国科学院 / 空天信息创新研究院"

    sort_key = lambda x: x.published or datetime.min.replace(tzinfo=timezone.utc)
    today_sorted = sorted(today_items, key=sort_key, reverse=True)
    recent_sorted = sorted(recent_items, key=sort_key, reverse=True)
    intent_sorted = sorted(intent_items or [], key=sort_key, reverse=True)
    purchase_sorted = sorted(purchase_items or [], key=sort_key, reverse=True)
    competitor_sorted = sorted(
        competitor_items or [], key=sort_key, reverse=True,
    )
    wins_sorted = sorted(competitor_wins or [], key=sort_key, reverse=True)
    # 0.7.x: 公众号文章按 title_date 倒序 (max 50 篇喂 Claude, 防 token 爆)
    wechat_sorted = sorted(
        wechat_items or [], key=sort_key, reverse=True,
    )[:50]

    # 0.7.x: 构造 raw_wechat — 每篇标题 + 表格预览 (≤200字), 不喂完整表格
    raw_wechat_dump = json.dumps(
        _dump_wechat_for_prompt(wechat_sorted, max_preview_chars=200),
        ensure_ascii=False, indent=2,
    )

    return (
        template
        .replace("{user_profile}", json.dumps(profile, ensure_ascii=False))
        .replace("{ignore_keywords}", "、".join(ignore))
        .replace("{competitor_list}", competitor_list)
        .replace("{today_count}", str(len(today_sorted)))
        .replace("{recent_count}", str(len(recent_sorted)))
        .replace("{recent_window_days}", str(recent_window_days))
        .replace("{intent_count}", str(len(intent_sorted)))
        .replace("{intent_window_days}", str(intent_window_days))
        .replace("{purchase_count}", str(len(purchase_sorted)))
        .replace("{purchase_window_days}", str(purchase_window_days))
        .replace("{competitor_count}", str(len(competitor_sorted)))
        .replace("{competitor_window_days}", str(competitor_window_days))
        .replace("{competitor_wins_count}", str(len(wins_sorted)))
        .replace("{wechat_count}", str(len(wechat_sorted)))
        .replace("{wechat_window_days}", str(wechat_window_days))
        .replace("{raw_today}", _dump_items(today_sorted))
        .replace("{raw_recent}", _dump_items(recent_sorted))
        .replace("{raw_intent}", _dump_items(intent_sorted))
        .replace("{raw_purchase}", _dump_items(purchase_sorted))
        .replace("{raw_competitors}", _dump_items(competitor_sorted))
        .replace("{raw_competitor_wins}", _dump_items(wins_sorted))
        .replace("{raw_wechat}", raw_wechat_dump)
    )


def _dump_wechat_for_prompt(
    items: list[NewsItem],
    *,
    max_preview_chars: int = 200,
) -> list[dict]:
    """为 Claude 准备公众号文章的"轻量预览": 标题 + 表格预览 (前 3 行, ≤max_preview_chars)。

    table_rows 完整版**不喂 Claude** (防 token 爆), 只喂摘要预览。
    完整 table_rows 会在 Claude 输出后, 通过 title 反查从原始 NewsItem 透传。
    """
    out: list[dict] = []
    for it in items:
        rows = it.extra.get("table_rows", [])
        # 表格预览: 前 3 行用 " | " 拼接, 截到 max_preview_chars 字
        preview_parts: list[str] = []
        for row in rows[:3]:
            preview_parts.append(" | ".join(str(c) for c in row if c))
        preview = " || ".join(preview_parts)[:max_preview_chars]
        out.append({
            "title": it.title,
            "title_date": it.extra.get("title_date", ""),
            "url": it.url,
            "table_preview": preview,
            "table_row_count": len(rows),
            "table_col_count": it.extra.get("table_col_count", 0),
        })
    return out


def _build_intent_tenders(
    raw: list[dict[str, Any]],
    url_lookup: dict[str, str] | None = None,
) -> list[IntentTenderItem]:
    """组装 Table 0 数据, 严格 ≤ 100 字截断, 整体 ≤ 100 条。

    url_lookup: title -> url 反查表 (process_info 用 today/recent NewsItem 构建)
        Claude 不输出 URL, 我们通过 project_name 在源 NewsItem 里反查填入 url,
        给下游 enrich 阶段用 (访问公告页抽预算/限价)。
    """
    items: list[IntentTenderItem] = []
    for t in raw or []:
        project_name = str(t.get("project_name", "")).strip()
        if not project_name:
            continue
        items.append(IntentTenderItem(
            sector=str(t.get("sector", "")).strip(),
            keywords=str(t.get("keywords", "")).strip(),
            project_name=project_name,
            requirement=_truncate(str(t.get("requirement", "")).strip(), _SUMMARY_MAX_LEN),
            budget=str(t.get("budget", "")).strip(),
            publish_date=str(t.get("publish_date", "")).strip(),
            source_platform=str(t.get("source_platform", "")).strip(),
            url=_lookup_url(project_name, url_lookup),
        ))
    if len(items) > _MAX_INTENT:
        items = items[:_MAX_INTENT]
    return items


def _build_purchase_tenders(
    raw: list[dict[str, Any]],
    url_lookup: dict[str, str] | None = None,
) -> list[PurchaseTenderItem]:
    """组装 Table 1 数据, 严格 ≤ 100 字截断, 整体 ≤ 100 条。

    url_lookup: 同 _build_intent_tenders。
    """
    items: list[PurchaseTenderItem] = []
    for t in raw or []:
        project_name = str(t.get("project_name", "")).strip()
        if not project_name:
            continue
        items.append(PurchaseTenderItem(
            sector=str(t.get("sector", "")).strip(),
            keywords=str(t.get("keywords", "")).strip(),
            project_name=project_name,
            summary=_truncate(str(t.get("summary", "")).strip(), _SUMMARY_MAX_LEN),
            max_price=str(t.get("max_price", "")).strip(),
            source_platform=str(t.get("source_platform", "")).strip(),
            remark=str(t.get("remark", "")).strip(),
            url=_lookup_url(project_name, url_lookup),
        ))
    if len(items) > _MAX_PURCHASE:
        items = items[:_MAX_PURCHASE]
    return items


# 0.7.x: 公众号文章组装 (Table 4+) — Claude 只分类, table_rows 从原始 NewsItem 透传
def _build_wechat_articles(
    raw: list[dict[str, Any]],
    wechat_pool: list[NewsItem],
) -> list["WechatArticleItem"]:
    """组装 Table 4+ 公众号文章 (0.7.x 新增)。

    Claude 输出 wechat_articles 数组 (含 title / sector / keywords / summary),
    table_rows / url 从原始 wechat_pool 按 title 反查透传 (Claude 不重新生成表格)。

    Args:
        raw:         Claude 输出的 wechat_articles 列表
        wechat_pool: 原始 NewsItem 列表 (table_rows 在 extra["table_rows"])

    Returns:
        list[WechatArticleItem], 整体 ≤ 30 篇 (Claude prompt 硬约束)
    """
    from .models import WechatArticleItem
    # 1) title → NewsItem 反查表
    title_to_item: dict[str, NewsItem] = {}
    for it in wechat_pool or []:
        if it.title:
            title_to_item[it.title] = it

    items: list[WechatArticleItem] = []
    for art in raw or []:
        title = str(art.get("title", "")).strip()
        if not title:
            continue
        # 2) 反查 table_rows / url
        orig = title_to_item.get(title)
        table_rows: list[list[str]] = []
        url = ""
        title_date = ""
        if orig is not None:
            table_rows = orig.extra.get("table_rows", []) or []
            url = orig.url
            title_date = orig.extra.get("title_date", "")
        # 3) 没匹配上 → 该 article 跳过 (没表格可填)
        if not table_rows:
            log.warning(
                "[wechat] Claude 输出的 article title 在 wechat_pool 反查失败, 跳过: %s",
                title[:60],
            )
            continue
        items.append(WechatArticleItem(
            title=title,
            title_date=str(art.get("title_date", "")).strip() or title_date,
            sector=str(art.get("sector", "")).strip() or "其他",
            keywords=str(art.get("keywords", "")).strip(),
            summary=_truncate(str(art.get("summary", "")).strip(), 80),
            table_rows=table_rows,
            url=url,
            source_platform=str(art.get("source_platform", "")).strip() or "全军武器装备采购信息网-公众号",
        ))
    # 整体 ≤ 30 篇 (Claude prompt 硬约束)
    if len(items) > 30:
        items = items[:30]
    log.info(
        "wechat_articles 组装: Claude 输出 %d 条 → 反查透传 %d 条 (≤30)",
        len(raw or []), len(items),
    )
    return items


def _ngram2_coverage(query: str, target: str) -> float:
    """计算 query 的 2-gram 集合被 target 覆盖的比例 (Jaccard-like 覆盖度)。

    例: query='教学管理系统维保' 切成 {教学, 学管, 管理, 理系, 系统, 统维, 维保}
        target='教学管理系统维保单一来源需求公示' 全部包含 → 覆盖度 1.0
        target='完全无关的字符串' 一个也不含 → 0.0

    用于兜底 SequenceMatcher 阈值过低(短 query 命中长 title 漏掉的情况)。
    """
    if len(query) < 2 or not target:
        return 0.0
    grams = {query[i:i + 2] for i in range(len(query) - 1)}
    if not grams:
        return 0.0
    hit = sum(1 for g in grams if g in target)
    return hit / len(grams)


def _lookup_url(project_name: str, url_lookup: dict[str, str] | None) -> str:
    """用 project_name 在 url_lookup 里反查 URL。

    策略 (按优先级):
      1. exact match (project_name == news title)
      2. case-insensitive match
      3. substring 双向包含 + 长度比 >= 0.7 (避免短 query 命中长 title 而错指)
      4. SequenceMatcher 评分, 取最高且 ratio >= 0.6
      5. 2-gram 覆盖度兜底 (>= 0.7 且 query >= 6 字符) — 处理 Claude 简化标题

    3/4/5 级匹配前先归一化引号/书名号 (「」『』""''《》 等价),
    避免 Claude 把 ASCII '"' 改写成中文 '「」' 后失配。

    0.6.x 改进:
      - substring 双向匹配从 100% 信任收紧到"双向覆盖度 >= 0.7"
      - SequenceMatcher 阈值 0.6
      - 0.6.x+1: 2-gram 覆盖度兜底 (典型场景: Claude 简化 '教学管理系统维保'
        命中 archive '教学管理系统维保单一来源需求公示(2026-JQ07-FWBJ9003)')
    """
    if not url_lookup or not project_name:
        return ""
    # 1) exact
    if project_name in url_lookup:
        return url_lookup[project_name]
    # 2) case-insensitive
    pl = project_name.lower()
    for title, url in url_lookup.items():
        if title.lower() == pl:
            return url
    # 3/4) substring (引号归一化) — 收紧: 双向 substring + 覆盖度 >= 0.7
    pl_norm = _norm_title(project_name).lower()
    if not pl_norm:
        return ""
    from difflib import SequenceMatcher
    best_ratio = 0.0
    best_url = ""
    best_ngram = 0.0
    best_ngram_url = ""
    for title, url in url_lookup.items():
        t_norm = _norm_title(title).lower()
        if not t_norm:
            continue
        # 3) pl_norm 是 t_norm 的子串 (Claude 简化了标题) — 要求 t_norm 不超过 pl_norm 的 3x
        # (允许 title 含项目编号/包号/二次等后缀,query 短到 1/3 仍能命中)
        if pl_norm in t_norm and len(t_norm) <= len(pl_norm) * 3.0:
            return url
        # 4) t_norm 是 pl_norm 的子串 (Claude 扩展了标题) — 要求 pl_norm 不超过 t_norm 的 2x
        if t_norm in pl_norm and len(pl_norm) <= len(t_norm) * 2.0:
            return url
        # 5) 评分兜底: SequenceMatcher ratio, 命中 threshold 0.6
        ratio = SequenceMatcher(None, pl_norm, t_norm).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_url = url
        # 6) 2-gram 覆盖度兜底 (短 query 命中长 title 的场景, SequenceMatcher 偏低)
        # 阈值: query >= 6 字符 且 ngram2 >= 0.6 (要求 query 大部分 2-gram 都在 archive 中)
        if len(pl_norm) >= 6:
            cov = _ngram2_coverage(pl_norm, t_norm)
            if cov > best_ngram:
                best_ngram = cov
                best_ngram_url = url
    if best_ratio >= 0.6:
        return best_url
    if best_ngram >= 0.6:
        return best_ngram_url
    return ""


def _build_competitor_procurement(
    raw: list[dict[str, Any]],
    profile_cfg: list[dict[str, Any]],
) -> list[CompetitorProcurement]:
    """组装 Table 2 数据, 顺序严格 = profile_cfg, 缺失用"近期暂无公开动态"。

    Claude 输出可能漏掉某家 → 用 profile_cfg 兜底, 自动补上。
    """
    out: list[CompetitorProcurement] = []
    raw_by_unit = {str(c.get("unit", "")).strip(): c for c in (raw or [])}
    for cfg in profile_cfg:
        group = str(cfg.get("group", "")).strip()
        unit = str(cfg.get("unit", "")).strip()
        if not unit:
            continue
        c = raw_by_unit.get(unit, {})
        out.append(CompetitorProcurement(
            group=group,
            unit=unit,
            market=str(c.get("market", "")).strip() or "近期暂无公开动态",
            product=str(c.get("product", "")).strip() or "近期暂无公开动态",
            tech=str(c.get("tech", "")).strip() or "近期暂无公开动态",
            sensitive_event=str(c.get("sensitive_event", "")).strip() or "无",
            source_platform=str(c.get("source_platform", "")).strip() or group,
        ))
    return out


def _truncate(text: str, max_len: int) -> str:
    """字符串截断, 加省略号。"""
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


async def process_info(
    today_items: list[NewsItem],
    recent_items: list[NewsItem] | None = None,
    recent_window_days: int = 7,
    *,
    intent_pool: list[NewsItem] | None = None,
    intent_window_days: int = 3,
    purchase_pool: list[NewsItem] | None = None,
    purchase_window_days: int = 3,
    competitor_items: list[NewsItem] | None = None,
    competitor_window_days: int = 14,
    wechat_pool: list[NewsItem] | None = None,
    wechat_window_days: int = 7,
) -> Brief:
    """0.5.x 主路径: 调 Claude 输出信息收集 3 张表的 Brief (0.7.x 扩 Table 4+ 公众号)。

    today_items:    今天抓到的全部 (累积库 today 段, 主要作 fallback)
    recent_items:   近一周 (累积库 recent 段, 仅作 Claude 上下文, 不进表格)
    recent_window_days: 招标周窗口 (默认 7, 配 .env WEEKLY_WINDOW_DAYS, 仅作"近期上下文")
    intent_pool:    0.6.x 新增: Table 0 采购意向候选池 (默认 3 天窗口, 含 today + prev 2 天)
                    None 时 fallback 到 today_items (旧行为)
    intent_window_days: Table 0 意向窗口天数 (默认 3, 配 .env INTENT_WINDOW_DAYS)
    purchase_pool:  0.6.x 新增: Table 1 采购公告候选池 (默认 3 天窗口, 含 today + prev 2 天)
                    None 时 fallback 到 today_items (旧行为, 仅看今天)
    purchase_window_days: Table 1 采购窗口天数 (默认 3, 配 .env PURCHASE_WINDOW_DAYS)
    competitor_items: 近 competitor_window_days 天的竞品动态 (默认 14 天)
    competitor_window_days: 竞品窗口 (默认 14, 配 .env COMPETITOR_WINDOW_DAYS)
    wechat_pool:    0.7.x 新增: 公众号文章候选池 (category=wechat-*)
                    — 喂 Claude 分类 (sector/keywords/summary)
                    — table_rows 从这里透传 (不重新生成)
    wechat_window_days: 公众号窗口 (默认 7, 配 .env WECHAT_WINDOW_DAYS)

    ★ 0.5.x: 喂 Claude 前先预筛, 避免 4000+ 条塞爆 token。
       intent/purchase 池上限 200 each, recent 上下文上限 100, 按"发布时间近 + 关键词"打分。
    """
    recent_items = recent_items or []
    competitor_items = competitor_items or []
    wechat_pool = wechat_pool if wechat_pool is not None else []
    # 0.6.x: intent_pool / purchase_pool fallback
    intent_pool = intent_pool if intent_pool is not None else today_items
    purchase_pool = purchase_pool if purchase_pool is not None else today_items
    profile = load_user_profile()
    competitor_cfg = (
        profile.get("focus", {}).get("客户对手", {}) or {}
    ).get("competitor_procurement", []) or [
        {"group": "中国电子", "unit": "电子15所"},
        {"group": "中国电科", "unit": "电科28所"},
        {"group": "中国科学院", "unit": "空天信息创新研究院"},
    ]

    # ★ 预筛: 避免塞 4000+ 条爆 Claude token 上限 (200K)
    # 1) 先按标题过滤掉"中标公示/结果公示/变更/废标"等用户要求排除的
    today_filtered = _filter_excluded_tenders(today_items)
    recent_filtered = _filter_excluded_tenders(recent_items)
    log.info(
        "Table 0/1 排除过滤: today %d → %d, recent %d → %d (中标/结果/变更/废标)",
        len(today_items), len(today_filtered),
        len(recent_items), len(recent_filtered),
    )
    # 2) 再按分数排序截前 N 条 (爬 token 上限)
    today_titles = {it.title for it in today_filtered if it.title}
    today_pre = _preselect_for_claude(today_filtered, max_n=200, recent_set=None)
    recent_pre = _preselect_for_claude(
        recent_filtered, max_n=100, recent_set=today_titles,
    )

    # 0.6.x ★ Table 0 采购意向: 单独 3 天窗口的候选池
    #  解决"今天意向稀疏导致 Table 0 < 15"的问题
    #  0.6.x ★ 先按 channel/title 筛出"真意向" (3 天 × 1000 ≈ 3000 条 → 几百条意向, 节省 token)
    intent_only = _filter_intent_candidates(intent_pool)
    intent_filtered = _filter_excluded_tenders(intent_only)
    intent_pre = _preselect_for_claude(intent_filtered, max_n=200, recent_set=None)
    log.info(
        "Table 0 意向池(%dd) 真意向筛选+排除+预筛: %d → %d → %d",
        intent_window_days, len(intent_pool), len(intent_only), len(intent_pre),
    )

    # 0.6.x ★ Table 1 采购公告: 单独 purchase_window_days 窗口的候选池 (默认 3 天)
    #  从 purchase_pool 筛出"真采购公告" (channelPagemark=cggg OR 标题关键词)
    purchase_only = _filter_purchase_candidates(purchase_pool)
    purchase_filtered = _filter_excluded_tenders(purchase_only)
    purchase_pre = _preselect_for_claude(purchase_filtered, max_n=200, recent_set=None)
    log.info(
        "Table 1 采购公告池(%dd) 真采购筛选+排除+预筛: %d → %d → %d",
        purchase_window_days, len(purchase_pool), len(purchase_only), len(purchase_pre),
    )

    # 竞品窗口按时间倒序取前 50 条 (竞品通常一天 1-3 条, 14 天不会爆)
    competitor_pre = competitor_items[:50]
    # ★ 竞品中标线索: 从 today+recent (未排除前) 中找"中标/成交"+ 竞品名的条目
    # 给 Claude 写到 Table 2 对应单位的 market 字段
    competitor_wins = _find_competitor_wins(
        today_items + recent_items, competitor_cfg,
    )
    log.info(
        "process_info 预筛: today %d → %d, recent %d → %d, "
        "intent_pool(%dd) %d → %d, "
        "purchase_pool(%dd) %d → %d, "
        "competitor(%dd) %d → %d, 竞品中标线索 %d 条, 公众号(%dd) %d 篇",
        len(today_items), len(today_pre),
        len(recent_items), len(recent_pre),
        intent_window_days, len(intent_pool), len(intent_pre),
        purchase_window_days, len(purchase_pool), len(purchase_pre),
        competitor_window_days, len(competitor_items), len(competitor_pre),
        len(competitor_wins),
        wechat_window_days, len(wechat_pool),
    )

    prompt = _build_user_prompt_info(
        today_pre, recent_pre, recent_window_days,
        intent_items=intent_pre,
        intent_window_days=intent_window_days,
        purchase_items=purchase_pre,
        purchase_window_days=purchase_window_days,
        competitor_items=competitor_pre,
        competitor_window_days=competitor_window_days,
        competitor_wins=competitor_wins,
        wechat_items=wechat_pool,
        wechat_window_days=wechat_window_days,
    )
    data = await _call_claude(prompt)

    # ★ 构建 url_lookup: Claude 输出不携带 URL, 这里用 project_name 反查源 NewsItem 填入
    # 给下游 enrich 阶段访问公告页抽预算/限价用。
    # 0.6.x: 合并 intent_pool (3 天) + today + recent 三池, 反查命中率更高
    url_lookup: dict[str, str] = {}
    for it in list(intent_pool) + list(today_items) + list(recent_items):
        if it.title and it.url and it.title not in url_lookup:
            url_lookup[it.title] = it.url

    intent = _build_intent_tenders(data.get("intent_tenders", []), url_lookup)
    purchase = _build_purchase_tenders(data.get("purchase_tenders", []), url_lookup)
    competitors = _build_competitor_procurement(
        data.get("competitor_procurement", []), competitor_cfg
    )

    # 0.7.x: 公众号文章 — Claude 只分类 (sector/keywords/summary),
    # table_rows 从 wechat_pool 透传 (按 title 反查)
    wechat_articles = _build_wechat_articles(
        data.get("wechat_articles", []), wechat_pool,
    )

    omitted_raw = data.get("omitted_count", {}) or {}
    omitted = OmittedCount(
        intent_omitted=int(omitted_raw.get("intent_omitted", 0) or 0),
        purchase_omitted=int(omitted_raw.get("purchase_omitted", 0) or 0),
    )

    return Brief(
        date=data.get("date") or today_str(),
        week_range="",
        snapshot={},
        intent_tenders=intent,
        purchase_tenders=purchase,
        competitor_procurement=competitors,
        omitted_count=omitted,
        wechat_articles=wechat_articles,
    )


def _filter_excluded_tenders(items: list[NewsItem]) -> list[NewsItem]:
    """排除中标公示/结果公示/变更/废标等"已结束"的招标条目。

    用户要求 Table 0 (采购意向) 和 Table 1 (采购公告) 只保留"待投/待应标"
    的项目, 不放结果公示/废标等已结束的项。

    排除关键词 (_EXCLUDE_TENDER_KEYWORDS):
        中标公示 中标公告 结果公示 成交公示 成交公告
        变更公告 更正公告 废标公告 流标公告 终止公告
        合同公示 合同公告 终止公示
    """
    kept: list[NewsItem] = []
    for it in items:
        title = it.title or ""
        if any(kw in title for kw in _EXCLUDE_TENDER_KEYWORDS):
            continue
        kept.append(it)
    return kept


# 0.6.x: 采购意向筛选关键词 (Table 0 数据源, 节省 token)
_INTENT_TITLE_KEYWORDS = (
    "采购意向", "需求公示", "采购需求", "需求公告", "采购预告",
    "采购计划", "采购意向公开", "采购需求公示",
)


def _filter_intent_candidates(items: list[NewsItem]) -> list[NewsItem]:
    """从累积库 today 段筛出"真采购意向"条目, 喂 Table 0。

    过滤条件:
        1) extra.channelPagemark == "cgyx" (plap 采购意向频道)
        2) summary 前缀含 "采购意向" (plap 采集器把 channelPagemark 翻译成中文塞到 summary 前缀)
        3) 或 标题含 _INTENT_TITLE_KEYWORDS 任一关键词 (兜底)

    不命中 → 过滤掉 (避免塞 Claude token 的全是采购公告/中标公告)。
    """
    kept: list[NewsItem] = []
    for it in items:
        # 非招标类直接放行 (例如竞品动态也算"近期")
        cat = (it.category or "").lower()
        if cat.startswith("competitor-"):
            kept.append(it)
            continue
        # 招标类需要命中意向标识
        ch = (it.extra or {}).get("channelPagemark", "") or ""
        if str(ch).lower() == "cgyx":
            kept.append(it)
            continue
        # summary 前缀是 plap 采集器塞的 channel 翻译名 (例如 "[采购意向 编号 XXX] ...")
        summary = it.summary or ""
        if summary.startswith("[") and "采购意向" in summary[:30]:
            kept.append(it)
            continue
        title = it.title or ""
        if any(kw in title for kw in _INTENT_TITLE_KEYWORDS):
            kept.append(it)
            continue
    return kept


# 0.6.x: 采购公告筛选关键词 (Table 1 数据源, 节省 token)
_PURCHASE_TITLE_KEYWORDS = (
    "采购公告", "公开招标", "招标公告", "竞争性谈判", "询价公告",
    "竞争性磋商", "公开遴选", "采购项目公告", "招标项目",
)


def _filter_purchase_candidates(items: list[NewsItem]) -> list[NewsItem]:
    """从累积库 3 天窗口筛出"真采购公告"条目, 喂 Table 1。

    过滤条件:
        1) extra.channelPagemark == "cggg" (plap 采购公告频道)
        2) summary 前缀含 "采购公告"/"招标公告"
        3) 或 标题含 _PURCHASE_TITLE_KEYWORDS 任一关键词 (兜底)

    与 _filter_intent_candidates 互斥 (前者找"采购意向", 这个找"采购公告")。
    """
    kept: list[NewsItem] = []
    for it in items:
        # 非招标类直接放行
        cat = (it.category or "").lower()
        if cat.startswith("competitor-"):
            continue
        # 招标类需要命中采购公告标识
        ch = (it.extra or {}).get("channelPagemark", "") or ""
        if str(ch).lower() == "cggg":
            kept.append(it)
            continue
        summary = it.summary or ""
        if summary.startswith("[") and ("采购公告" in summary[:30] or "招标公告" in summary[:30]):
            kept.append(it)
            continue
        title = it.title or ""
        if any(kw in title for kw in _PURCHASE_TITLE_KEYWORDS):
            kept.append(it)
            continue
    return kept


def _find_competitor_wins(
    items: list[NewsItem],
    competitor_cfg: list[dict[str, Any]],
) -> list[NewsItem]:
    """从 items (今天 + 周窗口) 中找"中标/成交"且 title 含竞品名的项。

    给 Table 2 用 — 让 Claude 把竞品中标写到对应单位的 market 字段。
    """
    if not items or not competitor_cfg:
        return []
    # 竞品名集合 (group + unit 的简称)
    keys: set[str] = set()
    for c in competitor_cfg:
        u = str(c.get("unit", "")).strip()
        g = str(c.get("group", "")).strip()
        for s in (u, g):
            for piece in s.replace("/", " ").replace("(", " ").replace(")", " ").split():
                if len(piece) >= 2:  # 过滤太短的无意义分词
                    keys.add(piece)
        # 加显式简称
        keys.update(_COMPETITOR_UNIT_KEYS)

    out: list[NewsItem] = []
    for it in items:
        title = it.title or ""
        if not any(kw in title for kw in ("中标", "成交", "结果公示")):
            continue
        if any(k in title for k in keys):
            out.append(it)
    return out


def _preselect_for_claude(
    items: list[NewsItem],
    max_n: int = 200,
    recent_set: set[str] | None = None,
) -> list[NewsItem]:
    """按"发布时间近 + 招标关键词"打分, 截前 max_n 条喂 Claude。

    recent_set: 若提供, 跳过标题在其中的条目 (避免 today/recent 重复)
    """
    if not items:
        return []
    if len(items) <= max_n:
        return items

    now = datetime.now(timezone.utc)
    scored: list[tuple[int, float, NewsItem]] = []
    for it in items:
        if recent_set and it.title in recent_set:
            continue
        s = 0
        if it.published:
            age_h = (now - it.published).total_seconds() / 3600
            if age_h < 24:
                s += 5
            elif age_h < 48:
                s += 3
            elif age_h < 72:
                s += 1
            elif age_h < 168:
                s += 1
        # 招标关键词加分 (复用 _WEEKLY_KEYWORDS)
        for kw in _WEEKLY_KEYWORDS:
            if kw in (it.title or ""):
                s += 3
                break
        # 竞品官网 source 优先保留 (Table 2 数据源)
        if it.category and it.category.startswith("competitor-"):
            s += 2
        ts = it.published.timestamp() if it.published else 0.0
        scored.append((s, ts, it))

    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [it for _, _, it in scored[:max_n]]


# 兼容旧 import 路径
async def process(raw_items: list[NewsItem]) -> Brief:
    """兼容旧调用 (等同 process_today_only)。"""
    return await process_today_only(raw_items)