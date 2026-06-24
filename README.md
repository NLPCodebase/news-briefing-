# 七〇六所市场商机日报

> 面向**航天二院七〇六所市场情报组**的自动化每日商机内参 —— 每天 08:00 自动采集 4 家直接竞品官网 + 军队采购网公开招标,通过 Claude (`claude-sonnet-4-6`) 整理为 2500 字内、3 段式的"竞品金矿 + 招标商机 + 今日行动"日报,通过 163 邮箱发出。同时落地一份 **接入审计 Word 报告** 到本地,量化爬虫行为合规风险。

---

## 0. 一页速览

| 维度 | 值 |
|---|---|
| 项目名 | `news-briefing` (内部代号) / 七〇六所市场商机日报 |
| 版本 | `0.4.0` · Python `>=3.11` |
| 数据源 | 4 个竞品官网 (电科28所 / 电科15所 / 电科云 / 空天院) + 军队采购网 (plap.mil.cn) |
| AI 模型 | `claude-sonnet-4-6` (支持 API 或 Claude Code CLI 两种通道) |
| 邮件通道 | 163 SMTP (`smtp.163.com:465`, SSL) |
| 邮件主题 | `七〇六所市场商机日报 · YYYY-MM-DD` |
| 报告结构 | **两段式**:`today_*` (今日最新) + `weekly_*` (近一周重要) |
| 累积库 | `data/archive/items.jsonl` (append-only jsonl) |
| 接入审计 | `data/audit/access_events.jsonl` + `data/audit/access_audit_{YYYY-MM-DD}.docx` |
| 调度 | Windows 任务计划 (`NewsBriefingDaily`) · 08:00 / 12:00 / 18:00 |
| 日志 | `logs/briefing.log` (10 MB × 14 份轮转) |

---

## 1. 它做什么 / 不做什么

### 做什么

- **采集** 4 家直接竞品的官网"新闻/动态"栏目 (用 CSS selector 解析列表页)
- **采集** 军队采购网 (plap.mil.cn) 最近 20 页公开采购公告 (约 400 条/天)
- **去重** URL 精确去重 + 标题 Jaccard 0.7 + 跨次 72h 去重 (`sent_history.json`)
- **过滤** 屏蔽娱乐/营销/标题党等无关内容 (`user_profile.yaml` 的 `ignore_keywords`)
- **累积** 每天 collect 后**全量 append** 到 `data/archive/items.jsonl`,按 `(url, title 前 100 字)` 去重
- **生成** 两段式 Brief (今日最新 + 近一周重要),2500 字内
- **渲染** Markdown (本地) + HTML (邮件,七〇六所蓝 `#1f4e79`)
- **发送** 163 SMTP multipart/alternative (text + HTML) 群发单显
- **审计** 每次 collect 记录每条 HTTP 请求 (URL/状态码/耗时/字节),写到 jsonl,并产出 **Word 接入审计报告** (`access_audit_{date}.docx`),含访问统计、趋势对比 (昨日/上周同日)、合规风险评级 (LOW/MEDIUM/HIGH)
- **异常通知** 3 次重试全部失败后,给主收件人发"⚠️ 异常通知"邮件,不静默死掉

### 不做什么 (边界)

- **不涉密** —— 仅整合公开信息
- **不爬敏感内容** —— 不登录、不绕反爬、不采集需要权限的页面
- **不发附件** —— Word 审计报告仅**本地落盘**,邮件只显示一行链接
- **不调用 Claude 的访问审计** —— 仅统计 collect 阶段的 HTTP 请求
- **不自动阻断** —— 风险评级仅展示,不阻止本次 run
- **不输出政治立场** —— 商机日报聚焦商业机会

---

## 2. 流水线

