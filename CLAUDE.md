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

每天 6 次自动采集 **4 家竞品官网** + **军队采购网** + **全军武器装备采购信息网-公众号**,通过 Claude 整理为
3 张模板表的「信息收集 Word」(招标动态·意向 / 招标动态·采购 / 主要竞争对手)
**+ 末尾动态追加 N 个公众号文章块** (Table 4+, 每篇 1 个独立 Table, RSS 原表 1:1 还原),
作为附件通过 163 邮箱发出,同时本地落盘接入审计 Word。

---

## 2. 当前版本 & 状态

| 项 | 值 |
|---|---|
| 版本 | **0.7.x** (公众号 RSS 第 4 模块 + Table 0 C6 "预计采购时间" → "信息发布时间") |
| Python | >= 3.11 |
| 主路径 | `INFO_MODE=info` (默认) → `process_info` → `fill_info_template` → 邮件附件 |
| 回退路径 | `INFO_MODE=classic` → `process_dual` → 邮件正文 (markdown) |
| Claude 模型 | `claude-sonnet-4-6` (经 Claude Code CLI 调用) |
| enrich 模型 | `claude-sonnet-4-6` (Layer 2 LLM 抽取预算/限价, 同 CLI 通道) |
| 邮件通道 | 163 SMTP_SSL (`smtp.163.com:465`), multipart/mixed, 挂 1 个 docx 附件 |
| 模板 | `信息收集.docx` (项目根目录, 横向 A4, 3 张模板表 + 末尾动态追加公众号 Table) |
| 累积库 | `data/archive/items.jsonl` (append-only, 事实库) |
| 接入审计 | `data/audit/access_events.jsonl` + `access_audit_{run_id}.docx` (本地) |

### 2.1 已完成的改造

**0.7.x** (当前):
- [x] **公众号「全军武器装备采购信息网」RSS 接入 (第 4 模块)**
  - 新建 `src/briefing/collectors/wechat_rss.py` (~260 行, 复用 student-v2 v0.7.2 设计)
  - 走 RSS 中转 (wechatrss.waytomaster.com), feedparser 解析, BS4 抽第一个 `<table>`
  - 时间过滤按"标题里的日期" (Q5), 非 RSS pubDate
  - 新增 `WechatArticleItem` 模型 + `Brief.wechat_articles` 字段
  - 新增 `append_wechat_blocks` / `_append_wechat_table`, docx 末尾按"每篇 1 个独立 Table"追加, 标题合并单元格写文章标题
  - Claude prompt 加 # 公众号文章候选 段, 第 5 任务段 ("Table 4+"); Claude **只分类不还原表格** (`table_rows` 从原始 NewsItem 透传)
  - table_rows 预览限 ≤200 字/篇 (防 Claude prompt token 爆)
  - 复用 archive.jsonl, category=`wechat-junheng` 自然入库, 无独立 wechat.json
  - 新增 `_build_wechat_articles()` 按 title 反查原 NewsItem 重接 `table_rows`
  - 新增 env var `WECHAT_WINDOW_DAYS=7` (公众号桶独立窗口, 含今天)
- [x] **Table 0 C6 列名** "预计采购时间" → "信息发布时间" (更准确反映数据语义)
  - 仅改 docx 模板表头; 数据字段 `publish_date` / `expected_purchase_time` 名保留 (向后兼容, 双 fallback 不动)
  - README.md 列宽说明 + models.py 注释同步更新

**0.6.x**:
- [x] **混合 enrich** (Layer 1 正则快/免费 + Layer 2 LLM 兜底, 含 cross-validate)
- [x] **Table 0 / Table 1 候选池改 3 天窗口** (`INTENT_WINDOW_DAYS=3`, `PURCHASE_WINDOW_DAYS=3`)
  防止"今天意向/采购稀疏导致 Word 表格 < 15 行"
- [x] **Word 表格根据内容自动调整** (`tblLayout autofit` + `tblW pct=5000` + `trHeight atLeast`)
- [x] **项目名称做超链接** (蓝色 0563C1 + 下划线, 跳转 plap 公告页)
- [x] **plap 翻页收紧到 50 页** (单次 run 5-7 min, 拿 ~1000 条够 Claude 选 shortlist 200)
- [x] **max_price 填充率优化** (D-11: 17/28 → 28/35)
  - `_lookup_url` substring 双向匹配收紧为 length ratio 3.0x + SequenceMatcher 0.6 兜底
  - enrich regex 扩展同义词: 最高限价/预算限价/最高投标限价/最高响应限价/最高报价限价
