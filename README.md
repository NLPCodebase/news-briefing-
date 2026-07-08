# 七〇六所市场信息收集日报

> 面向**航天二院七〇六所市场情报组**的自动化每日商机内参 —— 每天 6 次自动采集 4 家直接竞品官网 + 军队采购网公开招标,通过 Claude (`claude-sonnet-4-6`) 整理为 3 张表的「信息收集 Word」(招标动态·意向 / 招标动态·采购 / 主要竞争对手),作为附件通过 163 邮箱发出。同时落地一份 **接入审计 Word 报告** 到本地,量化爬虫行为合规风险。

---

## 0. 一页速览

| 维度 | 值 |
|---|---|
| 项目名 | `news-briefing` (内部代号) / 七〇六所市场信息收集日报 |
| 版本 | `0.6.0` · Python `>=3.11` |
| 数据源 | 4 个竞品官网 (电科28所 / 电科15所 / 电科云 / 空天院) + 军队采购网 (plap.mil.cn, 50 页 ≈ 1000 条) |
| AI 模型 | `claude-sonnet-4-6` (支持 API 或 Claude Code CLI 两种通道) |
| 信息窗口 | Table 0 采购意向 / Table 1 采购公告 = **3 天滚动窗口** (today + prev 2) |
| 邮件通道 | 163 SMTP (`smtp.163.com:465`, SSL) · multipart/mixed · 挂 1 个 docx 附件 |
| 邮件主题 | `七〇六所市场商机日报 · YYYY-MM-DD` |
| 报告模板 | `信息收集.docx` (项目根目录,横向 A4,3 张表,自适应列宽 + 项目名称超链接) |
| 报告结构 | **3 张表**:Table 0 招标动态·意向 + Table 1 招标动态·采购 + Table 2 主要竞争对手 |
| 累积库 | `data/archive/items.jsonl` (append-only jsonl,**全量入库,不漏**) |
| 信息收集 Word | `data/info/info_collection_{date}.docx` (邮件附件) |
| 接入审计 | `data/audit/access_events.jsonl` + `data/audit/access_audit_{run_id}.docx` (本地) |
| 调度 | Windows 任务计划 (`NewsBriefingDaily`) · 每天 **6 次**:08:00 / 10:00 / 12:00 / 14:00 / 16:00 / 18:00 |
| 日志 | `logs/briefing.log` (10 MB × 14 份轮转) |

---

## 1. 它做什么 / 不做什么

### 做什么

- **采集** 4 家直接竞品的官网"新闻/动态"栏目 (用 CSS selector 解析列表页)
- **采集** 军队采购网 (plap.mil.cn) 公开采购公告,**while+total 驱动翻页,逐页覆盖至服务端 `total` 字段**(硬上限 `max_pages=200`)
- **去重** URL 精确去重 + 标题 Jaccard 0.7 + 跨次 72h 去重 (`sent_history.json`),**跨次去重只过滤邮件段,不影响累积库入库**
- **过滤** 屏蔽娱乐/营销/标题党等无关内容 (`user_profile.yaml` 的 `ignore_keywords`)
- **累积** 每天 collect 后**全量 append** 到 `data/archive/items.jsonl`,按 `(url, title 前 100 字)` 去重 — **累积库 = 事实库,不漏任何条目**
- **整理** Claude (`claude-sonnet-4-6`) 输出 3 张表 schema 的 Brief:
  - `intent_tenders[]` —— Table 0 招标动态·意向公告
  - `purchase_tenders[]` —— Table 1 招标动态·采购公告
  - `competitor_procurement[]` —— Table 2 主要竞争对手
- **填表** 按 `信息收集.docx` 模板生成横向 A4 Word (列宽重分配 + 跨页表头重复)
- **发送** 163 SMTP multipart/mixed 群发单显,**挂 1 个 docx 附件**(信息收集 Word)
- **审计** 每次 collect 记录每条 HTTP 请求 → jsonl + 风险评级 + Word 报告 `access_audit_{run_id}.docx`(**仅本地,不发邮件**)
- **异常通知** 3 次重试全部失败后,给主收件人发"⚠️ 异常通知"邮件,不静默死掉

### 不做什么 (边界)

- **不涉密** —— 仅整合公开信息
- **不爬敏感内容** —— 不登录、不绕反爬、不采集需要权限的页面
- **不发审计附件** —— Word 审计报告仅**本地落盘**,邮件**只挂信息收集 Word**
- **不调用 Claude 的访问审计** —— 仅统计 collect 阶段的 HTTP 请求
- **不自动阻断** —— 风险评级仅展示,不阻止本次 run
- **不输出政治立场** —— 信息收集聚焦商业机会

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
               - PlapCollector × 1 (军队采购网,while+total 翻页)
                                  │
            ┌─────────────────────┼─────────────────────┐
            ▼                     ▼                     ▼
       ② utils.dedupe      ③ utils.filter_blocklist   ④ _filter_recent
       (URL 精确 +          (屏蔽娱乐/营销)         (RECENT_DAYS=7)
        Jaccard 0.7)              │                     │
            └─────────┬───────────┘                     │
                      ▼                                 ▼
            ┌──────────────────────────────┐  data/raw_items.json
            │ ⑤ ★ ArchiveStore.append       │   (每次覆盖)
            │   → data/archive/items.jsonl  │ ◄──── 累积库 (全量,不漏)
            │   ★ 在跨次去重之前             │
            └──────────┬───────────────────┘
                       │
                       ├─ archive.load_today()
                       └─ archive.load_recent(7, exclude_today=True)
                                  │
                                  ▼
            ⑥ 跨次去重(只过滤邮件段,累积库不受影响)
               filtered = [it for it in today if it.url not in sent_urls]
                                  │
                                  ▼
            ⑦ processor.process_info(today, weekly, profile.competitor_procurement)
                                  │
                                  │       ├ 走 API: anthropic.AsyncAnthropic
                                  │       └ 走 CLI: `claude -p ... --system-prompt-file ...`
                                  ▼
                          _extract_json (容错)
                                  │
                                  ▼
                  Brief(intent_tenders, purchase_tenders, competitor_procurement, omitted_count)
                                  │
              ┌───────────────────┼─────────────────────┐
              ▼                   ▼                     ▼
        info_template.       AccessAuditRecorder    push/mail.send_brief
        fill_info_template() + to_docx() →          (multipart/mixed
        → data/info/         access_audit_          text+HTML+docx
        info_collection_      {run_id}.docx          附件 → 163 SMTP)
        {date}.docx           (★ 本地,不发邮件)
        (★ 邮件附件)
