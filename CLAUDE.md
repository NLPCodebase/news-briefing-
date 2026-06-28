# 七〇六所市场商机日报 — 工程状态 & 操作指南

> 面向**航天二院七〇六所市场情报组**的自动化商机日报。
> 本文档是**项目状态总览**,下次进入项目时先读这份。

---

## 0. 30 秒极速上手

```bash
# 调试/验证 (不发邮件, 只跑 pipeline + 生成 Word)
python -m briefing preview

# 正式推送 (跑完整流水线 + 邮件)
python -m briefing run-once

# 单次跑通 + 邮件 (典型用法)
INFO_MODE=info DEDUP_WINDOW_HOURS=0 python -m briefing run-once
```

---

## 1. 项目一句话

每天 6 次自动采集 **4 家竞品官网** + **军队采购网**,通过 Claude 整理为
3 张表的「信息收集 Word」(招标动态·意向 / 招标动态·采购 / 主要竞争对手),
作为附件通过 163 邮箱发出,同时本地落盘接入审计 Word。

---

## 2. 当前版本 & 状态

| 项 | 值 |
|---|---|
| 版本 | **0.5.x** (信息收集 Word 模板化) |
| Python | >= 3.11 |
| 主路径 | `INFO_MODE=info` (默认) → `process_info` → `fill_info_template` → 邮件附件 |
| 回退路径 | `INFO_MODE=classic` → `process_dual` → 邮件正文 (markdown) |
| Claude 模型 | `claude-sonnet-4-6` (经 Claude Code CLI 调用) |
| 邮件通道 | 163 SMTP_SSL (`smtp.163.com:465`), multipart/mixed, 挂 1 个 docx 附件 |
| 模板 | `信息收集.docx` (项目根目录, 横向 A4, 3 张表) |
| 累积库 | `data/archive/items.jsonl` (append-only, 事实库) |
| 接入审计 | `data/audit/access_events.jsonl` + `access_audit_{run_id}.docx` (本地) |

### 2.1 已完成的改造 (0.5.x)

- [x] **信息收集 Word 模板化** (`info_template.py` + `prompts/info_collection.md`)
- [x] **3 张表 schema** (Table 0 意向 / Table 1 采购 / Table 2 竞争对手)
- [x] **横向 A4 + 列宽重分配** + 跨页表头重复 (`w:tblHeader`)
- [x] **邮件 multipart/mixed + MIMEApplication 附件**
- [x] **邮件正文 = "见附件。"** (一行情景, info 模式)
- [x] **plap while+total 翻页** (D-1 全量不漏, `max_pages=200` 兜底)
- [x] **累积库 append 在跨次去重之前** (D-2 全量入库)
- [x] **load_window 用 max(published, collected_at)** 解决 today 桶为空
- [x] **prompts/data 占位符** (`{raw_today}` `{raw_recent}`)
- [x] **URL 反查填入 brief** (`_lookup_url` 3 级匹配: exact → ci → substring)
- [x] **enrich 阶段**: 访问 plap 公告页抽预算/最高限价, 填空不覆盖
- [x] **enrich async** (`enrich_brief` 是 coroutine)
- [x] **Table 0/1 排除过滤** (中标/结果/变更/废标)
- [x] **Table 2 竞品窗口 14 天** (独立于 weekly_window_days=7)
- [x] **竞品中标线索 dump** (给 Claude 写到对应单位的 market 字段)

---

## 3. 关键文件清单

### 3.1 核心代码