- [x] **JSON 嵌套引号容错** (D-12: `_repair_inner_quotes` 改 lookahead 检测合法关闭引号)
- [x] **生成 Word 后空价格诊断 + 自动修复** (D-13: `diagnose_and_repair` 扫 Table 0/1 空 budget/max_price 行, 分类根因 lookup_miss/dead_link/enrich_bug/no_field/ok; **ok 类型自动回写 brief + 重生成 Word**; enrich_bug 类型输出诊断报告供下一轮 regex 升级)

**0.5.x** (基线):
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
| `src/briefing/processor.py` | Claude 调用 + Brief 组装 + 预筛 + URL 反查 + intent/purchase/wechat 候选池 | ~1030 |
| `src/briefing/info_template.py` | 按 `信息收集.docx` 模板填表生成 Word (含超链接 + autofit + 公众号块追加) | ~590 |
| `src/briefing/enrich.py` | 0.6.x 混合 enrich (Layer 1 正则 + Layer 2 LLM + cross-validate) | ~520 |
| `src/briefing/enrich_llm.py` | 0.6.x Layer 2 LLM 兜底 (Claude CLI 调, 4 并发, 60s timeout) | ~263 |
| `src/briefing/archive.py` | jsonl 累积库 (append + load_window/recent) | ~200 |
| `src/briefing/audit.py` | HTTP 接入审计 + Word 报告生成 | ~400 |
| `src/briefing/push/mail.py` | 163 SMTP 发送 + multipart/mixed | ~180 |
| `src/briefing/collectors/plap.py` | 军队采购网 while+total 翻页 (默认 50 页) | ~200 |
| `src/briefing/collectors/website.py` | 4 家竞品官网列表解析 | ~ |
| `src/briefing/collectors/wechat_rss.py` | **0.7.x 新增** 公众号「全军武器装备采购信息网」RSS 采集器 | ~275 |
| `src/briefing/models.py` | Pydantic 数据模型 (含 0.7.x `WechatArticleItem`) | ~165 |
| `src/briefing/config.py` | 配置加载 (env, yaml) | ~100 |
| `src/briefing/renderer.py` | 邮件 markdown/html 渲染 (classic 模式) | ~ |
| `scripts/test_enrich_e2e.py` | 0.6.x enrich 端到端测试 (7 条已知 URL) | ~70 |

### 3.2 配置 & 模板