```

**模板路径**:项目根 `信息收集.docx` (原始模板,git 跟踪),运行时不修改原文件,只读 + 复制行 XML 节点 + 写新 docx。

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
├── 信息收集.docx                 # ★ 0.5.x: Word 模板(横向 A4, 3 张表)
├── 信息收集.v0.bak.docx          # ★ 模板备份(运行前 cp, 防止列宽调整破坏模板)
│
├── config/
│   ├── recipients.yaml          # 收件人(TO/CC/BCC),gitignore
│   ├── sources.yaml             # 4 个竞品 + 1 个军队采购网
│   └── user_profile.yaml        # 4 大领域 focus + 屏蔽词 + competitor_procurement 配置
│
├── prompts/
│   ├── market_brief.md          # 旧 prompt (classic 回退模式,INFO_MODE=classic)
│   └── info_collection.md       # ★ 0.5.x: 主 prompt (3 张表 schema)
│
├── schemas/
│   ├── market_brief.json        # 旧 schema (classic 回退模式)
│   └── info_collection.json     # ★ 0.5.x: 新 JSON Schema (Draft-07)
│
├── src/briefing/
│   ├── __main__.py              # CLI 入口 (见 §4)
│   ├── config.py                # .env + YAML 加载,定义 AUDIT_DIR / ARCHIVE_DIR / INFO_DIR / DATA_DIR / LOGS_DIR
│   ├── models.py                # Pydantic: NewsItem + 4 类信号 + Brief(8+4 字段)
│   ├── utils.py                 # dedupe (Jaccard) / filter_blocklist / dump_json / today_str
│   ├── archive.py               # ★ 累积库 ArchiveStore (append / load_window / prune / stats)
│   ├── audit.py                 # ★ 接入审计 AccessAuditRecorder + 风险评级 + Word 报告
│   ├── pipeline.py              # 主流程编排 + 3 次重试 + 异常通知 + archive + audit + info_collection 集成
│   ├── processor.py             # 调 Claude;含 JSON 容错、process_today_only / process_dual / process_info
│   ├── renderer.py              # Markdown / HTML(Jinja)/ 纯文本 三种渲染 (本地留档用)
│   ├── info_template.py         # ★ 0.5.x: 信息收集 Word 填表 (横向 A4 + 列宽 + tblHeader + deepcopy 行)
│   ├── scheduler.py             # daemon 模式的 APScheduler
│   ├── collectors/
│   │   ├── base.py              # BaseCollector + httpx 异步 GET + 审计 hook
│   │   ├── website.py           # WebsiteCollector (HTML + CSS selector)
│   │   └── plap.py              # PlapCollector (军队采购网 freecms 分页, while+total 驱动 + RSA 加密)
│   └── push/
│       └── mail.py              # ★ 0.5.x: 163 SMTP_SSL multipart/mixed 群发单显 + 附件 + 异常通知
│
├── data/
│   ├── raw_items.json           # 当次采集的原始条目(每次覆盖)
│   ├── briefs/                  # 历史日报 brief_YYYY-MM-DD.md (本地留档)
│   ├── info/                    # ★ 0.5.x: 信息收集 Word 输出目录
│   │   └── info_collection_{date}.docx
│   ├── archive/
│   │   └── items.jsonl          # 累积库 (append-only,jsonl,按 url+title 去重,**全量不漏**)
│   ├── audit/
│   │   ├── access_events.jsonl  # ★ 接入审计事件流 (append-only)
│   │   └── access_audit_{run_id}.docx  # ★ Word 审计报告 (本地, 不邮件发送)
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
DAILY_RUN_HOURS=8,10,12,14,16,18         # 一天 6 次,每 2 小时一次(默认)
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
#   plap 命中条数应该接近 server `total` 字段(0.5.x 起 while+total 驱动翻页,不再硬截断)

# Step 2: 本地预览(Claude 处理 + 信息收集 Word + 审计 Word,不发送)
python -m briefing preview
#   预期产出:
#     - data/info/info_collection_{date}.docx   ← 信息收集 Word (3 张表)
#     - data/audit/access_audit_{run_id}.docx    ← 接入审计 Word (本地)
#     - data/audit/access_events.jsonl 追加 ~24 条事件
#     - data/archive/items.jsonl 追加今天全量条目 (累积库)

# Step 3: 完整跑一遍(真发邮件 + 挂附件)
python -m briefing run_once
#   预期:163 SMTP 成功投递 1 个 info_collection_{date}.docx 附件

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

### 7.1 Prompt 模板:`prompts/info_collection.md` (0.5.x 主路径)

8 个被 `_build_user_prompt_info` 替换的占位符:

| 占位符 | 替换为 |
|---|---|
| `{user_profile}` | `config/user_profile.yaml` 的 `profile` 段 (JSON) |
| `{ignore_keywords}` | `profile.ignore_keywords` 用「、」拼接 |
| `{competitor_list}` | `profile.focus.客户对手.competitor_procurement` 编号化的清单 (例: `1. 中国电子 / 电子15所\n2. ...`),Claude 必须按此顺序输出 Table 2 |
| `{today_count}` | 第一桶 (今日) 条目数 |
| `{recent_count}` | 第二桶 (近一周) 条目数 (仅作 Claude 上下文, 不进 Word 表格) |
| `{recent_window_days}` | `.env` 的 `WEEKLY_WINDOW_DAYS` 值 |
| `{raw_today}` | 今日条目 JSON 数组,`summary` 截到 120 字 |
| `{raw_recent}` | 近一周条目 JSON 数组 |

`INFO_MODE=classic` 时走 classic 路径 `_build_user_prompt_dual`,使用旧 prompt (`prompts/market_brief.md`)。

### 7.2 CLI 拆分点

`# 用户偏好` 之前的部分作为 system prompt,之后作为 user prompt (向后兼容:旧 prompt 无此标记时回退到 `# 抓取到的原始条目` 切分)。