| 文件 | 作用 | 行数 |
|---|---|---|
| `src/briefing/pipeline.py` | 主流程编排 (collect → archive → process → enrich → Word → 邮件) | ~370 |
| `src/briefing/processor.py` | Claude 调用 + Brief 组装 + 预筛 + URL 反查 | ~870 |
| `src/briefing/info_template.py` | 按 `信息收集.docx` 模板填表生成 Word | ~310 |
| `src/briefing/enrich.py` | 访问 plap URL 抽预算/最高限价 | ~290 |
| `src/briefing/archive.py` | jsonl 累积库 (append + load_window/recent) | ~200 |
| `src/briefing/audit.py` | HTTP 接入审计 + Word 报告生成 | ~400 |
| `src/briefing/push/mail.py` | 163 SMTP 发送 + multipart/mixed | ~180 |
| `src/briefing/collectors/plap.py` | 军队采购网 while+total 翻页 | ~200 |
| `src/briefing/collectors/website.py` | 4 家竞品官网列表解析 | ~ |
| `src/briefing/models.py` | Pydantic 数据模型 | ~150 |
| `src/briefing/config.py` | 配置加载 (env, yaml) | ~100 |
| `src/briefing/renderer.py` | 邮件 markdown/html 渲染 (classic 模式) | ~ |

### 3.2 配置 & 模板

| 文件 | 作用 |
|---|---|
| `信息收集.docx` | 模板 (项目根目录, 已备份为 `信息收集.v0.bak.docx`) |
| `信息收集.v0.bak.docx` | 模板 v0 备份 |
| `.env` | **机密**: 163 授权码 + Claude API Key, **不要 commit** |
| `config/sources.yaml` | 采集源列表 + plap max_pages 等 |
| `config/user_profile.yaml` | 4 大板块 + 竞品清单 + 屏蔽词 |
| `config/recipients.yaml` | 收件人 + BCC 名单 |
| `prompts/info_collection.md` | Claude prompt (信息收集 3 张表) |
| `prompts/market_brief.md` | Claude prompt (classic 模式, 已弃用主路径) |
| `schemas/info_collection.json` | Draft-07 JSON Schema |

### 3.3 数据 & 日志

| 文件 | 作用 |
|---|---|
| `data/archive/items.jsonl` | 累积库 (append-only jsonl) |
| `data/audit/access_events.jsonl` | 接入审计事件 (HTTP 请求) |
| `data/audit/access_audit_{run_id}.docx` | 接入审计 Word 报告 (本地) |
| `data/info/info_collection_{date}.docx` | 信息收集 Word (邮件附件) |
| `data/briefs/brief_{date}.md` | 简报 markdown 备份 |
| `data/raw_items.json` | 本次 collect 原始条目 (覆盖) |
| `data/state/sent_history.json` | 跨次去重状态 (24h 窗口) |
| `logs/briefing.log` | 主日志 (10 MB × 14 份轮转) |
| `logs/_schtask_run.log` | 任务计划执行日志 |

---

## 4. 数据流 (info 模式主路径)

```
collect_all()  →  raw[~4000]
  ↓ dedupe + filter_blocklist
blocked[~3993]
  ↓
archive.append(blocked)             ← 全量入库, 不做 recent 过滤
  ↓ archive.load_today() / load_recent(7d)
today_items[~2583] + weekly_items[~1432]
  ↓
_preselect_for_claude(200, 100)      ← 避免爆 Claude token
  ↓
_filter_excluded_tenders()            ← 排除 中标/结果/变更/废标
  ↓
[单独] archive.load_recent(14d) → 过滤 category=competitor-*
competitor_items[45]                 ← 竞品 14 天独立窗口
  ↓
[单独] _find_competitor_wins()       ← 竞品中标线索
  ↓
_build_user_prompt_info()            ← 占位符替换 (今天 + 周 + 竞品 + 中标)
  ↓
_call_claude()                       ← Claude 整理为 3 张表 Brief
  ↓
url_lookup 反查填 url                ← processor._lookup_url
  ↓
enrich_brief()                       ← 访问 plap URL 抽预算/最高限价
  ↓
fill_info_template()                 ← 按 信息收集.docx 填表
  ↓
audit_to_docx()                      ← 接入审计 Word (本地)
  ↓
send_brief(include_body=False)       ← 邮件 multipart/mixed + 信息收集 docx 附件
```

---

## 5. 关键设计要点