```
┌──────────────────────────────────────────────────────────────────────┐
│  python -m briefing run_once                                          │
└──────────────────────────────────────────────────────────────────────┘
                                  │
                                  ▼
            ① collectors/collect_all (recorder=audit)
               - WebsiteCollector × 4 (电科28/15/云/空天院)
               - PlapCollector × 1 (军队采购网,翻 20 页)
                                  │
            ┌─────────────────────┼─────────────────────┐
            ▼                     ▼                     ▼
       ② utils.dedupe      ③ utils.filter_blocklist   ④ _filter_recent
       (URL 精确 +          (屏蔽娱乐/营销)         (RECENT_DAYS=7)
        Jaccard 0.7)              │                     │
            └─────────┬───────────┘                     │
                      ▼                                 ▼
            ┌──────────────────────────────┐  data/raw_items.json
            │ ⑤ ArchiveStore.append (★)    │   (每次覆盖)
            │   → data/archive/items.jsonl │ ◄──── 累积库
            └──────────┬───────────────────┘
                       │
                       ├─ archive.load_today()
                       └─ archive.load_recent(7, exclude_today=True)
                                  │
                                  ▼
                processor._score_and_filter_weekly
                (近期 + 关键词 + 去重 today) → 截 120 条
                                  │
                                  ▼
            processor.process_dual(today, weekly) ──► Claude (sonnet-4-6)
                                  │       ├ 走 API: anthropic.AsyncAnthropic
                                  │       └ 走 CLI: `claude -p ... --system-prompt-file ...`
                                  ▼
                          _extract_json (容错)
                                  │
                                  ▼
                  Brief(date, week_range, today_*, weekly_*)
                                  │
              ┌───────────────────┼─────────────────────┐
              ▼                   ▼                     ▼
        data/briefs/        AccessAuditRecorder    push/mail.send_brief
        brief_{date}.md     + to_docx() →          (multipart text+HTML
        (本地留档)          access_audit_          → 163 SMTP)
                          {date}.docx
                          (★ 本地,不发邮件)
```

**两段式报告**:第一段 `today_*` 始终渲染 (当日最新);第二段 `weekly_*` 由 `BRIEF_MODE` 控制 (`dual` 默认渲染,`today_only` 回退隐藏)。冷启动第 1 天 `weekly_summary=None` 时显示"本周暂无新增趋势观察"占位符。

**重试与降级**:`pipeline.run_with_retry` 最多 3 次,全部失败后调 `send_error_notice` 给主收件人发"⚠️ 异常通知"邮件,不静默死掉。

---

## 3. 目录结构

```
news-briefing/
├── .env / .env.example          # 真实凭据 / 模板(已 gitignore)
├── pyproject.toml               # setuptools;package-data 含 prompts/schemas/config
├── requirements.txt             # 见 §6 依赖
├── .gitignore                   # 排除 .env、recipients.yaml、data/、logs/
│
├── config/
│   ├── recipients.yaml          # 收件人(TO/CC/BCC),gitignore
│   ├── sources.yaml             # 4 个竞品 + 1 个军队采购网
│   └── user_profile.yaml        # 4 大领域 focus + 屏蔽词
│
├── prompts/
│   └── market_brief.md          # Claude 系统提示词(三段式:竞品+招标+行动)
│
├── schemas/
│   └── market_brief.json        # 商机日报 JSON Schema (Draft-07)
│
├── src/briefing/
│   ├── __main__.py              # CLI 入口 (见 §4)
│   ├── config.py                # .env + YAML 加载,定义 AUDIT_DIR / ARCHIVE_DIR / DATA_DIR / LOGS_DIR
│   ├── models.py                # Pydantic: NewsItem / CompetitorSignal / TenderItem / ActionItem / Brief(8 字段)
│   ├── utils.py                 # dedupe (Jaccard) / filter_blocklist / dump_json / today_str
│   ├── archive.py               # ★ 累积库 ArchiveStore (append / load_window / prune / stats)
│   ├── audit.py                 # ★ 接入审计 AccessAuditRecorder + 风险评级 + Word 报告
│   ├── pipeline.py              # 主流程编排 + 3 次重试 + 异常通知 + archive + audit 集成
│   ├── processor.py             # 调 Claude;含 JSON 容错、启发式修复、两段式 process_dual
│   ├── renderer.py              # Markdown / HTML(Jinja)/ 纯文本 三种渲染,内含 today/weekly/audit 段
│   ├── scheduler.py             # daemon 模式的 APScheduler
│   ├── collectors/
│   │   ├── base.py              # BaseCollector + httpx 异步 GET + 审计 hook
│   │   ├── website.py           # WebsiteCollector (HTML + CSS selector)
│   │   └── plap.py              # PlapCollector (军队采购网 freecms 分页, RSA 加密 + 审计 hook)
│   └── push/
│       └── mail.py              # 163 SMTP_SSL 群发单显 + 异常通知
│
├── data/
│   ├── raw_items.json           # 当次采集的原始条目(每次覆盖)
│   ├── briefs/                  # 历史日报 brief_YYYY-MM-DD.md (每日一份)
│   ├── archive/
│   │   └── items.jsonl          # 累积库 (append-only,jsonl,按 url+title 去重)
│   ├── audit/
│   │   ├── access_events.jsonl  # ★ 接入审计事件流 (append-only)
│   │   └── access_audit_{date}.docx  # ★ Word 审计报告 (本地, 不邮件发送)
│   └── state/sent_history.json  # 跨次去重状态
│
├── logs/
│   ├── briefing.log             # loguru,10MB 轮转 × 14 份
│   └── claude_raw_output.txt    # Claude 输出 JSON 解析失败时落盘,便于调试
│
└── scripts/
    ├── install_schtask.bat      # 注册 Windows 任务计划 (推荐)
    ├── install_schtask.ps1      # 同上的 PowerShell 版
    ├── run_once.bat             # 手动跑一次
    └── preview.bat              # 本地预览 (不发送邮件)
```