| 文件 | 作用 |
|---|---|
| `信息收集.docx` | 模板 (项目根目录, 已备份为 `信息收集.v0.bak.docx`) |
| `信息收集.v0.bak.docx` | 模板 v0 备份 |
| `.env` | **机密**: 163 授权码 + Claude API Key, **不要 commit** |
| `config/sources.yaml` | 采集源列表 + plap max_pages 等 |
| `config/user_profile.yaml` | 4 大板块 + 竞品清单 + 屏蔽词 |
| `config/recipients.yaml` | 收件人 + BCC 名单 |
| `prompts/info_collection.md` | Claude prompt (信息收集 3 张表, 0.6.x 加 # 采购意向候选 / # 采购公告候选 段) |
| `prompts/market_brief.md` | Claude prompt (classic 模式, 已弃用主路径) |
| `prompts/enrich_extract.md` | 0.6.x Layer 2 LLM 抽取预算/限价的 prompt (强制 "只输出真实金额") |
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

## 4. 数据流 (info 模式主路径, 0.7.x)

```
collect_all()  →  raw[~1063] (50 页 plap + 4 家竞品官网 + 1 个公众号 RSS)
  ↓ dedupe + filter_blocklist
blocked[~1037]
  ↓
archive.append(blocked)                          ← 全量入库, 公众号条目 category=wechat-junheng
  ↓
从累积库取五桶:
  ├ today_items    = archive.load_today()                          (~400 条, 给"今日条目"段)
  ├ weekly_items   = archive.load_recent(days=7, exclude_today=True)(~6300 条, 给"近期条目"段)
  ├ intent_pool    = archive.load_recent(days=3, exclude_today=False) (~4000 条, 喂 Table 0)
  ├ purchase_pool  = archive.load_recent(days=3, exclude_today=False) (~4000 条, 喂 Table 1)
  ├ competitor_pool= load_recent(days=14)+filter competitor-*  (45 条, 喂 Table 2)
  └ wechat_pool    = load_recent(days=7, exclude_today=False)+filter wechat-*  (~3 条/天, 喂 Table 4+)
  ↓
intent_pool    → _filter_intent_candidates → 281 → _filter_excluded → _preselect(200)
purchase_pool  → _filter_purchase_candidates→1690→ _filter_excluded → _preselect(200)
wechat_pool    → 直接全部送 Claude (≤30 篇)
  ↓
_build_user_prompt_info()                         ← 占位符替换 (7 段: today/recent/intent/purchase/competitor/wins/wechat)
                                                     raw_wechat: 标题 + 标题日期 + 表格预览 ≤200字/篇 (防 token 爆)
  ↓
_call_claude()                                    ← Claude 整理为 3+ 张表 Brief (~270K 字 user prompt)
                                                     wechat_articles: Claude 只分类 (sector/keywords/summary), table_rows 透传自 NewsItem
  ↓
url_lookup 反查填 url                             ← processor._lookup_url (intent_pool + today + recent 三池合并)
_build_wechat_articles()                         ← 0.7.x 按 title 反查原 NewsItem, 重接 table_rows (Claude 输出后)
  ↓
enrich_brief()                                    ← 0.6.x 混合 enrich (只对 plap 招标):
                                                       Layer 1: 正则 (regex 抽取预算/限价, 免费)
                                                       Layer 2: Claude CLI (失败或 >1000万 异常值, 收费, 60s timeout)
                                                       Cross-validate: regex/llm ≥2x 时取小值
                                                       (公众号表不经过 enrich, 价格空白属于正常)
  ↓
fill_info_template()                              ← 按 信息收集.docx 填表:
                                                       3 张模板表: 项目名称 → 超链接, 表格自动调整
                                                       末尾追加: append_wechat_blocks(wechat_articles) → 每篇 1 个独立 Table
                                                                章节大标题 + 标题合并行 + table_rows 1:1 还原
  ↓
audit_to_docx()                                   ← 接入审计 Word (本地, 含 1 条 RSS HTTP 事件)
  ↓
send_brief(include_body=False)                    ← 邮件 multipart/mixed + 信息收集 docx 附件 (含 Table 4+)
```

---

## 5. 关键设计要点

### 5.1 累积库是事实库

- `archive.append(blocked)` **在跨次去重之前**, append 用 **blocked 全量**
- 跨次去重 `get_recent_urls()` 只过滤"今天要发的邮件段"
- `load_window` 用 `max(published, collected_at)` 解决 plap 老 published 影子 today 桶

### 5.2 enrich 策略 (0.6.x 混合模式)

- **Layer 1 正则** (`enrich._extract_*`):
  - 预算: BS4 找 "预算金额（万元）" 表头 table, 累加数据行
  - 限价: `print-content` div 内找 "最高限价", `X,XXX,XXX.XX 元` → 元/10000 = 万, 或 `X.XX 万元`
  - 失败或空 → 标记 miss, 触发 Layer 2
- **Layer 2 LLM** (`enrich_llm.llm_extract_batch`):
  - 触发条件: miss (regex 没抽到) OR suspect (regex 命中 >1000万, 怀疑错)
  - 并发 4 路 Claude CLI, 单次 60s timeout
  - 8K HTML 字符压缩后喂 Claude, prompt 在 `prompts/enrich_extract.md`
- **Cross-validate** (`enrich_brief`):
  - regex / llm 比值 ≥ 2 倍 → 取小值 (防 regex 多算)
- **只填空, 不覆盖**: `_apply_to_intent/purchase` 检查 `if budget and not it.budget`
- **async**: `enrich_brief` 是 coroutine, 在 `_run_async` 内 await
- **并发**: Layer 1 用 8 路 httpx.AsyncClient, Layer 2 用 4 路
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
WEEKLY_WINDOW_DAYS=7        # "近期条目" 上下文窗口 (默认 7 天, 仅给 Claude 看趋势)
COMPETITOR_WINDOW_DAYS=14   # Table 2 竞品窗口 (默认 14)
INTENT_WINDOW_DAYS=3        # 0.6.x: Table 0 采购意向候选窗口 (today + prev 2, 默认 3)
PURCHASE_WINDOW_DAYS=3      # 0.6.x: Table 1 采购公告候选窗口 (today + prev 2, 默认 3)
WECHAT_WINDOW_DAYS=7        # 0.7.x: 公众号文章候选窗口 (含今天, 默认 7)
DEDUP_WINDOW_HOURS=24       # 跨次去重窗口
RECENT_DAYS=7               # 新鲜度过滤 (仅统计)
MAIL_USER=xxx@163.com
MAIL_PASSWORD=授权码        # 不是登录密码!
MAIL_FROM_NAME=七〇六所市场情报组

# enrich 相关 (0.6.x 混合模式)
ENRICH_LLM_FALLBACK=true    # LLM 兜底开关 (false=只用 Layer 1 正则, 节省 token)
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

### 8.9 0.6.x Table 0/1 候选池窗口 (D-9 修复)
- ❌ 0.5.x: Table 0/1 只看今天, 周末/节假日数据稀疏 → Table 0 只有 5 行
- ✅ 0.6.x: 单独 `intent_pool` (3 天) 喂 Table 0, `purchase_pool` (3 天) 喂 Table 1
- 候选筛选: `_filter_intent_candidates` (channelPagemark=cgyx OR 标题含"采购意向/需求公示")
                `_filter_purchase_candidates` (channelPagemark=cggg OR 标题含"采购公告/公开招标")
- 节省 token: 3 天 × 1000 条 → 几百条 → 预筛 200 条喂 Claude

### 8.10 0.6.x 混合 enrich cross-validate (D-10 修复)
- ❌ Layer 1 正则累加错: "950,000" 出现两次 → 95+95=190万 (实际 95万)
- ✅ Layer 2 LLM 抽到正确值, regex/llm 比值 ≥2 → 取小值
- 触发条件: miss (regex 抽空) OR suspect (regex 命中 >1000万)
- prompts/enrich_extract.md 强制 "只输出真实金额, 不要猜测"

### 8.11 0.6.x max_price 填充率优化 (D-11 修复)
- ❌ 11/28 Table 1 行 max_price 为空
- 根因 1: `archive.jsonl` 7/1 之前的 plap URL 已下架 (404), Claude 看不到详情
- 根因 2: `_lookup_url` substring 双向匹配在 ratio 0.56-0.68 也命中, 但 Claude 简化的标题比 archive title 短一半, 容易错指
- 根因 3: enrich regex 只找 "最高限价", 漏掉 "预算限价/最高投标限价" 等同义词
- ✅ 修复 1: `_lookup_url` substring 长度比 ≤ 3.0x + SequenceMatcher ratio ≥ 0.6 兜底 (10/11 命中, 错指率 0%)
- ✅ 修复 2: enrich regex 扩展为 `最高限价|预算限价|最高投标限价|最高响应限价|最高报价限价`
- 结果: max_price 填充率 17/28 (61%) → 28/35 (80%); budget 填充率 0/35 (0%) → 24/35 (69%)

### 8.12 0.6.x JSON 嵌套引号容错 (D-12 修复)
- ❌ Claude 输出 `""三基"考试培训系统..."` 这种内嵌 ASCII 双引号, JSON 解析失败
- 根因: `_repair_inner_quotes` 用"上一个非空字符 in `,:[]}`"判断合法关闭, 但 "date" 后是字母 e, 误判为嵌套
- ✅ 改 lookahead: 关闭引号后**下一个**非空字符是 `: , } ]` 才算合法关闭
- 测试: 200+ 行 Claude 输出中含 3 处嵌套引号, 修复前 100% 失败, 修复后 100% 解析成功

### 8.13 0.6.x 生成 Word 后空价格诊断 + 自动修复 (D-13)
- 需求: Word 生成后扫 Table 0/1 中空 budget/max_price 行, 分类根因, 系统 bug 则自动修复
- ✅ 新增 `src/briefing/diagnose.py` (`diagnose_and_repair` 入口, `_diagnose_one` 单 URL 分类, `_write_diagnosis_md` 报告)
- 根因分类:
  - `lookup_miss` — Claude 输出的 project_name 在 archive 找不到对应 URL
  - `dead_link` — HTTP 404/503 (plap 公告已下架)
  - `enrich_bug` — URL 200, 页面有金额关键词, 但 regex 没抽到
  - `no_field` — URL 200, 页面真没有金额字段 (合规保留空)
  - `network_error` — 网络异常
  - `ok` — URL 200, regex 已抽到, 但 brief 没拿到 (→ **自动回写 brief + 重生成 Word**)
- 诊断报告: `data/info/diagnose_{date}.md` (按根因分组, 每条含 snippet)
- 实测 (2026-07-03): 10 个空价 → 4 ok 自动修复, 5 enrich_bug 报告, 1 lookup_miss 报告
- 已知 enrich_bug 模式 (下次 regex 升级候选):
  - `报价金额：数字（元）` (单一来源采购常见)
  - `预算N万元` 无空格 ("设计费预算3万元")
  - `预算金额(万元)` 表格但 cell 无值 (需求公示)
- ⚠️ 用 stdlib logging (`log = logging.getLogger("briefing.diagnose")`), 必须 `%s`/`%d` 不能 `{}` (否则 TypeError: not all arguments converted)
- ⚠️ diagnose_and_repair 在 `_run_async` 内 await, 不能同步调用

### 8.14 0.7.x 公众号 RSS 接入注意点
- ❌ `WechatRssCollector.collect()` 早期**未接受 `recorder` kwarg**, `collect_all()` 统一传 `recorder=audit` → **TypeError 静默失败**, 整个公众号源 0 条入 archive (smoke test 时未察觉, preview 才暴露)
- ✅ 现已修: `collect(*, recorder=None, **kwargs)` + 把 1 次 RSS HTTP 封装成 `AccessEvent` 走 `recorder.record()`
- ⚠️ RSS HTML 表格偶尔有合并单元格 (`rowspan`/`colspan`), `_extract_table_rows` 简化为按 `<tr>` × `<td>` 拿 (公众号表格基本无合并, 偶尔漏 1-2 个不致命)
- ⚠️ RSS 中转站 (waytomaster.com) 是第三方, 可能挂掉 / 限流 — 挂掉时本模块 0 条, 不影响 plap/竞品
- ⚠️ Claude prompt 里喂的是 `table_preview` (前 3 行 + ≤200 字), **不是完整 table_rows**, 防 token 爆; 完整 rows 在 `_build_wechat_articles()` 按 title 反查 NewsItem 重接
- ⚠️ 公众号表的 budget/max_price 列是空的, **不经过 enrich** (enrich 只对 plap 招标), diagnose.py 不扫公众号行
- ⚠️ `sources.yaml` 里 wechat_rss 源的 `url` 字段 = RSS URL; 默认 `date_from`/`date_to` 为今日 00:00 ~ 23:59 (留空自动), 历史窗口要改 `WECHAT_WINDOW_DAYS` env var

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
- [x] Table 0/1 候选池改 3 天窗口 (D-9 修复, 0.6.x)
- [x] 混合 enrich cross-validate (D-10 修复, 0.6.x)
- [x] Word 表格根据内容自动调整 + 项目名称超链接 (0.6.x)
- [x] 公众号「全军武器装备采购信息网」RSS 接入 (0.7.x 第 4 模块)
- [x] Table 0 C6 "预计采购时间" → "信息发布时间" (0.7.x 列名优化)
- [ ] send_history.json 空问题排查 (目前一直是 [])
- [ ] 模板列宽微调 (Table 2 C5/C6/C7 列宽, 目前可能挤)
- [ ] 公众号 RSS 多源 fallback (waytomaster 挂了时备选 RSS, YAGNI 暂缓)

---

## 12. 变更日志

| 版本 | 日期 | 改动 |
|---|---|---|
| 0.7.x | 2026-07-08 | 公众号「全军武器装备采购信息网」RSS 接入 (第 4 模块: docx 末尾动态追加, 每篇 1 个独立 Table, RSS 原表 1:1 还原; Claude 只分类, table_rows 透传自 NewsItem) + Table 0 C6 列名 "预计采购时间" → "信息发布时间" + 新 env var `WECHAT_WINDOW_DAYS=7` |
| 0.6.x | 2026-07-02 | Table 0/1 候选池改 3 天窗口 (INTENT_WINDOW_DAYS / PURCHASE_WINDOW_DAYS) + 混合 enrich (Layer 1 regex + Layer 2 LLM 兜底 + cross-validate) + Word 表格自适应 + 项目名称超链接 + plap 50 页 |
| 0.5.x | 2026-06-28 | 信息收集 Word 模板化 + enrich 阶段 + 14 天竞品窗口 + Table 0/1 排除过滤 + 竞品中标线索 |
| 0.4.x | 2026-06-25 | 邮件商机日报两段式 (today + weekly) + 跨次去重 |
| 0.1 | 2025-xx-xx | 初始 4 家竞品采集 + Claude 处理 |