### 7.3 JSON 容错

`_extract_json` 按以下顺序容错:
1. 剥离 `` ```json ... ``` `` 围栏
2. 退化:取第一个 `{` 到最后一个 `}` 之间的内容
3. 把中文引号 `“”‘’` 替换成半角
4. 状态机启发式:**字符串值内未转义的 `"`** 替换为 `「」`
5. 仍失败 → 原始输出落到 `logs/claude_raw_output.txt`,然后 raise 让外层重试

### 7.4 信息收集 3 张表结构 (对应 `schemas/info_collection.json` + Brief Pydantic 模型)

```json
{
  "date": "YYYY-MM-DD",

  "intent_tenders": [             // Table 0 招标动态·意向公告 (硬上限 100 条)
    {
      "sector": "数据与信息系统",     // 板块: 数据与信息系统 / 网络安全 / 软件测评 / 计算机
      "keywords": "大数据、数据中台",
      "project_name": "项目名称原文",
      "requirement": "≤100字需求概括",
      "budget": "¥120万",             // 预算金额原文
      "publish_date": "2026-06-27",
      "source_platform": "军采网-采购意向"
    }
  ],

  "purchase_tenders": [           // Table 1 招标动态·采购公告 (硬上限 100 条)
    {
      "sector": "网络安全",
      "keywords": "等保测评",
      "project_name": "...",
      "summary": "≤100字项目概况",
      "max_price": "¥80万",           // 最高限价原文
      "source_platform": "军采网-采购公告",
      "remark": ""                    // 备注,默认空字符串
    }
  ],

  "competitor_procurement": [     // Table 2 主要竞争对手 (按 profile 配置行数,默认 3)
    {
      "group": "中国电子",
      "unit": "电子15所",
      "market": "近期中标 XX 项目 ¥XXX 万",
      "product": "发布 XX 平台",
      "tech": "突破 XX 技术",
      "sensitive_event": "无",        // 查军采网-监督管理,未命中则"无"
      "source_platform": "电子15所官网+军采网"
    }
  ],

  "omitted_count": {              // 被 100 条硬上限截掉的计数
    "intent_omitted": 0,
    "purchase_omitted": 0
  }
}
```

**字段硬约束 (Prompt 顶部明确):**
- `intent_tenders` / `purchase_tenders` 各自 ≤ 100 条;**凡是命中 4 大板块关键词的全部输出,不主观筛掉**;超量按"预算/最高限价降序 + 时间近"截前 100,被截条数记入 `omitted_count`
- `requirement` / `summary` 字段严格 ≤ 100 字 (Processor 后处理 `_truncate(..., 100)` 兜底强截断)
- `competitor_procurement` 顺序必须与 `{competitor_list}` 一一对应 (Processor 用 `profile_cfg` 兜底补齐,缺失用「近期暂无公开动态」)
- 没信息字段填 `""` (空字符串),**禁止臆测** (与 user_profile.sensitivity 一致)

---

## 8. 邮件渲染

### 8.1 邮件结构 (0.5.x: multipart/mixed + 1 个 docx 附件)

`src/briefing/push/mail.py` 的 `_build_message` 构造:

```
MIMEMultipart("mixed")           ← 根容器 (支持附件)
├── MIMEMultipart("alternative") ← 子容器 (text + html)
│   ├── MIMEText(text, "plain")
│   └── MIMEText(html,  "html")
└── MIMEApplication(docx_bytes)   ← ★ 0.5.x: 信息收集 Word 附件
    └── Content-Disposition: attachment; filename="info_collection_{date}.docx"
```

### 8.2 `send_brief(brief, attachment_path=None)`

- **info 模式** (`INFO_MODE=info`,默认):`attachment_path=info_docx_path` → 邮件挂 1 个 docx 附件
- **classic 模式** (`INFO_MODE=classic`):`attachment_path=None` → 无附件 (回退到旧邮件商机日报)
- 主题:`七〇六所市场商机日报 · YYYY-MM-DD`
- 异常通知 (`send_error_notice`) 始终走 `multipart/alternative`,不挂附件