---

## 4. CLI 子命令

| 命令 | 作用 | 是否发邮件 |
|---|---|---|
| `python -m briefing run_once` | 完整流水线 (采集→累积库→Claude→发邮件+Word 报告),失败重试 3 次 | ✅ |
| `python -m briefing preview` | 同上但 `push=False`;输出 `data/briefs/brief_{date}.md` + Word 报告 | ❌ |
| `python -m briefing daemon` | 常驻进程,按 `.env` 的 `DAILY_RUN_HOUR:MINUTE` 自醒 | ✅ |
| `python -m briefing collect-only` | 仅采集,按源打印条数统计 (调试用) | ❌ |
| `python -m briefing prune-archive --days N` | 清理累积库 (默认 `ARCHIVE_RETENTION_DAYS=30`) | ❌ |
| `python -m briefing archive-stats` | 查看累积库统计 (总条数/文件大小/按源分布/时间范围) | ❌ |
| `python -m briefing audit-stats` | 查看接入审计 jsonl 统计 (按源/时间范围) | ❌ |
| `python -m briefing prune-audit --days N` | 清理审计 jsonl (默认 `AUDIT_RETENTION_DAYS=30`) | ❌ |

---

## 5. 快速开始 (从零)

### 5.1 安装

```bash
# 1. 克隆项目
git clone <repo-url> news-briefing
cd news-briefing

# 2. 创建虚拟环境并装依赖
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux/macOS
source .venv/bin/activate

pip install -r requirements.txt
pip install -e .          # 让 `python -m briefing` 能找到包
```

### 5.2 配置 `.env`

复制 `.env.example` 为 `.env`,填关键字段:

```ini
# === Claude 通道(二选一) ===
USE_CLAUDE_CLI=true                      # 走 claude CLI (本机已 claude auth login)
ANTHROPIC_API_KEY=                       # 走 API 时填 sk-ant-...
ANTHROPIC_MODEL=claude-sonnet-4-6

# === 163 SMTP ===
MAIL_HOST=smtp.163.com
MAIL_PORT=465
MAIL_USE_SSL=true
MAIL_USER=your-account@163.com
MAIL_PASS=your-16-char-auth-code        # ⚠️ 16 字符授权码,不是登录密码
MAIL_FROM_NAME=七〇六所市场商机日报

# === 调度 ===
DAILY_RUN_HOURS=8                        # 一天多次,逗号分隔;默认 8 点
DAILY_RUN_MINUTE=0
TIMEZONE=Asia/Shanghai
DEDUP_WINDOW_HOURS=72

# === 新鲜度 / 累积库 / 审计 ===
RECENT_DAYS=7
ARCHIVE_RETENTION_DAYS=30
WEEKLY_WINDOW_DAYS=7
BRIEF_MODE=dual                          # dual | today_only
AUDIT_RETENTION_DAYS=30

# === 输出 ===
BRIEF_MAX_WORDS=2500
BRIEF_LANGUAGE=zh-CN
```

**关于 163 授权码**:登录 mail.163.com → 设置 → POP3/SMTP/IMAP → 开启 SMTP 服务 → 生成**授权码** (16 字符,不是登录密码)。填到 `MAIL_PASS`。

### 5.3 配置收件人

复制 `config/recipients.yaml.example`(如有)或新建 `config/recipients.yaml`:

```yaml
recipients:
  - your-account@163.com
cc: []
bcc: []
```

实现细节:**群发单显** —— 把第 1 个收件人写到 `To`,其他人写到 `Bcc`,避免互相看到对方邮箱。

### 5.4 ⚠️ 首次必做:F12 实配每个官网的 selector

`WebsiteCollector` 依赖 CSS selector,占位值通常不准确。**步骤**:

1. 打开 4 个竞品官网的"新闻动态"页 (例如 `http://28.cetc.com.cn/28/319820/319823/index.html`)
2. F12 → 选中一条新闻条目 → 找到对应的 `<ul class="...">` / `<div class="...">` 容器
3. 把 class 改成 `list_selector` (可写多个候选,用逗号分隔,源码 `website.py` 会逐个 `.select` 取第一个命中)
4. 跑 `python -m briefing collect-only` 看每源命中数,调整直到 `>0`
5. **军队采购网** (`plap.mil.cn`) 默认 `max_pages=20, page_param=pageNo`,首次实跑后:
   - 若浏览器地址栏翻页变成 `?page=2` → 改 `page_param: page`
   - 若变成 `index_2.html` 路径式 → 把 `url` 模板改成 `https://www.plap.mil.cn/.../index_{page}.html` 并把 `page_param` 留空