### 5.1 累积库是事实库

- `archive.append(blocked)` **在跨次去重之前**, append 用 **blocked 全量**
- 跨次去重 `get_recent_urls()` 只过滤"今天要发的邮件段"
- `load_window` 用 `max(published, collected_at)` 解决 plap 老 published 影子 today 桶

### 5.2 enrich 策略

- **只填空, 不覆盖**: `_apply_to_intent/purchase` 检查 `if budget and not it.budget`
- **async**: `enrich_brief` 是 coroutine, 在 `_run_async` 内 await
- **并发**: 8 路 httpx.AsyncClient (semaphore)
- **失败处理**: 单 URL 失败返回空字符串, 不影响下游

### 5.3 预算/限价抽取规则 (enrich._extract_*)

**预算金额 (万元)**
- BS4 找含"预算金额（万元）"表头的 `<table>`
- 累加所有数据行的预算值
- 格式化: `¥XX.XX万`

**最高限价 (元/万元)**
- 在 `print-content` div 范围内找"最高限价"
- 优先: `X,XXX,XXX.XX 元` → 元/10000 = 万
- fallback: `X.XX 万元` 直接用

**返回空字符串**:
- URL 抓取失败
- 页面解析失败
- 真的没有这两个字段 (符合用户"真的没说才保持为空")

### 5.4 Table 0/1 排除词 (processor._EXCLUDE_TENDER_KEYWORDS)

```
中标公示  中标公告  结果公示  成交公示  成交公告
中选公示  中选公告  成交结果
变更公告  更正公告  废标公告  流标公告  终止公告
合同公示  合同公告  终止公示
```

### 5.5 表格行数策略

- Table 0 (意向): ≤ 100 条, 按 budget 降序 + 发布时间近
- Table 1 (采购): ≤ 100 条, 按 max_price 降序 + 发布时间近
- Table 2 (竞品): 严格 = `competitor_procurement` 配置条数 (默认 3)

---

## 6. 配置项 (.env)

```bash
INFO_MODE=info              # info (默认) | classic
BRIEF_MODE=dual             # 仅 classic 模式生效: dual | today_only
WEEKLY_WINDOW_DAYS=7        # Table 0/1 招标周窗口
COMPETITOR_WINDOW_DAYS=14   # Table 2 竞品窗口 (默认 14)
DEDUP_WINDOW_HOURS=24       # 跨次去重窗口
RECENT_DAYS=7               # 新鲜度过滤 (仅统计)
MAIL_USER=xxx@163.com
MAIL_PASSWORD=授权码        # 不是登录密码!
MAIL_FROM_NAME=七〇六所市场情报组
```

---

## 7. 安全红线

| 项 | 红线 |
|---|---|
| `.env` | 163 授权码 + Claude API Key, **绝对不 commit** (已 gitignore) |
| `config/recipients.yaml` | 收件人含内部邮箱, **gitignore** |
| 信息收集 Word | 含"敏感事件"列, **不发任何内部未公开内容** |
| 涉密 | 本系统**仅整合公开信息, 绝不含涉密内容** |

**泄露处理**:
- 163 授权码泄露 → 立即到 mail.163.com 后台重置
- Claude API Key 泄露 → 到 Anthropic Console 撤销并重发

---

## 8. 注意事项 & 踩过的坑

### 8.1 plap 翻页 (D-1 修复)
- ❌ 老版本硬截断 `max_pages=20` → 只能拿到 ~400 条
- ✅ while + total 驱动, 服务端返回空立即 break, `max_pages=200` 兜底
- 服务器有时返回 `total` 缓慢翻页 → 单次 run 可能要 5-10 分钟

### 8.2 today 桶为空 (D-2 修复)
- ❌ 老版本 `published or collected_at` → plap 老 published 影子今天
- ✅ `max(published, collected_at)` → 取最新时间