### 8.3 `renderer.py` (本地留档用,不入邮件)

- `render_markdown(brief)` → 写 `data/briefs/brief_{date}.md` 同时返回文本
- `render_html(brief)` → Jinja2 模板,内联 CSS (响应式、最大宽度 760px、七〇六所蓝 `#1f4e79`)
- `render_text(brief)` → 纯文本兜底

注:0.5.x 起邮件**核心交付物是 docx 附件**,Markdown/HTML 仅作邮件正文占位(给收件人快速浏览)+ 本地留档。Word 是「源数据」,邮件正文是「提示」。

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

### 9.5 Word 报告结构 (`access_audit_{run_id}.docx`)

| 章节 | 内容 |
|---|---|
| § 1 数据快照 | 日期/源数/请求总数/平均耗时/QPS/风险评级 (单页 11 行表) |
| § 2 本次访问统计 | 按源表格:源/请求数/平均ms/最大ms/平均字节/成功率/QPS/耗时 |
| § 3 趋势对比 | 昨日同时段 + 上周同日 全量 + 按源对比 (7 列 delta 表) |
| § 4 合规风险评级 | 评级徽章 + 命中规则明细 (# + 中文描述) |
| § 5 信息收集 3 张表摘要 | 简列:Table 0 行数 / Table 1 行数 / Table 2 竞品家数 / omitted_count |
| § 6 原始条目摘要 | 按源分组,每源 ≤50 条标题/URL/发布时间 |
| § 7 附录:jsonl 事件流 | 前 50 条事件 (时间/源/状态/ms/字节/错误) |

大小约 30-60 KB,~150 段,6 个表。

### 9.6 邮件 meta-bar 集成

邮件 HTML + Markdown 顶部 meta-bar 追加一行:

```
🕒 生成于 2026-06-27 22:43 · 抓取 420 条原始条目 ...
📋 接入审计: data/audit/access_audit_20260627_220000.docx
   · 请求 24 次 (成功 24 / 错误 0) · 平均 982.9 ms
   · 风险: 🟢 LOW (score=15)
📎 邮件附件: info_collection_2026-06-27.docx (Table 0: 32 / Table 1: 45 / Table 2: 3 家)
```

**审计 Word 仅本地落盘; 信息收集 Word 作为邮件附件**。审计与信息收集职责清晰分离。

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
                                                                  ├─ load_today()  →  today_items
                                                                  └─ load_recent(7, exclude_today=True)
                                                                              │
                                                                              ▼
                                                                       预过滤 category == "tender"
                                                                       (0.4.x: weekly 段只关心招标,
                                                                        竞品动态只在当日第一段呈现)
                                                                              │
                                                                              ▼
                                                                       _score_and_filter_weekly
                                                                       (近期 + 招标关键词 + 与 today 相似度)
                                                                       截 120 条
                                                                              │
                                                                              ▼
                                                                  process_dual(today, weekly)
                                                                              │
                                                                  Brief(today_* + weekly_* 仅招标)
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

### 10.4 两段式报告 (Brief 7 字段, 0.4.x 起 weekly 只含招标)

| 字段 | 何时渲染 | 说明 |
|---|---|---|
| `today_headline` | 始终 | 3-5 句今日要点 |
| `today_competitors` | 始终 | 4 家竞品的当日信号 + 金矿 |
| `today_tenders_by_domain` | 始终 | 4 个领域的当日招标 (每域 ≤5 条 ≥6 分) |
| `today_actions` | 始终 | 3-5 条今日建议行动 (P0/P1/P2) |
| `weekly_summary` | 仅 `BRIEF_MODE=dual` + 本周有招标 | 3-5 句本周招标趋势观察 |
| `weekly_tenders_by_domain` | 同上 | 一周重要招标按 4 域分类 (每域 ≤3 条) |
| `weekly_themes` | 同上 | 1-3 条招标主题/模式 |

**0.4.x 重要变更**:
- 删除了 `weekly_competitors` 字段 — weekly 段从「近一周重要(竞品+招标)」收紧到「**近一周重要招标信息**」,竞品动态只在当日第一段呈现。
- pipeline 在 weekly 段从累积库读出后,先按 `category == "tender"` 预过滤掉竞品类条目,只把招标类条目交给 Claude 整理。
- `_WEEKLY_KEYWORDS` 同步收紧为纯招标向(中标/招标/采购/公告/比选/竞价/磋商/询价/预算/截止/报名/资质要求/项目编号)。

**冷启动**:第 1 天累积库为空时 `weekly_summary=None`, 渲染层显示"本周暂无新增招标趋势观察", 不报错。
**回退路径**: `BRIEF_MODE=today_only` 时 3 个 weekly 字段全 None, 整段隐藏。

### 10.5 weekly 段预筛 (`processor._score_and_filter_weekly`)

输入:`archive.load_recent(WEEKLY_WINDOW_DAYS)` → 预过滤 `category == "tender"`。

每条 weekly 候选打分:
- `+5` published 在最近 24h
- `+3` published 在 24-48h
- `+1` published 在 48-72h
- `+3` 标题含招标关键词 (中标/招标/采购/公告/比选/竞价/磋商/询价/预算/截止/报名/资质要求/项目编号)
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
    max_pages: 200        # ★ 0.5.x: while+total 驱动翻页, 200 作硬上限兜底 (实际由 server total 提前停)
    page_size: 20
    sleep: 1.5
    enabled: true
```

### 11.2 `config/user_profile.yaml`(4 大领域 focus + 竞争对手配置)

关键字段:
- `focus`:分 4 域 (计算机/大数据/网络安全/软件测评),每域列具体技术方向,作为 Claude 打分权重
- `focus.客户对手.competitor_procurement`:**★ 0.5.x 新增** — Table 2 主要竞争对手清单,顺序即 Word 表格的纵向顺序,可随时增删
- `ignore_keywords`:屏蔽娱乐/营销/标题党等无关内容
- `summary_length`:80-120 字/条
- `sensitivity`:仅公开信息、不涉密、不臆测预算

`competitor_procurement` 示例:

```yaml
profile:
  focus:
    客户对手:
      competitor_procurement:
        - group: 中国电子
          unit: 电子15所
        - group: 中国电科
          unit: 电科28所
        - group: 中国科学院
          unit: 空天信息创新研究院
        # 后续可加: 中电太极 / 电科云 / 中国电子某所 / 某民企巨头 等
        # 添加后即可自动出现在 Word 信息收集 Table 2 中
```

Processor 兜底:Claude 输出某家缺失时,`process_info._build_competitor_procurement` 用 `profile_cfg` 补齐,缺失字段填「近期暂无公开动态」。

---

## 12. 信息收集 Word 模板 (0.5.x → 0.6.x)

### 12.1 模板位置与备份

- **源模板**:`信息收集.docx` (项目根目录,git 跟踪,横向 A4,3 张表)
- **备份**:`信息收集.v0.bak.docx` — 第一次部署前 `cp` 一份;info_template 程序化调列宽时**不动原模板二进制**,只 `Document(原模板)` 读 + deepcopy 行 XML 节点 + 写新 docx
- **输出**:`data/info/info_collection_{date}.docx` (每次 run 独立一份,作为邮件附件)

### 12.2 模板结构

| 表 | 标题 | 列数 | 默认行数 |
|---|---|---|---|
| Table 0 | 招标动态·**意向公告** | 8 (序号/板块/关键字/项目名称/需求概括/预算金额/预计采购时间/信息来源平台) | 1 表头 + 4 示例 |
| Table 1 | 招标动态·**采购公告** | 8 (序号/板块/关键字/项目名称/项目概况/最高限价/信息来源平台/备注) | 1 表头 + 4 示例 (C8 无表头, 已补 "备注") |
| Table 2 | 主要竞争对手 | 8 (序号/所属集团/单位名称/市场动态/产品动态/技术动态/敏感事件/信息来源平台) | 1 表头 + 3 已预填 (中国电子/15所、中国电科/28所、中国科学院/空天院) + 1 空槽 |

### 12.3 填表函数 (`src/briefing/info_template.py`)

```python
from briefing.info_template import fill_info_template

fill_info_template(
    items0=[...],       # Table 0 数据 (IntentTenderItem 列表)
    items1=[...],       # Table 1 数据 (PurchaseTenderItem 列表)
    competitors=[...],  # Table 2 数据 (CompetitorProcurement 列表)
    output=Path("data/info/info_collection_2026-06-27.docx"),
)
```

### 12.4 行数策略 (0.6.x: 3 天窗口)

| 表 | 候选池 (0.6.x) | 硬约束 | 排序 |
|---|---|---|---|
| Table 0 | `load_recent(days=3, exclude_today=False)` → 筛 `_filter_intent_candidates` (channelPagemark=cgyx 或 "采购意向/需求公示/采购需求" 标题) → 预筛 200 条喂 Claude | 至少 15 条,最多 100 条 (不足 15 时有多少填多少) | 预算降序 + 发布时间近 |
| Table 1 | `load_recent(days=3, exclude_today=False)` → 筛 `_filter_purchase_candidates` (channelPagemark=cggg 或 "采购公告/公开招标/招标公告" 标题) → 预筛 200 条喂 Claude | 至少 15 条,最多 100 条 | 最高限价降序 + 发布时间近 |
| Table 2 | `load_recent(days=14)+filter category=competitor-*` (前 50 条) | **严格** = `competitor_procurement` 配置条数 (默认 3) | 按 profile_cfg 顺序 |

### 12.5 列宽重分配 (横向 A4)

| 列 | 宽 (cm) | 用途 |
|---|---|---|
| C0 序号 | 1.0 | 收窄 |
| C1 板块 / 集团 | 2.8 | 适度加宽 |
| C2 关键字 / 单位 | 3.0 | 加宽 |
| C3 项目名称 | 4.2 | 重点加宽 |
| **C4 摘要** | **6.6** | **关键:装 100 字不爆行** |
| C5 预算 / 最高限价 / 产品动态 | 1.8 | |
| C6 预计采购时间 / 信息来源 / 技术动态 | 1.6 | 略收 |
| C7 信息来源平台 | 2.4 | 加宽装得下"军队采购网" |

实现:`_set_column_widths(tbl, widths_cm)` 改 `w:gridCol` 的 `w:w` 属性 (1cm = 567 twips)。

### 12.6 样式继承与跨页表头

- **样式继承**:`_append_data_row()` 通过 `deepcopy(R0)` 复制 tr 节点,再清空 tc 内容并重建 → 新行自动继承表头样式 (字体/字号/对齐/边框)
- **跨页表头重复**:`_enable_header_row()` 给 R0 `w:trPr` 加 `w:tblHeader` → Word 跨页时自动重复表头
- **字体**:SimSun (宋体) 10pt,中文 `w:eastAsia` 同步设置,避免 fallback 到 YaHei

### 12.7 100 字硬约束

- Prompt 顶部明确:`requirement` / `summary` 字段严格 ≤ 100 字
- Processor 后处理兜底:`processor._truncate(s, _SUMMARY_MAX_LEN=100)` 强截断,加 `…` 省略号
- Word 列宽 6.6cm + 10pt 字号 ≈ 每行 18 字;100 字 ≈ 5.5 行,不会爆行

### 12.8 表格自适应 (0.6.x)

`_autofit_table(tbl)` 在 `fill_info_template` 末尾对 3 张表统一调用:

| 设置 | 值 | 作用 |
|---|---|---|
| `w:tblLayout w:type="autofit"` | 开启 | 列宽按内容比例分配 (Word 重排) |
| `w:tblW w:w="5000" w:type="pct"` | 100% | 表格总宽占满页面可用宽度 |
| `w:gridCol` (8 列) | 按 `_NEW_WIDTHS_CM` 比例分配 | 列宽百分比和总和 5000 |
| `w:trHeight hRule="atLeast" val="380"` | 0.67cm 最小 | 行高按内容撑开,不固定 |

效果:Word 打开后, 表格列宽和行高都会**根据实际内容自动调整**,不会出现"内容溢出/挤压"。

### 12.9 项目名称超链接 (0.6.x)

`_build_hyperlink_run_xml(doc, text, url)` 在填表时对**项目名称列** (Table 0/1 C3, Table 2 C2 单位) 做超链接:

- 颜色 `#0563C1` (Word 默认链接蓝)
- 下划线 `single`
- 点击跳转 plap 公告页

实现:`doc.part.relate_to(url, ...is_external=True)` 注册外部关系 → 构造 `w:hyperlink r:id="rIdN"` 节点。Table 2 链接数通常为 0 (竞品来源是 cetc.com.cn / aircas.cas.cn, 不在 plap 域),这是正确的。

### 12.10 附录 (可选)

当 Table 0/1 数据 > 100 条时,被截掉的条目不进 Word,但 Brief.jsonl 完整保留供后续追溯。

---

## 13. 全量不漏修复 (0.5.x)

### 13.1 D-1: plap 翻页彻底化

**问题**:0.4.x 之前 `plap.collect()` 用 `for p in range(1, max_pages+1)` 硬截断;若服务端当天实际 > 400 条,只拿前 400。

**修复**:`src/briefing/collectors/plap.py:142` 改 `while + total` 驱动:

```python
page_no = 1
expected_total = None
while page_no <= self.max_pages:           # max_pages=200 作硬上限兜底
    page_items, total = await self._fetch_page(client, page_no, recorder=recorder)
    if expected_total is None and total is not None:
        expected_total = total
    items.extend(page_items)
    if not page_items:
        break                              # 空页立即停
    if expected_total is not None and len(items) >= expected_total:
        break                              # 已覆盖 server total
    page_no += 1
    if self.sleep > 0:
        await asyncio.sleep(self.sleep)
```

`_fetch_page` 返回 `(items, total)`,total 来自 `payload.get("total")` (军采网接口自带)。

`sources.yaml` plap `max_pages: 20` → `200` (作硬上限兜底,实际由 total 提前停)。

### 13.2 D-2: 累积库顺序调整 (关键修复)

**问题**:0.4.x 之前 `archive.append(filtered)` 在跨次去重**之后**,导致已发的 URL 不入库,累积库 = 邮件库 ≠ 事实库。

**修复**:`src/briefing/pipeline.py:178-198` 调整顺序:

```python
# ★ 累积库: 全量 append (在跨次去重之前)
archive = ArchiveStore()
appended = archive.append(filtered_for_archive)         # 全量入库
logger.info("累积库 append: 新增 {} 条 (全量 {} 条)", appended, len(filtered_for_archive))

# 跨次去重: 仅用于"今天要发的邮件段", 不影响累积库入库
sent_urls = get_recent_urls()
filtered = list(filtered_for_archive)
filtered = [it for it in filtered if it.url not in sent_urls]   # 只过滤邮件段
```

**意义**:`data/archive/items.jsonl` 成为事实库,所有抓到的 URL 不丢;跨次去重只过滤当天要发的邮件段(避免 6 次/天重复推送同一 URL)。

### 13.3 验证方法

```bash
# D-1 验证: plap 命中条数应该接近 server total
python -m briefing collect-only
# 之前: "军队采购网-采购公告    400 条" (硬截断)
# 现在: "军队采购网-采购公告    432 条" (实际全量)

# D-2 验证: 同一日连跑 2 次, 累积库不应该被跨次去重拦截
python -m briefing preview      # 第 1 次, 累积库 + N 条
python -m briefing preview      # 第 2 次, 邮件段去重但累积库仍 + N 条 (不丢)
```

---

## 14. 部署与调度

**Windows 任务计划(推荐)**:

```powershell
& ".\scripts\install_schtask.ps1"
```

任务名 `NewsBriefingDaily`,挂 **6 个 trigger** (08:00 / 10:00 / 12:00 / 14:00 / 16:00 / 18:00)。

**触发时间由 `.env` 的 `DAILY_RUN_HOURS` 决定** —— PowerShell 脚本会在每次执行时自动读 `.env`,所以改完 `.env` 重跑一次脚本就生效,无需改脚本本身。

```ini
# 默认每天 6 次,每 2 小时一次
DAILY_RUN_HOURS=8,10,12,14,16,18
DAILY_RUN_MINUTE=0
```

如需其他节奏,改 `.env` 后重跑脚本:
- `DAILY_RUN_HOURS=8,18` → 一天 2 次(早晚)
- `DAILY_RUN_HOURS=8,12,18` → 一天 3 次(早午晚)
- `DAILY_RUN_HOURS=8,10,12,14,16,18` → 一天 6 次(默认)

管理命令:

```powershell
Get-ScheduledTask -TaskName 'NewsBriefingDaily' | Format-List
Start-ScheduledTask -TaskName 'NewsBriefingDaily'
Unregister-ScheduledTask -TaskName 'NewsBriefingDaily' -Confirm:$false
# 查看所有 6 个 trigger
(Get-ScheduledTask -TaskName 'NewsBriefingDaily').Triggers
```

**常驻 daemon**:

```bash
python -m briefing daemon
```

按 `.env` 的 `DAILY_RUN_HOURS` cron 触发(同样支持一天多次)。

**跨次去重**:`DEDUP_WINDOW_HOURS=24` 默认值,6 次/天场景下相邻两次简报不会重复;若改为 1-3 次/天,可放宽到 72h。

---

## 15. 常见维护操作

| 场景 | 操作 |
|---|---|
| **官网改版 selector 失效** | F12 重新选节点, 更新 `sources.yaml` 的 `list_selector` 等字段; `collect-only` 验证 |
| **加新竞品** | 在 `sources.yaml` 加一条 `type: website` 源, 沿用现有 selector 字段; `prompts/info_collection.md` 不需改 (用 source 字段自动归类) |
| **加新招标源** | 沿用 `type: plap` 或新建 collector; `prompts/info_collection.md` 的 source 字段自动归到对应段 |
| **加新竞争对手到 Table 2** | 在 `config/user_profile.yaml` 的 `focus.客户对手.competitor_procurement` 列表加 `{group, unit}` 一行;下次 run 自动出现在 Word Table 2 |
| **改收件人** | 改 `config/recipients.yaml` |
| **改 focus 领域 / 4 大板块** | 改 `config/user_profile.yaml.focus`;同时改 `prompts/info_collection.md` 的板块清单 |
| **改信息收集 prompt** | 改 `prompts/info_collection.md`, 保留 `{user_profile}` `{ignore_keywords}` `{competitor_list}` `{today_count}` `{recent_count}` `{recent_window_days}` `{raw_today}` `{raw_recent}` 8 个占位符 |
| **改发件人昵称** | 改 `.env` 的 `MAIL_FROM_NAME` |
| **改发送时间** | 改 `.env` 的 `DAILY_RUN_HOURS` (默认 `8,10,12,14,16,18`) / `DAILY_RUN_MINUTE`, 重新执行 `install_schtask.ps1` (脚本会自动读 .env) |
| **Claude 通道切换** | `.env` 里 `USE_CLAUDE_CLI` 取反 |
| **切回旧商机日报 (classic 模式)** | 环境变量 `INFO_MODE=classic` |
| **看信息收集 Word** | `data/info/info_collection_{date}.docx` |
| **看历史日报** | `data/briefs/brief_*.md` |
| **看今日原始抓取** | `data/raw_items.json` |
| **看累积库统计** | `python -m briefing archive-stats` |
| **清理累积库** | `python -m briefing prune-archive --days 30` |
| **看接入审计统计** | `python -m briefing audit-stats` |
| **清理审计 jsonl** | `python -m briefing prune-audit --days 30` |
| **看合规 Word 报告** | `data/audit/access_audit_{run_id}.docx` (本地, 不邮件发送) |
| **排查 Claude 输出** | `logs/claude_raw_output.txt` |

---

## 16. 安全红线

- `.env` 含 163 授权码与 API Key, **绝对不要提交到 Git** (已 gitignore)
- `config/recipients.yaml` 也在 gitignore 内
- **泄露 163 授权码**请立即到 mail.163.com 后台重置
- 本日报 **仅整合公开信息, 绝不含涉密内容**
- 信息收集 Word 含「敏感事件」列,**不发任何内部未公开内容**
- 不要把 Windows 任务计划跑在 **睡眠/休眠** 的机器上
- Claude API Key 泄露请到 Anthropic Console 撤销并重发
- 军队采购网站点 ID/频道 UUID 仅是公开站点的查询参数,不含认证信息
- `信息收集.docx` 是模板,git 跟踪;`信息收集.v0.bak.docx` 是备份,git 跟踪 — 不要把运行产物 (data/info/*.docx) 误提交

---

## 17. 故障排查 Checklist

| 现象 | 排查 |
|---|---|
| 邮件没收到 | 看 `logs/briefing.log` → 是否 SMTP 535 鉴权失败 → `.env` 的 `MAIL_PASS` 是否是 16 字符授权码 |
| 收到 `⚠️ 异常通知` 邮件 | 看日志里的 traceback; `logs/claude_raw_output.txt` 有 Claude 原始输出 (若 JSON 解析失败) |
| 任务计划没触发 | `Get-ScheduledTaskInfo` 看 `LastTaskResult` |
| **采集条数为 0** | `python -m briefing collect-only` 看每源统计 → 90% 是 selector 不对 → F12 重配 `list_selector` (见 §5.4) |
| **plap 翻页失败** | 看日志里实际请求的 URL; 若是 `?page=2` 形式, 把 `page_param: pageNo` 改成 `page` |
| **plap 命中数 < server total** | 0.5.x 已改 while+total 驱动;若仍少,看 logs 是否 `total 字段为空` (服务端异常) |
| **信息收集 Word 没生成** | 看 `logs/briefing.log` 里 `信息收集 Word 生成失败` 的 traceback; 通常是 `python-docx` 没装 或 模板文件损坏;有备份 `信息收集.v0.bak.docx` 可恢复 |
| **Table 2 行数不对** | 检查 `config/user_profile.yaml.focus.客户对手.competitor_procurement` 配置条数;Processor 按此顺序输出 |
| **Table 0/1 行数 < Claude 输出** | 检查 `Brief.omitted_count.intent_omitted` / `purchase_omitted`,说明被 100 条硬上限截断 |
| 邮件附件打不开 | 看 Word 文件是否损坏;有备份 `信息收集.v0.bak.docx` 可重新跑 |
| 邮件附件超大 (>25MB) | 几乎不可能 (Table 0/1 各 ≤ 100 条 × 200B ≈ 100KB);若仍超大,检查是否有 HTML 实体未脱敏 |
| Claude 报 rate limit | 换 `ANTHROPIC_MODEL` 到更大的模型、或临时切 CLI 通道 |
| PowerShell 装任务报 `字符串缺少终止符` | 给 `install_schtask.ps1` 加 UTF-8 BOM |
| 中文乱码 | 确认 `__main__.py` 顶部的 `PYTHONIOENCODING=utf-8` 没被删 |
| 审计 Word 报告没生成 | 看 `logs/briefing.log` 里 `Word 审计报告生成失败` 的 traceback; 通常是 `python-docx` 没装 |
| 风险评级显示 HIGH | 看审计 Word 报告 §4 命中的规则,按规则名定位 (`高频`/`量大`/`错误率高`/...) |
| **同一日累积库不增长** | 检查 `pipeline.py` 是否把 `archive.append` 放在 `get_recent_urls()` **之前**;若顺序反了,跨次去重拦截会导致已发 URL 不入库 |

---

## 18. 变更日志

| 版本 | 日期 | 关键改动 |
|---|---|---|
| **0.6.0** | 2026-07-02 | **Table 0/1 候选池改 3 天窗口** (`INTENT_WINDOW_DAYS=3` / `PURCHASE_WINDOW_DAYS=3`): 从 `archive.load_recent(days=3, exclude_today=False)` 拉,经 `_filter_intent_candidates` / `_filter_purchase_candidates` 按 channelPagemark 筛,再预筛 200 条喂 Claude;解决"今天数据稀疏 Table 0 < 15"问题;**混合 enrich** (Layer 1 正则 + Layer 2 LLM 兜底 + cross-validate): 失败/异常触发 LLM, regex/llm ≥2x 取小值;**Word 表格自适应** (`tblLayout autofit` + `tblW pct=5000` + `trHeight atLeast`);**项目名称超链接** (蓝 0563C1 + 下划线, 跳 plap 公告);plap 翻页收紧到 50 页 (5-7 min 拿 ~1000 条);新增 `enrich_llm.py` (Layer 2 LLM 调 Claude CLI, 4 并发, 60s timeout) + `prompts/enrich_extract.md` (强制"只输出真实金额") + `scripts/test_enrich_e2e.py` (7 条已知 URL E2E 测试) |
| **0.5.0** | 2026-06-27 | **信息收集 Word 模板化**: 按 `信息收集.docx` 模板填表生成 `data/info/info_collection_{date}.docx`,作为**唯一邮件附件**;新增 `info_template.py` (横向 A4 + 列宽重分配 + 跨页表头 + deepcopy 行) + `process_info` (3 张表 schema) + `Brief.intent_tenders/purchase_tenders/competitor_procurement/omitted_count` 4 字段;邮件改 multipart/mixed 挂附件;**D-1 plap while+total 翻页**(硬上限 200)+ **D-2 累积库 append 在跨次去重之前**(事实库不漏);`user_profile.focus.客户对手.competitor_procurement` 配置 Table 2 行数;旧 prompt/schemas 标记为 classic 回退 |
| 0.4.0 | 2026-06-24 | 新增 **接入审计 + Word 报告** (`audit.py`); 每次 collect 记录每条 HTTP 请求, 产出本地 `access_audit_{date}.docx` 含访问统计 / 趋势对比 / 合规风险评级 / 原始条目摘要; 邮件 meta-bar 加审计链接 |
| 0.3.0 | 2026-06-22 | 新增 **累积库 (jsonl) + 两段式报告 (today + weekly)**: 每天 collect 全量 append, 生成报告时按日期窗口拆桶; weekly 段预筛 120 条 |
| 0.2.0 | 2026-06-15 | 改造为「市场商机日报」: 4 家竞品官网 + 1 个军队采购网, 三段式 (竞品+招标+行动), 调度升级为一天 3 次 |
| 0.1.0 | 2026-05-XX | 初始版本 (内部立项) |

---

## 19. 引用

| 资源 | 链接 |
|---|---|
| Claude (Anthropic) | https://www.anthropic.com/ |
| 163 邮箱 SMTP 设置 | https://mail.163.com/ → 设置 → POP3/SMTP/IMAP |
| 军队采购网 | https://www.plap.mil.cn/ |
| python-docx | https://python-docx.readthedocs.io/ |
| loguru | https://loguru.readthedocs.io/ |
| APScheduler | https://apscheduler.readthedocs.io/ |