### 5.5 第一次跑

```bash
# Step 1: 只采集,不调 Claude、不发邮件
python -m briefing collect-only
#   预期:5 行,每行 "电科XX所-新闻动态    N 条";N >= 0
#   若 N == 0:看 logs/briefing.log,确认 selector 是否选对;回 sources.yaml 调整

# Step 2: 本地预览(Claude 处理 + Markdown + Word 报告,不发送)
python -m briefing preview
#   预期产出:
#     - data/briefs/brief_{date}.md
#     - data/audit/access_audit_{date}.docx
#     - data/audit/access_events.jsonl 追加 ~24 条事件

# Step 3: 完整跑一遍(真发邮件)
python -m briefing run_once

# Step 4: 注册每日自动执行(管理员 PowerShell)
& ".\scripts\install_schtask.ps1"
```

---

## 6. 依赖

`requirements.txt`:

| 包 | 用途 |
|---|---|
| `httpx>=0.27` | 异步 HTTP 客户端 |
| `beautifulsoup4>=4.12` + `lxml>=5.0` | HTML 解析 (Website / Plap 采集) |
| `pycryptodome>=3.20` | plap.mil.cn RSA 加密头 (`nsssjss`) |
| `anthropic>=0.40` | Claude API 客户端 (走 API 通道时) |
| `apscheduler>=3.10` | daemon 模式调度 |
| `click>=8.1` | CLI |
| `pydantic>=2.6` + `pydantic-settings>=2.2` | 数据模型 + 配置加载 |
| `pyyaml>=6.0` | YAML 配置 |
| `python-dotenv>=1.0` | .env 加载 |
| `jinja2>=3.1` | HTML 邮件模板 |
| `markdown>=3.5` | Markdown → HTML |
| `loguru>=0.7` | 日志 |
| `python-docx>=1.0` | **Word 接入审计报告生成** |

---

## 7. Claude 处理细节

### 7.1 Prompt 模板:`prompts/market_brief.md`

7 个被 `_build_user_prompt_dual` 替换的占位符 (主路径 `BRIEF_MODE=dual`):

| 占位符 | 替换为 |
|---|---|
| `{user_profile}` | `config/user_profile.yaml` 的 `profile` 段 (JSON) |
| `{ignore_keywords}` | `profile.ignore_keywords` 用「、」拼接 |
| `{today_count}` | 第一桶 (今日) 条目数 |
| `{recent_count}` | 第二桶 (近一周) 条目数 (已预筛) |
| `{weekly_window_days}` | `.env` 的 `WEEKLY_WINDOW_DAYS` 值 |
| `{raw_today}` | 今日条目 JSON 数组,`summary` 截到 120 字 |
| `{raw_recent}` | 近一周条目 JSON 数组,已按"近期 + 关键词 + 与 today 相似度"打分预筛到 ≤120 条 |

`BRIEF_MODE=today_only` 时走单段路径 `_build_user_prompt_single`,只用 `{user_profile}` / `{ignore_keywords}` / `{raw_items}` 3 个。

### 7.2 CLI 拆分点

`# 用户偏好` 之前的部分作为 system prompt,之后作为 user prompt (向后兼容:旧 prompt 无此标记时回退到 `# 抓取到的原始条目` 切分)。

### 7.3 JSON 容错

`_extract_json` 按以下顺序容错:
1. 剥离 `` ```json ... ``` `` 围栏
2. 退化:取第一个 `{` 到最后一个 `}` 之间的内容
3. 把中文引号 `“”‘’` 替换成半角
4. 状态机启发式:**字符串值内未转义的 `"`** 替换为 `「」`
5. 仍失败 → 原始输出落到 `logs/claude_raw_output.txt`,然后 raise 让外层重试

### 7.4 商机日报结构 (对应 `schemas/market_brief.json` + Brief Pydantic 模型)

```json
{
  "date": "YYYY-MM-DD",
  "week_range": "YYYY-MM-DD ~ YYYY-MM-DD",
  "snapshot": {
    "total": 460, "latest": "2026-06-24 18:55", "no_date": 12,
    "archive_total": 720, "weekly_window_days": 7,
    "recent_count": 120, "today_count": 60,
    "audit": { /* 见 §9 */ }
  },

  "today_headline": ["…", "…", "…"],
  "today_competitors": [
    {
      "name": "电科28所",
      "signals": [{ "title", "url", "signal_type", "published", "summary" }],
      "gold_mine": "2-3 句商机判断"
    }
  ],
  "today_tenders_by_domain": {
    "计算机":    [TenderItem],
    "大数据":    [TenderItem],
    "网络安全":  [TenderItem],
    "软件测评":  [TenderItem]
  },
  "today_actions": [
    { "action": "具体动作", "priority": "P0|P1|P2", "rationale": "…" }
  ],

  "weekly_summary":  ["…", "…"] | null,
  "weekly_competitors": [CompetitorBlock] | null,
  "weekly_tenders_by_domain": {"计算机": […]} | null,
  "weekly_themes":  ["…"] | null
}
```