### 8.3 prompt 占位符缺失
- ❌ 早期 `info_collection.md` 没 `{raw_today}` `{raw_recent}`, Claude 收到 4606 字空 prompt
- ✅ 加占位符后, user prompt 110K 字 (200 条今天 + 100 条周内)

### 8.4 loguru vs standard logging
- `log = logging.getLogger("...")` 用标准 logging, **必须 `%` 格式化**
- `logger.info(...)` (loguru) 用 `{}` 格式化
- 混用会 `TypeError: not all arguments converted`

### 8.5 asyncio.run() 不能嵌套
- pipeline 在 async 上下文 (`_run_async`)
- enrich 早期用 `asyncio.run()` → `RuntimeError`
- ✅ enrich 改成 async, pipeline 直接 `await enrich_brief(brief)`

### 8.6 enrich URL 找不到
- IntentTenderItem/PurchaseTenderItem 模型**原本没有 url 字段**
- Claude 输出也不带 URL
- ✅ 模型加 `url: str = ""`, processor 用 `_lookup_url` 通过 project_name 反查 today/recent NewsItem

### 8.7 数据时间戳
- 竞品官网列表页 HTML 不带 published, 用 collected_at 兜底
- plap 公告 page 发布后 published 是真的发布时间
- `load_window(date.today(), date.today())` 按 `max(published, collected_at)` 归桶

### 8.8 邮件 502 Bad Gateway
- `28.cetc.com.cn` 偶发 502, 不影响主流程 (try/except 已包)
- 完整错误堆栈在 logs/briefing.log

---

## 9. 常见操作命令

```bash
# 跑一次 (完整流水线 + 邮件推送)
python -m briefing run-once

# 跑一次但不推送 (只生成 Word)
python -m briefing preview

# 单独跑采集 (不发邮件不生成 Word)
python -m briefing collect-only

# 测试邮件连通性
python -m briefing test-mail

# 清理累积库 (保留最近 N 天)
python -m briefing prune-archive --retention-days 30

# 重置跨次去重状态
python -m briefing reset-dedup
```

---

## 10. 调试技巧

```bash
# 看 brief JSON (Claude 输出)
cat data/raw_items.json | python -m json.tool | head -50

# 看累积库条数
wc -l data/archive/items.jsonl

# 按 source 统计累积库
python -c "
from src.briefing.archive import ArchiveStore
from collections import Counter
arc = ArchiveStore()
c = Counter(it.source for it in arc._iter_items())
for k, v in c.most_common():
    print(f'{v:>6} {k}')
"

# 单 URL enrich 测试
python -c "
from src.briefing.enrich import enrich_one
b, p = enrich_one('https://www.plap.mil.cn/.../xxx.html')
print('budget:', b)
print('max_price:', p)
"

# 看完整 log
tail -100 logs/briefing.log
```

---

## 11. 待办 (后续可优化)

- [ ] 接入审计风险评分加入"竞品关键词命中率"维度
- [ ] enrich 增加缓存层 (同 URL 不重复访问, 7 天内)
- [ ] Table 2 竞品中标反查: 改为从公告 summary (description) 里匹配, 而不是 title
- [ ] classic 模式回退测试 (INFO_MODE=classic 验证 process_dual 仍可用)
- [ ] README 更新 (0.5.x 信息收集 Word 主路径, 替换旧的两段式)
- [ ] send_history.json 空问题排查 (目前一直是 [])
- [ ] 模板列宽微调 (Table 2 C5/C6/C7 列宽, 目前可能挤)

---

## 12. 变更日志

| 版本 | 日期 | 改动 |
|---|---|---|
| 0.5.x | 2026-06-28 | 信息收集 Word 模板化 + enrich 阶段 + 14 天竞品窗口 + Table 0/1 排除过滤 + 竞品中标线索 |
| 0.4.x | 2026-06-25 | 邮件商机日报两段式 (today + weekly) + 跨次去重 |
| 0.1 | 2025-xx-xx | 初始 4 家竞品采集 + Claude 处理 |