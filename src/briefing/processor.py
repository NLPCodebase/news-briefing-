"""调用 Claude 处理原始条目,输出结构化市场商机日报 JSON。

入口:
    process_today_only(raw_items)   单段(只 today),回退路径
    process_dual(today, weekly)     两段(today + weekly),主路径

复用既有基础设施:
  - _extract_json / _repair_inner_quotes  容错中文嵌套引号
  - _call_anthropic / _call_claude_cli     两路 Claude 调用
  - prompts/market_brief.md                prompt 模板 (两段输入)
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
    CompetitorSignal,
    NewsItem,
    TenderItem,
)
from .utils import _norm, _shingles, jaccard, today_str

log = logging.getLogger("briefing.processor")

PROMPTS_DIR_NAME = "prompts"
PROMPT_FILE = "market_brief.md"

DOMAINS = ["计算机", "大数据", "网络安全", "软件测评"]

# weekly 段挑选时给"近期/重要信号"加分的关键词
_WEEKLY_KEYWORDS = (
    "新签", "中标", "战略", "资质", "合作", "发布", "签约", "揭牌", "获奖",
    "认证", "通过", "立项", "入围", "启动", "揭幕",
)
_WEEKLY_MAX_N = 120
_WEEKLY_TODAY_JACCARD = 0.7    # 与 today 标题相似度超过此阈值的降权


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
    out: list[str] = []
    in_string = False
    escape = False
    for ch in text:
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
                tail = "".join(out).rstrip()
                m = re.search(r"(\S)\s*$", tail)
                if m and m.group(1) not in ",:[]}":
                    out.append("「" if out.count('"') % 2 == 0 else "」")
                else:
                    in_string = False
                    out.append(ch)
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
    weekly_blocks: list[CompetitorBlock] | None,
    weekly_tenders: dict[str, list[TenderItem]] | None,
    today_urls: set[str],
) -> None:
    """post-process: 从 weekly 段里过滤掉 url 在 today_urls 里的条目 (就地修改)。

    不信任 Claude, 重复 URL 不会出现在同一份简报里。
    """
    if weekly_blocks:
        for block in weekly_blocks:
            block.signals = [s for s in block.signals if s.url and s.url not in today_urls]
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

    # weekly 段 (可选)
    weekly_summary = _clean_list(data.get("weekly_summary"))
    weekly_competitors = _build_competitors(data.get("weekly_competitors", [])) or None
    weekly_tenders = _build_tenders(data.get("weekly_tenders_by_domain", {}))
    if not any(weekly_tenders.values()):
        weekly_tenders = None
    weekly_themes = _clean_list(data.get("weekly_themes"))

    # 冷启动: weekly_* 全 None 时 weekly_summary 也置 None
    if weekly_competitors is None and weekly_tenders is None and not weekly_themes:
        weekly_summary = None
        weekly_themes = None

    # post-process: weekly url 去重 today url
    today_urls = _collect_today_urls(today)
    _drop_weekly_dupes(weekly_competitors, weekly_tenders, today_urls)

    # week_range
    from datetime import date, timedelta
    end_d = date.today() - timedelta(days=1)
    start_d = end_d - timedelta(days=weekly_window_days - 1)
    week_range = f"{start_d.isoformat()} ~ {end_d.isoformat()}"

    brief = today.model_copy(deep=True)
    brief.week_range = week_range
    brief.weekly_summary = weekly_summary
    brief.weekly_competitors = weekly_competitors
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


# 兼容旧 import 路径
async def process(raw_items: list[NewsItem]) -> Brief:
    """兼容旧调用 (等同 process_today_only)。"""
    return await process_today_only(raw_items)