**第一段 (`today_*`) 始终渲染**:
- 每个竞品最多 2-3 条信号 + 1 段金矿;无信号则整段省略
- 每个领域最多 5 条招标,按 `match_score` 倒序,只留 ≥6 分
- 行动 3-5 条,分 P0/P1/P2 三档

**第二段 (`weekly_*`) 条件渲染**:`weekly_summary != null` 时渲染 (冷启动第 1 天显示"本周暂无新增趋势观察");`BRIEF_MODE=today_only` 时整段隐藏。

---

## 8. 邮件渲染

- `src/briefing/renderer.py` 暴露 3 个函数:
  - `render_markdown(brief)` → 写 `data/briefs/brief_{date}.md` 同时返回文本
  - `render_html(brief)` → Jinja2 模板,内联 CSS (响应式、最大宽度 760px、七〇六所蓝 `#1f4e79`)
  - `render_text(brief)` → 纯文本兜底
- 邮件用 `multipart/alternative`,text + html 双份
- 主题:`七〇六所市场商机日报 · YYYY-MM-DD`
- 异常通知主题:`⚠️ 七〇六所市场商机日报运行异常 · YYYY-MM-DD`

---

## 9. 接入审计与 Word 报告

### 9.1 为什么需要接入审计

合规风险评估需要量化"本智能体对目标网站做了什么":
- **单次 run 多少 HTTP 请求?** (高频 → 触发反爬)
- **平均耗时 / 字节?** (服务器负载评估)
- **错误率?** (4xx/5xx → 可能已被限速)
- **对比昨日/上周同日:** (爬取量是否异常增长)
- **能否给领导/合规岗一个汇总文档?** (Word 报告)

每次 collect 通过双路 hook (`base._get` + `plap._fetch_page`) 记录每条 HTTP 事件 → jsonl + 风险评级 + Word 报告。

### 9.2 数据流

```
collect_all(recorder=audit)  →  AccessAuditRecorder.events
                                          │
                                          ├─ flush() → data/audit/access_events.jsonl
                                          ├─ stats_by_source()  →  按源聚合
                                          ├─ trend()           →  历史对比 (昨日/上周同日)
                                          └─ risk_rating()     →  合规风险 (LOW/MEDIUM/HIGH)
                                          │
                                          └─ to_docx() → data/audit/access_audit_{date}.docx
                                                  │
                                                  └─ 邮件 meta-bar 加 1 行 "📋 接入审计" 链接
```

### 9.3 `audit.py` API

```python
rec = AccessAuditRecorder(run_id="20260624_083012")
with rec:
    await collect_all(recorder=rec)
# __exit__ 自动 flush 到 data/audit/access_events.jsonl

stats = rec.stats_by_source()         # {source: SourceStats}
total = rec.total_stats()             # 全部合并的 SourceStats
trend = rec.trend(days=7)             # 昨日/上周同日对比
risk  = rec.risk_rating()             # RiskReport(level, score, findings)

from audit import to_docx
to_docx(rec, brief, output=Path, raw_items=[...])  # 生成 Word 报告
```

**关键设计**:
- 协程安全: 单 event loop 串行 append (`asyncio.gather` 串行 await),无需 Lock
- 失败容错: `try/finally flush` + `try/except to_docx` 包成 WARNING,审计崩溃不影响主流程
- 冷启动: `trend()` 在 jsonl < 2 天数据时显示 "首次运行, 无可对比数据"

### 9.4 风险评级规则 (`audit.risk_rating`)

| 规则 | 触发 | 加分 |
|---|---|---|
| 高频 | 任意源 QPS > 1 | +20 |
| 量大 | 任意源日请求 > 100 | +15 |
| 错误率高 | 4xx/5xx 错误率 > 5% | +20 |
| 限速迹象 | 同源连续 ≥3 次 5xx | +10 |
| 服务器异常 | 单请求 > 10s 占比 > 30% | +15 |
| 未带 UA | 4 个 website 源未带 User-Agent | +10 |
| **表现良好奖励** | 全 success + QPS < 0.5 | **-10** |

`level`: < 20 LOW / 20-50 MEDIUM / > 50 HIGH。

### 9.5 Word 报告结构 (`access_audit_{date}.docx`)

