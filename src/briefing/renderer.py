"""把 Brief 渲染为 Markdown / HTML / 纯文本。

两段式结构:
  1. today_*   (当日最新)    始终渲染
  2. weekly_*  (近一周重要)  仅 weekly_summary 非 None 时渲染 (BRIEF_MODE=today_only 时整段隐藏)
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Template

from .config import BRIEFS_DIR
from .models import Brief

# 4 个领域固定顺序
DOMAIN_ORDER = ["计算机", "大数据", "网络安全", "软件测评"]


# =============================================================================
# Jinja HTML 模板 (主模板 + 两段子模板内联)
# =============================================================================
HTML_TEMPLATE = Template("""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{{ brief.date }} 七〇六所市场商机日报</title>
<style>
  body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
         line-height: 1.6; color: #222; max-width: 760px; margin: 0 auto; padding: 16px;
         background: #fafafa; }
  h1 { color: #1f4e79; border-bottom: 2px solid #1f4e79; padding-bottom: 6px; font-size: 22px; }
  h2 { color: #1f4e79; margin-top: 32px; border-left: 4px solid #1f4e79; padding-left: 10px; font-size: 18px; }
  h2.weekly { border-left-color: #722ed1; color: #722ed1; }
  h3 { color: #2e5c8a; margin-top: 18px; font-size: 15px; }
  h3.weekly { color: #722ed1; }
  .meta-bar { background: #eef2f7; color: #555; font-size: 12px; padding: 8px 12px;
              border-radius: 4px; margin-bottom: 12px; }
  .weekly-meta { background: #f9f0ff; color: #555; font-size: 12px; padding: 8px 12px;
                 border-radius: 4px; margin-bottom: 12px; border-left: 3px solid #722ed1; }
  .tldr { background: #fff8e1; border-left: 4px solid #ffb300; padding: 12px 16px;
          border-radius: 4px; margin: 16px 0; }
  .tldr li { margin: 4px 0; }
  .competitor-card { background: #fff; margin: 12px 0; padding: 12px 16px;
                     border-radius: 4px; box-shadow: 0 1px 3px rgba(0,0,0,.06);
                     border-left: 4px solid #2e5c8a; }
  .competitor-card.weekly { border-left-color: #722ed1; }
  .signal { padding: 6px 0; border-bottom: 1px dashed #eee; }
  .signal:last-child { border-bottom: none; }
  .signal a { color: #1f4e79; text-decoration: none; font-weight: 600; }
  .signal a:hover { text-decoration: underline; }
  .signal-type { display: inline-block; background: #2e5c8a; color: #fff; border-radius: 3px;
                 padding: 1px 6px; font-size: 11px; margin-right: 6px; }
  .signal-date { color: #888; font-size: 12px; margin-left: 6px; }
  .gold-mine { background: #fffbe6; border: 1px solid #ffe58f; padding: 10px 14px;
               border-radius: 4px; margin-top: 10px; font-size: 13px; }
  .gold-mine.weekly { background: #f9f0ff; border-color: #d3adf7; }
  .gold-mine strong { color: #d48806; }
  .gold-mine.weekly strong { color: #722ed1; }
  .tender { background: #fff; margin: 8px 0; padding: 10px 14px; border-radius: 4px;
            box-shadow: 0 1px 3px rgba(0,0,0,.06); border-left: 4px solid #52c41a; }
  .tender a { color: #1f4e79; text-decoration: none; font-weight: 600; }
  .tender-meta { color: #888; font-size: 12px; margin-left: 6px; }
  .score { display: inline-block; background: #52c41a; color: #fff; border-radius: 3px;
           padding: 1px 6px; font-size: 12px; margin-right: 6px; }
  .score-low { background: #faad14; }
  .action { padding: 8px 12px; margin: 6px 0; border-radius: 4px; background: #fff;
            border-left: 4px solid #999; box-shadow: 0 1px 3px rgba(0,0,0,.06); }
  .action.P0 { border-left-color: #f5222d; }
  .action.P1 { border-left-color: #fa8c16; }
  .action.P2 { border-left-color: #52c41a; }
  .prio { display: inline-block; padding: 1px 8px; border-radius: 10px;
          font-size: 11px; font-weight: 600; color: #fff; margin-right: 8px; }
  .prio.P0 { background: #f5222d; }
  .prio.P1 { background: #fa8c16; }
  .prio.P2 { background: #52c41a; }
  .rationale { color: #666; font-size: 12px; margin-top: 2px; }
  .footer { color: #999; font-size: 12px; text-align: center; margin-top: 32px;
            border-top: 1px dashed #ccc; padding-top: 12px; }
  .empty { color: #999; font-style: italic; padding: 8px 12px; }
  .theme { display: inline-block; background: #722ed1; color: #fff; border-radius: 12px;
           padding: 3px 12px; font-size: 12px; margin: 3px 6px 3px 0; }
</style>
</head>
<body>
<h1>七〇六所市场商机日报 · {{ brief.date }}</h1>
{% if brief.week_range %}<div style="color:#888;font-size:12px;margin-top:-4px;margin-bottom:8px">📊 近一周覆盖 {{ brief.week_range }}</div>{% endif %}
{% if snapshot %}
<div class="meta-bar">
  🕒 生成于 {{ now }} · 抓取 {{ snapshot.total }} 条原始条目
  {% if snapshot.archive_total is defined %}· 累积库 {{ snapshot.archive_total }} 条
  {% if snapshot.today_count %}· 今天 {{ snapshot.today_count }} 条
  {% if snapshot.recent_count %}· 近一周预筛 {{ snapshot.recent_count }} 条{% endif %}{% endif %}{% endif %}
  {% if snapshot.latest %} · 最新条目 {{ snapshot.latest }}{% endif %}
</div>
{% if snapshot.audit %}
<div class="meta-bar" style="border-left:3px solid #722ed1">
  📋 <strong>接入审计</strong>: <a href="{{ snapshot.audit.docx }}" style="color:#722ed1">{{ snapshot.audit.docx }}</a>
  · 请求 {{ snapshot.audit.total_requests }} 次 (成功 {{ snapshot.audit.success_count }} / 错误 {{ snapshot.audit.error_count }})
  · 平均 {{ snapshot.audit.avg_duration_ms }} ms
  · 风险: {% if snapshot.audit.risk_level == 'LOW' %}🟢{% elif snapshot.audit.risk_level == 'MEDIUM' %}🟡{% else %}🔴{% endif %} {{ snapshot.audit.risk_level }} (score={{ snapshot.audit.risk_score }})
</div>
{% endif %}
{% endif %}

{# ===== 第一段: 当日最新 ===== #}
<div class="tldr">
  <strong>📌 今日 {{ brief.today_headline|length }} 句话</strong>
  <ul>
  {% for line in brief.today_headline %}<li>{{ line }}</li>{% endfor %}
  </ul>
</div>

<h2>一、当日竞品金矿</h2>
{% if brief.today_competitors %}
{% for comp in brief.today_competitors %}
<div class="competitor-card">
  <h3>{{ comp.name }}</h3>
  {% if comp.signals %}
  {% for sig in comp.signals %}
  <div class="signal">
    {% if sig.signal_type %}<span class="signal-type">{{ sig.signal_type }}</span>{% endif %}
    <a href="{{ sig.url }}">{{ sig.title }}</a>
    {% if sig.published %}<span class="signal-date">· {{ sig.published }}</span>{% endif %}
    <div>{{ sig.summary }}</div>
  </div>
  {% endfor %}
  {% else %}
  <div class="empty">今日未抓取到有价值信号</div>
  {% endif %}
  {% if comp.gold_mine %}
  <div class="gold-mine"><strong>🪙 金矿判断:</strong>{{ comp.gold_mine }}</div>
  {% endif %}
</div>
{% endfor %}
{% else %}
<div class="empty">今日 4 家竞品均无更新</div>
{% endif %}

<h2>二、当日招标商机(按领域)</h2>
{% for d in domain_order %}
{% set items = brief.today_tenders_by_domain.get(d, []) %}
<h3>{{ d }} <span style="color:#888;font-weight:normal;font-size:12px">({{ items|length }} 条)</span></h3>
{% if items %}
{% for it in items %}
<div class="tender">
  <span class="score {% if it.match_score < 7 %}score-low{% endif %}">{{ it.match_score }}</span>
  <a href="{{ it.url }}">{{ it.title }}</a>
  {% if it.budget %}<span class="tender-meta">· 预算 {{ it.budget }}</span>{% endif %}
  {% if it.deadline %}<span class="tender-meta">· 截止 {{ it.deadline }}</span>{% endif %}
  {% if it.buyer %}<span class="tender-meta">· {{ it.buyer }}</span>{% endif %}
  {% if it.summary %}<div style="margin-top:4px;font-size:13px">{{ it.summary }}</div>{% endif %}
</div>
{% endfor %}
{% else %}
<div class="empty">本领域今日无 ≥6 分商机</div>
{% endif %}
{% endfor %}

<h2>三、今日建议行动</h2>
{% if brief.today_actions %}
{% for a in brief.today_actions %}
<div class="action {{ a.priority }}">
  <span class="prio {{ a.priority }}">{{ a.priority }}</span>{{ a.action }}
  {% if a.rationale %}<div class="rationale">{{ a.rationale }}</div>{% endif %}
</div>
{% endfor %}
{% else %}
<div class="empty">今日无可执行建议</div>
{% endif %}

{# ===== 第二段: 近一周重要 (可选) ===== #}
{% if brief.weekly_summary %}
<h2 class="weekly">📊 近一周重要 · {{ brief.week_range }}</h2>
<div class="weekly-meta">
  📦 数据基础: 累积库 {{ snapshot.archive_total or '?' }} 条 · 预筛后 {{ snapshot.recent_count }} 条重要候选
  {% if snapshot.weekly_window_days %}· 覆盖近 {{ snapshot.weekly_window_days }} 天{% endif %}
</div>

<h3 class="weekly">本周要点</h3>
<ul>
{% for s in brief.weekly_summary %}<li>{{ s }}</li>{% endfor %}
</ul>

{% if brief.weekly_competitors %}
<h3 class="weekly">竞品一周动态</h3>
{% for comp in brief.weekly_competitors %}
<div class="competitor-card weekly">
  <h3>{{ comp.name }}</h3>
  {% if comp.signals %}
  {% for sig in comp.signals %}
  <div class="signal">
    {% if sig.signal_type %}<span class="signal-type">{{ sig.signal_type }}</span>{% endif %}
    <a href="{{ sig.url }}">{{ sig.title }}</a>
    {% if sig.published %}<span class="signal-date">· {{ sig.published }}</span>{% endif %}
    <div>{{ sig.summary }}</div>
  </div>
  {% endfor %}
  {% endif %}
  {% if comp.gold_mine %}
  <div class="gold-mine weekly"><strong>🪙 一周洞察:</strong>{{ comp.gold_mine }}</div>
  {% endif %}
</div>
{% endfor %}
{% endif %}

{% if brief.weekly_tenders_by_domain %}
<h3 class="weekly">一周重要招标(按领域)</h3>
{% for d in domain_order %}
{% set items = brief.weekly_tenders_by_domain.get(d, []) %}
{% if items %}
<h4 style="margin-top:14px;color:#722ed1;font-size:13px">{{ d }} ({{ items|length }} 条)</h4>
{% for it in items %}
<div class="tender" style="border-left-color:#722ed1">
  <span class="score {% if it.match_score < 7 %}score-low{% endif %}">{{ it.match_score }}</span>
  <a href="{{ it.url }}">{{ it.title }}</a>
  {% if it.budget %}<span class="tender-meta">· 预算 {{ it.budget }}</span>{% endif %}
  {% if it.deadline %}<span class="tender-meta">· 截止 {{ it.deadline }}</span>{% endif %}
  {% if it.buyer %}<span class="tender-meta">· {{ it.buyer }}</span>{% endif %}
  {% if it.summary %}<div style="margin-top:4px;font-size:13px">{{ it.summary }}</div>{% endif %}
</div>
{% endfor %}
{% endif %}
{% endfor %}
{% endif %}

{% if brief.weekly_themes %}
<h3 class="weekly">主题/趋势</h3>
<div>
{% for t in brief.weekly_themes %}<span class="theme">{{ t }}</span>{% endfor %}
</div>
{% endif %}
{% else %}
<div class="empty" style="margin-top:24px">📊 近一周重要: 本周暂无新增趋势观察(累积库为空或数据不足)</div>
{% endif %}

<div class="footer">
  仅整合公开信息,仅供决策参考 · 七〇六所市场情报组 · 发送于 {{ now }}
</div>
</body>
</html>
""")


# =============================================================================
# Markdown 渲染
# =============================================================================
def render_markdown(brief: Brief, snapshot: dict | None = None) -> str:
    lines: list[str] = [f"# 七〇六所市场商机日报 · {brief.date}", ""]
    if brief.week_range:
        lines.append(f"> 📊 近一周覆盖 **{brief.week_range}**")
        lines.append("")
    if snapshot is not None:
        latest = snapshot.get("latest") or "未知"
        total = snapshot.get("total", 0)
        no_date = snapshot.get("no_date", 0)
        archive_total = snapshot.get("archive_total")
        today_count = snapshot.get("today_count")
        recent_count = snapshot.get("recent_count")
        generated = datetime.now().strftime("%Y-%m-%d %H:%M")
        meta = (
            f"> 🕒 生成于 {generated} · 抓取 {total} 条原始条目 · 最新条目 {latest}"
            + (f" · 其中 {no_date} 条无时间戳" if no_date else "")
        )
        if archive_total is not None:
            meta += f" · 累积库 {archive_total} 条"
        if today_count:
            meta += f" · 今天 {today_count} 条"
        if recent_count:
            meta += f" · 近一周预筛 {recent_count} 条"
        lines.append(meta)

        # ★ 接入审计 (Word 报告链接)
        audit = snapshot.get("audit")
        if audit:
            risk_emoji = {"LOW": "🟢", "MEDIUM": "🟡", "HIGH": "🔴"}.get(audit.get("risk_level", ""), "⚪")
            lines.append(
                f"> 📋 **接入审计**: [{audit.get('docx', '-')}]({audit.get('docx', '-')})"
                f" · 请求 {audit.get('total_requests', 0)} 次"
                f" (成功 {audit.get('success_count', 0)} / 错误 {audit.get('error_count', 0)})"
                f" · 平均 {audit.get('avg_duration_ms', 0)} ms"
                f" · 风险: {risk_emoji} {audit.get('risk_level', '?')} "
                f"(score={audit.get('risk_score', 0)})"
            )
        lines.append("")

    # ===== 第一段: 当日最新 =====
    if brief.today_headline:
        lines.append(f"## 📌 今日 {len(brief.today_headline)} 句话")
        for s in brief.today_headline:
            lines.append(f"- {s}")
        lines.append("")

    lines.append("## 一、当日竞品金矿")
    lines.append("")
    if brief.today_competitors:
        for comp in brief.today_competitors:
            lines.append(f"### {comp.name}")
            lines.append("")
            if comp.signals:
                for sig in comp.signals:
                    meta_bits = []
                    if sig.signal_type:
                        meta_bits.append(f"`{sig.signal_type}`")
                    if sig.published:
                        meta_bits.append(sig.published)
                    meta = " · ".join(meta_bits)
                    meta_str = f" · {meta}" if meta else ""
                    lines.append(f"- **[{sig.title}]({sig.url})**{meta_str}")
                    lines.append(f"  {sig.summary}")
                lines.append("")
            if comp.gold_mine:
                lines.append(f"  > 🪙 **金矿判断:** {comp.gold_mine}")
                lines.append("")
    else:
        lines.append("> 今日 4 家竞品均无更新")
        lines.append("")

    lines.append("## 二、当日招标商机(按领域)")
    lines.append("")
    for d in DOMAIN_ORDER:
        items = brief.today_tenders_by_domain.get(d, [])
        lines.append(f"### {d}({len(items)} 条)")
        lines.append("")
        if items:
            for it in items:
                meta_bits = []
                if it.budget:
                    meta_bits.append(f"预算 {it.budget}")
                if it.deadline:
                    meta_bits.append(f"截止 {it.deadline}")
                if it.buyer:
                    meta_bits.append(it.buyer)
                meta = " · ".join(meta_bits)
                meta_str = f" · {meta}" if meta else ""
                lines.append(f"- **[{it.match_score}] [{it.title}]({it.url})**{meta_str}")
                if it.summary:
                    lines.append(f"  {it.summary}")
            lines.append("")
        else:
            lines.append("> 本领域今日无 ≥6 分商机")
            lines.append("")

    lines.append("## 三、今日建议行动")
    lines.append("")
    if brief.today_actions:
        for a in brief.today_actions:
            lines.append(f"- **[{a.priority}]** {a.action}")
            if a.rationale:
                lines.append(f"  > {a.rationale}")
        lines.append("")
    else:
        lines.append("> 今日无可执行建议")
        lines.append("")

    # ===== 第二段: 近一周重要 =====
    if brief.weekly_summary:
        lines.append("---")
        lines.append("")
        lines.append(f"## 📊 近一周重要 · {brief.week_range}")
        lines.append("")

        lines.append("### 本周要点")
        for s in brief.weekly_summary:
            lines.append(f"- {s}")
        lines.append("")

        if brief.weekly_competitors:
            lines.append("### 竞品一周动态")
            for comp in brief.weekly_competitors:
                if not comp.signals:
                    continue
                lines.append(f"#### {comp.name}")
                for sig in comp.signals:
                    meta_bits = []
                    if sig.signal_type:
                        meta_bits.append(f"`{sig.signal_type}`")
                    if sig.published:
                        meta_bits.append(sig.published)
                    meta = " · ".join(meta_bits)
                    meta_str = f" · {meta}" if meta else ""
                    lines.append(f"- **[{sig.title}]({sig.url})**{meta_str}")
                    lines.append(f"  {sig.summary}")
                if comp.gold_mine:
                    lines.append(f"  > 🪙 **一周洞察:** {comp.gold_mine}")
                lines.append("")

        if brief.weekly_tenders_by_domain:
            lines.append("### 一周重要招标(按领域)")
            for d in DOMAIN_ORDER:
                items = brief.weekly_tenders_by_domain.get(d, [])
                if not items:
                    continue
                lines.append(f"#### {d}({len(items)} 条)")
                for it in items:
                    meta_bits = []
                    if it.budget:
                        meta_bits.append(f"预算 {it.budget}")
                    if it.deadline:
                        meta_bits.append(f"截止 {it.deadline}")
                    if it.buyer:
                        meta_bits.append(it.buyer)
                    meta = " · ".join(meta_bits)
                    meta_str = f" · {meta}" if meta else ""
                    lines.append(f"- **[{it.match_score}] [{it.title}]({it.url})**{meta_str}")
                    if it.summary:
                        lines.append(f"  {it.summary}")
                lines.append("")

        if brief.weekly_themes:
            lines.append("### 主题/趋势")
            for t in brief.weekly_themes:
                lines.append(f"- {t}")
            lines.append("")
    else:
        lines.append("---")
        lines.append("")
        lines.append("> 📊 近一周重要: 本周暂无新增趋势观察(累积库为空或数据不足)")
        lines.append("")

    lines.append("---")
    lines.append("*仅整合公开信息,仅供决策参考 · 七〇六所市场情报组*")
    lines.append("")

    text = "\n".join(lines)
    path = BRIEFS_DIR / f"brief_{brief.date}.md"
    path.write_text(text, encoding="utf-8")
    return text


# =============================================================================
# HTML / 纯文本渲染
# =============================================================================
def render_html(brief: Brief, snapshot: dict | None = None) -> str:
    return HTML_TEMPLATE.render(
        brief=brief,
        snapshot=snapshot,
        now=datetime.now().strftime("%Y-%m-%d %H:%M"),
        domain_order=DOMAIN_ORDER,
    )


def render_text(brief: Brief) -> str:
    """纯文本兜底(防止收件人客户端不支持 HTML)。"""
    lines: list[str] = [
        f"七〇六所市场商机日报 · {brief.date}",
        "=" * 40,
        "",
    ]
    if brief.week_range:
        lines.append(f"📊 近一周覆盖 {brief.week_range}")
        lines.append("")

    # ===== 第一段 =====
    if brief.today_headline:
        lines.append("【今日要闻】")
        for s in brief.today_headline:
            lines.append(f"  - {s}")
        lines.append("")

    if brief.today_competitors:
        lines.append("【一、当日竞品金矿】")
        for comp in brief.today_competitors:
            lines.append(f"  ▸ {comp.name}")
            for sig in comp.signals:
                lines.append(f"    · [{sig.signal_type or '信号'}] {sig.title}")
                lines.append(f"      {sig.url}")
                lines.append(f"      {sig.summary}")
            if comp.gold_mine:
                lines.append(f"    🪙 {comp.gold_mine}")
            lines.append("")

    lines.append("【二、当日招标商机(按领域)】")
    for d in DOMAIN_ORDER:
        items = brief.today_tenders_by_domain.get(d, [])
        lines.append(f"  ▸ {d}({len(items)} 条)")
        for it in items:
            meta = []
            if it.budget:
                meta.append(f"预算 {it.budget}")
            if it.deadline:
                meta.append(f"截止 {it.deadline}")
            meta_str = " · ".join(meta)
            lines.append(f"    · [{it.match_score}] {it.title}  {meta_str}")
            lines.append(f"      {it.url}")
            if it.summary:
                lines.append(f"      {it.summary}")
        lines.append("")

    if brief.today_actions:
        lines.append("【三、今日建议行动】")
        for a in brief.today_actions:
            lines.append(f"  [{a.priority}] {a.action}")
            if a.rationale:
                lines.append(f"    → {a.rationale}")
        lines.append("")

    # ===== 第二段 =====
    if brief.weekly_summary:
        lines.append("=" * 40)
        lines.append(f"📊 近一周重要 · {brief.week_range}")
        lines.append("")
        lines.append("【本周要点】")
        for s in brief.weekly_summary:
            lines.append(f"  - {s}")
        lines.append("")

        if brief.weekly_competitors:
            lines.append("【竞品一周动态】")
            for comp in brief.weekly_competitors:
                if not comp.signals:
                    continue
                lines.append(f"  ▸ {comp.name}")
                for sig in comp.signals:
                    lines.append(f"    · [{sig.signal_type or '信号'}] {sig.title}")
                    lines.append(f"      {sig.url}")
                if comp.gold_mine:
                    lines.append(f"    🪙 {comp.gold_mine}")
                lines.append("")

        if brief.weekly_tenders_by_domain:
            lines.append("【一周重要招标(按领域)】")
            for d in DOMAIN_ORDER:
                items = brief.weekly_tenders_by_domain.get(d, [])
                if not items:
                    continue
                lines.append(f"  ▸ {d}({len(items)} 条)")
                for it in items:
                    lines.append(f"    · [{it.match_score}] {it.title}")
                    lines.append(f"      {it.url}")
                lines.append("")

        if brief.weekly_themes:
            lines.append("【主题/趋势】")
            for t in brief.weekly_themes:
                lines.append(f"  - {t}")
            lines.append("")

    return "\n".join(lines)