| 章节 | 内容 |
|---|---|
| § 1 数据快照 | 日期/源数/请求总数/平均耗时/QPS/风险评级 (单页 11 行表) |
| § 2 本次访问统计 | 按源表格:源/请求数/平均ms/最大ms/平均字节/成功率/QPS/耗时 |
| § 3 趋势对比 | 昨日同时段 + 上周同日 全量 + 按源对比 (7 列 delta 表) |
| § 4 合规风险评级 | 评级徽章 + 命中规则明细 (# + 中文描述) |
| § 5 邮件商机日报全文 | 复用 `render_markdown` 输出 (heading + list) |
| § 6 原始条目摘要 | 按源分组,每源 ≤50 条标题/URL/发布时间 |
| § 7 附录:jsonl 事件流 | 前 50 条事件 (时间/源/状态/ms/字节/错误) |

大小约 30-60 KB,~150 段,6 个表。

### 9.6 邮件 meta-bar 集成

邮件 HTML + Markdown 顶部 meta-bar 追加一行:

```
🕒 生成于 2026-06-24 22:43 · 抓取 399 条原始条目 ...
📋 接入审计: data/audit/access_audit_2026-06-24.docx
   · 请求 24 次 (成功 24 / 错误 0) · 平均 982.9 ms
   · 风险: 🟢 LOW (score=15)
```

**Word 报告仅本地落盘, 不作为邮件附件发送**。审计与简报职责清晰分离。

### 9.7 日常维护

```bash
python -m briefing audit-stats              # 看审计 jsonl 健康度
python -m briefing prune-audit --days 30    # 每月清理
```

### 9.8 容量预估

- 24 请求/run × 365 天 = 8760 条/年 ≈ 250 KB/year
- `prune-audit --days 30` 每月手动跑一次足够
- Word 报告每天 ~50 KB,留存 30 天 = ~1.5 MB

---

## 10. 累积库与两段式报告

### 10.1 为什么需要累积库

竞品官网常常一连几天没新内容;军队采购网翻 20 页只覆盖当天,**昨天掉出窗口的招标立刻消失**。单次 `collect` 拿到的就是"全部",但"今天"和"昨天"是断的。

解法:每天 collect 后**全量 append** 到 `data/archive/items.jsonl`,生成报告时按日期窗口拆桶。

### 10.2 数据流

```
collect_all  →  dedupe + filter  →  ★ ArchiveStore.append  →  data/archive/items.jsonl
                                                                  │
                                                                  ├─ load_today()
                                                                  └─ load_recent(7, exclude_today=True)
                                                                              │
                                                                       _score_and_filter_weekly
                                                                       (近期 + 关键词 + 与 today 相似度)
                                                                       截 120 条
                                                                              │
                                                                  process_dual(today, weekly)
                                                                              │
                                                                  Brief(today_* + weekly_*)
```

### 10.3 `ArchiveStore` API (`src/briefing/archive.py`)

```python
store = ArchiveStore()
n = store.append(items)              # 按 (url, title 前 100 字) 去重, append, 返回新增数
today = store.load_today()            # 今天 published / collected_at 的条目
weekly = store.load_recent(7)         # 过去 7 天但**不是今天** (默认 exclude_today=True)
removed = store.prune(30)             # 删除 30 天前的 (原子重写)
st = store.stats()                    # { total, by_source, earliest_published, latest_published, size_kb }
```

**关键设计**:
- **单文件 jsonl** (`data/archive/items.jsonl`), 避免引入 SQLite
- **进程内 `threading.Lock` + `.tmp` + `os.replace`**, 并发/崩溃下不丢数据
- **`load_recent(exclude_today=True)` 默认排除今天**, 防止 today/weekly 双计
- **无 published 的条目按 `collected_at` 归桶**, 不会永远卡在 today
- **`(url, title 前 100 字)` 联合去重**, 防止同源 (15 所 + 电科云) URL 相同时进两条

### 10.4 两段式报告 (Brief 8 字段)

| 字段 | 何时渲染 | 说明 |
|---|---|---|
| `today_headline` | 始终 | 3-5 句今日要点 |
| `today_competitors` | 始终 | 4 家竞品的当日信号 + 金矿 |
| `today_tenders_by_domain` | 始终 | 4 个领域的当日招标 (每域 ≤5 条 ≥6 分) |
| `today_actions` | 始终 | 3-5 条今日建议行动 (P0/P1/P2) |
| `weekly_summary` | 仅 `BRIEF_MODE=dual` + 累积库非空 | 3-5 句本周趋势观察 |
| `weekly_competitors` | 同上 | 每竞品 1-2 条重要信号 + 一周洞察 |
| `weekly_tenders_by_domain` | 同上 | 每域 ≤3 条最值得跟进的招标 |
| `weekly_themes` | 同上 | 1-3 条主题/模式 |

**冷启动**:第 1 天累积库为空时 `weekly_summary=None`, 渲染层显示"本周暂无新增趋势观察", 不报错。
**回退路径**: `BRIEF_MODE=today_only` 时 4 个 weekly 字段全 None, 整段隐藏。

### 10.5 weekly 段预筛 (`processor._score_and_filter_weekly`)

每条 weekly 候选打分:
- `+5` published 在最近 24h
- `+3` published 在 24-48h
- `+1` published 在 48-72h
- `+3` 标题含关键词 (新签/中标/战略/资质/合作/发布/签约/揭牌/获奖/认证/通过/立项/入围/启动/揭幕)
- `-3` 与 today 任何一条标题 Jaccard > 0.7 (去重 today 已报)

按分数倒序截前 120 条塞给 Claude,避免 460 条塞爆 token。

### 10.6 日常维护

```bash
# 看累积库健康度
python -m briefing archive-stats

# 每月清理一次, 删 30 天前的
python -m briefing prune-archive --days 30

# 应急清理 (机器磁盘告急时)
python -m briefing prune-archive --days 7
```

### 10.7 容量预估

- plap 每天 ~150-400 条 × 30 天 = 4500-12000 条
- 4 家竞品每天 ~5-20 条 × 30 天 = 150-600 条
- 30 天累积库总条数: ~5000-13000 条, jsonl 文件 ~5-15 MB

`prune-archive --days 30` 每月手动跑一次足够;不需要自动 prune。

---

## 11. 配置详解

### 11.1 `config/sources.yaml`(本期只含 5 条源)

```yaml
sources:
  - name: 电科28所-集团要闻
    type: website
    url: http://28.cetc.com.cn/28/319820/319823/index.html
    list_selector: ul.list_mod2 > li
    title_selector: ""
    link_selector: a
    date_selector: ""
    base_url: http://28.cetc.com.cn
    category: competitor-28
    enabled: true

  # ... 电科15所 / 电科云 / 空天院 类似

  - name: 军队采购网-采购公告
    type: plap
    url: https://www.plap.mil.cn/freecms-glht/site/juncai/cggg/index.html
    category: tender
    site_id: 404bb030-5be9-4070-85bd-c94b1473e8de   # 军采子站 UUID
    channel: c5bff13f-21ca-4dac-b158-cb40accd3035  # 频道 UUID
    max_pages: 20         # 累积库每天 append,20 页 × 20 条 ≈ 覆盖当天全量
    page_size: 20
    sleep: 1.5
    enabled: true
```

### 11.2 `config/user_profile.yaml`(4 大领域 focus)

关键字段:
- `focus`:分 4 域 (计算机/大数据/网络安全/软件测评),每域列具体技术方向,作为 Claude 打分权重
- `ignore_keywords`:屏蔽娱乐/营销/标题党等无关内容
- `summary_length`:80-120 字/条
- `sensitivity`:仅公开信息、不涉密、不臆测预算

### 11.3 部署与调度

**Windows 任务计划(推荐)**:

```powershell
& ".\scripts\install_schtask.ps1"
```

任务名 `NewsBriefingDaily`,挂 3 个 trigger (08:00 / 12:00 / 18:00),由 `.env` 的 `DAILY_RUN_HOURS` 决定。

管理命令:

```powershell
Get-ScheduledTask -TaskName 'NewsBriefingDaily' | Format-List
Start-ScheduledTask -TaskName 'NewsBriefingDaily'
Unregister-ScheduledTask -TaskName 'NewsBriefingDaily' -Confirm:$false
```

**常驻 daemon**:

```bash
python -m briefing daemon
```

按 `.env` 的 `DAILY_RUN_HOUR:MINUTE` cron 触发。

---

## 12. 常见维护操作

| 场景 | 操作 |
|---|---|
| **官网改版 selector 失效** | F12 重新选节点, 更新 `sources.yaml` 的 `list_selector` 等字段; `collect-only` 验证 |
| **加新竞品** | 在 `sources.yaml` 加一条 `type: website` 源, 沿用现有 selector 字段; `prompts/market_brief.md` 不需改 (用 source 字段自动归类) |
| **加新招标源** | 沿用 `type: plap` 或新建 collector; `prompts/market_brief.md` 的 source 字段自动归到对应段 |
| **改收件人** | 改 `config/recipients.yaml` |
| **改 focus 领域** | 改 `config/user_profile.yaml`; 同时改 `renderer.py:DOMAIN_ORDER` 与 `prompts/market_brief.md` 的领域清单 |
| **改 prompt** | 改 `prompts/market_brief.md`, 保留 `{user_profile}` `{ignore_keywords}` `{raw_items}` 3 个占位符 |
| **改发件人昵称** | 改 `.env` 的 `MAIL_FROM_NAME` |
| **改发送时间** | 改 `.env` 的 `DAILY_RUN_HOURS` / `DAILY_RUN_MINUTE`, 重新执行 `install_schtask.ps1` |
| **Claude 通道切换** | `.env` 里 `USE_CLAUDE_CLI` 取反 |
| **看历史日报** | `data/briefs/brief_*.md` |
| **看今日原始抓取** | `data/raw_items.json` |
| **看累积库统计** | `python -m briefing archive-stats` |
| **清理累积库** | `python -m briefing prune-archive --days 30` |
| **看接入审计统计** | `python -m briefing audit-stats` |
| **清理审计 jsonl** | `python -m briefing prune-audit --days 30` |
| **看合规 Word 报告** | `data/audit/access_audit_{date}.docx` (本地, 不邮件发送) |
| **排查 Claude 输出** | `logs/claude_raw_output.txt` |

---

## 13. 安全红线

- `.env` 含 163 授权码与 API Key, **绝对不要提交到 Git** (已 gitignore)
- `config/recipients.yaml` 也在 gitignore 内
- **泄露 163 授权码**请立即到 mail.163.com 后台重置
- 本日报 **仅整合公开信息, 绝不含涉密内容**
- 不要把 Windows 任务计划跑在 **睡眠/休眠** 的机器上
- Claude API Key 泄露请到 Anthropic Console 撤销并重发
- 军队采购网站点 ID/频道 UUID 仅是公开站点的查询参数,不含认证信息

---

## 14. 故障排查 Checklist

| 现象 | 排查 |
|---|---|
| 邮件没收到 | 看 `logs/briefing.log` → 是否 SMTP 535 鉴权失败 → `.env` 的 `MAIL_PASS` 是否是 16 字符授权码 |
| 收到 `⚠️ 异常通知` 邮件 | 看日志里的 traceback; `logs/claude_raw_output.txt` 有 Claude 原始输出 (若 JSON 解析失败) |
| 任务计划没触发 | `Get-ScheduledTaskInfo` 看 `LastTaskResult` |
| **采集条数为 0** | `python -m briefing collect-only` 看每源统计 → 90% 是 selector 不对 → F12 重配 `list_selector` (见 §5.4) |
| **plap 翻页失败** | 看日志里实际请求的 URL; 若是 `?page=2` 形式, 把 `page_param: pageNo` 改成 `page` |
| Claude 报 rate limit | 换 `ANTHROPIC_MODEL` 到更大的模型、或临时切 CLI 通道 |
| PowerShell 装任务报 `字符串缺少终止符` | 给 `install_schtask.ps1` 加 UTF-8 BOM |
| 中文乱码 | 确认 `__main__.py` 顶部的 `PYTHONIOENCODING=utf-8` 没被删 |
| Word 报告没生成 | 看 `logs/briefing.log` 里 `Word 审计报告生成失败` 的 traceback; 通常是 `python-docx` 没装 |
| 风险评级显示 HIGH | 看 Word 报告 §4 命中的规则,按规则名定位 (`高频`/`量大`/`错误率高`/...) |

---

## 15. 变更日志

| 版本 | 日期 | 关键改动 |
|---|---|---|
| **0.4.0** | 2026-06-24 | 新增 **接入审计 + Word 报告** (`audit.py`); 每次 collect 记录每条 HTTP 请求, 产出本地 `access_audit_{date}.docx` 含访问统计 / 趋势对比 / 合规风险评级 / 原始条目摘要; 邮件 meta-bar 加审计链接 |
| 0.3.0 | 2026-06-22 | 新增 **累积库 (jsonl) + 两段式报告 (today + weekly)**: 每天 collect 全量 append, 生成报告时按日期窗口拆桶; weekly 段预筛 120 条 |
| 0.2.0 | 2026-06-15 | 改造为「市场商机日报」: 4 家竞品官网 + 1 个军队采购网, 三段式 (竞品+招标+行动), 调度升级为一天 3 次 |
| 0.1.0 | 2026-05-XX | 初始版本 (内部立项) |

---

## 16. 引用

| 资源 | 链接 |
|---|---|
| Claude (Anthropic) | https://www.anthropic.com/ |
| 163 邮箱 SMTP 设置 | https://mail.163.com/ → 设置 → POP3/SMTP/IMAP |
| 军队采购网 | https://www.plap.mil.cn/ |
| python-docx | https://python-docx.readthedocs.io/ |
| loguru | https://loguru.readthedocs.io/ |
| APScheduler | https://apscheduler.readthedocs.io/ |