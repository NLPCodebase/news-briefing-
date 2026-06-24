# 七〇六所市场商机日报 (news-briefing)

> 面向**航天二院七〇六所市场情报组**的自动化每日商机内参,每天 08:00 通过 163 邮箱发出。

> **最后更新**:2026-06-24 · 项目版本:`0.2.0` · Python `>=3.11`
>
> 相对 0.1.0 的核心改动:从「军工软件通用新闻简报」**改造为「市场商机日报」**,数据源从 30+ RSS 替换为「4 家竞品官网 + 1 个军队采购网」,邮件结构从「政策/行业/技术/智库」改为「竞品金矿 + 招标商机(按领域) + 今日建议行动」。

---

## 0. 一页速览

| 维度 | 值 |
|---|---|
| 项目根 | `C:\Users\86528\news-briefing` |
| Python 解释器 | `C:\Python314\python.exe`(由 `scripts\install_schtask.bat` 硬编码) |
| 触发时间 | 每天 **08:00**(`Asia/Shanghai`,可改 `.env` 的 `DAILY_RUN_HOUR/MINUTE`) |
| 调度方式 | **Windows 任务计划程序**(任务名 `NewsBriefingDaily`)+ 可选 daemon |
| AI 模型 | `claude-sonnet-4-6`,支持 **API** 或 **Claude Code CLI** 两种通道 |
| 邮件发送方 | 163 SMTP (`smtp.163.com:465`, SSL) — `zhanghangjkluio@163.com` |
| 邮件主题 | `七〇六所市场商机日报 · YYYY-MM-DD` |
| 数据源 | 4 个竞品官网(WebsiteCollector)+ 1 个军队采购网(PlapCollector) |
| 输出文件 | `data/briefs/brief_{YYYY-MM-DD}.md` + 邮件 HTML |
| 日志 | `logs/briefing.log` (10MB × 14 份轮转) + `logs/claude_raw_output.txt` (JSON 解析失败时) |

---

## 1. 项目目标与边界

- **受众**:七〇六所市场情报组(本人副本留档)
- **目标**:把公开信息中与「4 家直接竞争对手 + 军方采购」相关的内容,整理为 **2500 字内、3 段式**的市场商机日报
- **覆盖领域**:**计算机 / 大数据 / 网络安全 / 软件测评**(招标打分权重 +2)
- **覆盖竞品**:电科28所、电科15所、电科云、中科院空天院
- **覆盖招标**:军队采购网(plap.mil.cn)公开采购公告
- **边界**:**仅整合公开信息**,仅供决策参考,**不涉密、不输出政治立场**

---

## 2. 整体流水线

```
┌──────────────────────────────────────────────────────────────────────┐
│  python -m briefing run_once                                          │
└──────────────────────────────────────────────────────────────────────┘
                                  │
            ┌─────────────────────┼─────────────────────┐
            ▼                     ▼                     ▼
   ① collectors/collect_all   ② utils.dedupe      ③ utils.filter_blocklist
   - 4 × WebsiteCollector      - URL 精确去重        - 屏蔽娱乐/营销/标题党
     (电科28/15/云/空天院)       - 标题 Jaccard 0.7
   - 1 × PlapCollector                │
     (军队采购网分页爬虫)              │
            │                     │                     │
            └─────────┬───────────┘                     │
                      ▼                                 │
            data/raw_items.json ◄───────────────────────┘
                      │
                      ▼
   ④ processor.process  ──► Claude (sonnet-4-6)
                      │       ├ 走 API: anthropic.AsyncAnthropic
                      │       └ 走 CLI: `claude -p ... --dangerously-skip-permissions`
                      │
                      ▼
            _extract_json  ◄── 容错:剥离 ```json``` 围栏
                      │              启发式修复中文内嵌 "
                      │              失败 → 写 logs/claude_raw_output.txt
                      ▼
            Brief(date, headline_tldr, competitors[], tenders_by_domain{}, actions[])
                      │
                      ▼
   ⑤ renderer.render_markdown / render_html / render_text
                      │
        ┌─────────────┴─────────────┐
        ▼                           ▼
   data/briefs/brief_{date}.md   push/mail.send_brief
        (本地留档)                (multipart/alternative
                                   text + HTML → 163 SMTP)
```

**重试与降级**:`pipeline.run_with_retry` 最多跑 3 次,**全部失败后**调 `send_error_notice` 给主收件人发"⚠️ 异常通知"邮件,不静默死掉。

---

## 3. 目录与文件速查

```
news-briefing/
├── .env / .env.example          # 真实凭据 / 模板(已 gitignore)
├── pyproject.toml               # setuptools;package-data 含 prompts/schemas/config
├── requirements.txt             # 见 §6 依赖
├── .gitignore                   # 排除 .env、recipients.yaml、data/、logs/
│
├── config/
│   ├── recipients.yaml          # 收件人(TO/CC/BCC)
│   ├── sources.yaml             # 4 个竞品 + 1 个军队采购网
│   └── user_profile.yaml        # 4 大领域 focus + 屏蔽词
│
├── prompts/
│   └── market_brief.md          # Claude 系统提示词(三段式:竞品+招标+行动)
│
├── schemas/
│   └── market_brief.json        # 商机日报 JSON Schema(Draft-07)
│
├── src/briefing/
│   ├── __main__.py              # CLI 入口:run_once / preview / daemon / collect_only
│   ├── cli.py                   # 同上的别名(老接口)
│   ├── config.py                # .env + YAML 加载
│   ├── models.py                # Pydantic: NewsItem / CompetitorSignal / CompetitorBlock / TenderItem / ActionItem / Brief
│   ├── utils.py                 # 工具:dedupe(Jaccard)/filter_blocklist/dump_json/today_str
│   ├── pipeline.py              # 主流程编排 + 3 次重试 + 异常通知
│   ├── processor.py             # 调 Claude;含 JSON 容错与启发式修复
│   ├── renderer.py              # Markdown / HTML(Jinja)/ 纯文本 三种渲染
│   ├── scheduler.py             # daemon 模式的 APScheduler(每天 cron 触发)
│   ├── collectors/
│   │   ├── base.py              # BaseCollector + httpx 异步 GET
│   │   ├── website.py           # WebsiteCollector(HTML + CSS selector)
│   │   ├── plap.py              # PlapCollector(军队采购网 freecms 分页)
│   │   ├── rss.py               # RSSCollector(旧,保留接口但本期未启用)
│   │   ├── hotlist.py           # 热搜(预留)
│   │   └── github.py            # GitHub Trending(预留)
│   └── push/
│       └── mail.py              # 163 SMTP_SSL 群发 + 异常通知
│
├── data/
│   ├── raw_items.json           # 当次采集的原始条目(每次覆盖)
│   ├── briefs/                  # 历史日报 brief_YYYY-MM-DD.md(每日一份)
│   └── state/sent_history.json  # 跨次去重状态
│
├── logs/
│   ├── briefing.log             # loguru,10MB 轮转 × 14 份
│   └── claude_raw_output.txt    # Claude 输出 JSON 解析失败时落盘,便于调试
│
└── scripts/
    ├── install_schtask.bat      # 注册 Windows 任务计划(推荐)
    ├── install_schtask.ps1      # 同上的 PowerShell 版
    ├── run_once.bat             # 手动跑一次
    └── preview.bat              # 本地预览(不发送邮件)
```

---

## 4. CLI 子命令(全部以 `python -m briefing <cmd>` 调用)

| 命令 | 作用 | 是否发邮件 |
|---|---|---|
| `run_once` | 完整流水线(采集→Claude→发邮件),失败重试 3 次 | ✅ |
| `preview` | 同上但 `push=False`;输出到 `data/briefs/brief_{date}.md` | ❌ |
| `daemon` | 常驻进程,按 `.env` 的 `DAILY_RUN_HOUR:MINUTE` 自醒 | ✅ |
| `collect_only` | 仅采集,按源打印条数统计 | ❌ |

---

## 5. 配置详解

### 5.1 `.env`(运行时环境变量,不入仓)

```ini
# Claude 通道(两选一)
USE_CLAUDE_CLI=true                     # 走 claude CLI(本机已 claude auth login)
ANTHROPIC_API_KEY=                      # 走 API 时填 sk-ant-...
ANTHROPIC_MODEL=claude-sonnet-4-6

# 163 SMTP
MAIL_HOST=smtp.163.com
MAIL_PORT=465
MAIL_USE_SSL=true
MAIL_USER=zhanghangjkluio@163.com
MAIL_PASS=<16 字符授权码,不是登录密码>
MAIL_FROM_NAME=七〇六所市场商机日报

# 调度
DAILY_RUN_HOUR=8
DAILY_RUN_MINUTE=0
DAILY_RUN_HOURS=8                       # 一天多次(优先级高于 DAILY_RUN_HOUR/MINUTE)
TIMEZONE=Asia/Shanghai
DEDUP_WINDOW_HOURS=72                   # 跨次去重窗口

# 新鲜度过滤
RECENT_DAYS=7                           # 商机日报放宽到 7 天

# 输出
BRIEF_MAX_WORDS=2500
BRIEF_LANGUAGE=zh-CN
```

### 5.2 `config/recipients.yaml`(gitignore)

```yaml
recipients:
  - zhanghangjkluio@163.com        # 本人(主收件人)
  # - 706-market@example.com      # 市场部主任
  # - 706-director@example.com    # 所长
cc: []
bcc: []
```

实现细节(同前):**群发单显**——把第 1 个收件人写到 `To`,其他人写到 `Bcc`,避免互相看到对方邮箱。

### 5.3 `config/sources.yaml`(本期只含 5 条源)

```yaml
sources:
  - name: 电科28所-新闻动态
    type: website
    url: https://www.cetc.com.cn/n28/n1281/index.html   # ⚠️ 占位
    list_selector: ".list-lm li, .news-list li, ul.list li"
    title_selector: "a"
    link_selector: "a"
    date_selector: ".date, span.date, .time"
    base_url: https://www.cetc.com.cn
    category: competitor-28
    enabled: true
  # ... 电科15所 / 电科云 / 空天院 类似
  - name: 军队采购网-采购公告
    type: plap
    url: https://www.plap.mil.cn/freecms-glht/site/juncai/cggg/index.html
    max_pages: 3
    page_param: pageNo
    sleep: 2.0
    enabled: true
```

### 5.4 ⚠️ 首次部署必做:用浏览器 F12 实配每个官网的 selector

`WebsiteCollector` 依赖 CSS selector,占位值通常不准确。**步骤**:

1. 打开 4 个竞品官网的"新闻动态"页(如 `https://www.cetc.com.cn/...`)
2. F12 → 选中一条新闻条目 → 找到对应的 `<ul class="...">` / `<div class="...">` 容器
3. 把 class 改成 `list_selector`(可写多个候选,用逗号分隔,源码 `website.py` 会逐个 `.select` 取第一个命中)
4. 跑 `python -m briefing collect_only` 看每源命中数,调整直到 `>0`
5. **军队采购网**(plap.mil.cn)默认 `max_pages=3, page_param=pageNo`,首次实跑后:
   - 若浏览器地址栏翻页变成 `?page=2` → 改 `page_param: page`
   - 若变成 `index_2.html` 路径式 → 改为把 `url` 模板改成 `https://www.plap.mil.cn/.../index_{page}.html` 并把 `page_param` 留空或忽略

### 5.5 `config/user_profile.yaml`(4 大领域 focus)

关键字段:
- `focus`:分 4 域(计算机/大数据/网络安全/软件测评),每域列具体技术方向,作为 Claude 打分权重
- `ignore_keywords`:屏蔽娱乐/营销/标题党等无关内容
- `summary_length`:80-120 字/条
- `sensitivity`:仅公开信息、不涉密、不臆测预算

---

## 6. 依赖(requirements.txt,无新增)

| 包 | 用途 |
|---|---|
| `httpx>=0.27` | 异步 HTTP |
| `feedparser>=6.0` | RSS(本期未使用,保留) |
| `beautifulsoup4>=4.12` + `lxml>=5.0` | HTML 解析(Website/Plap 采集) |
| `anthropic>=0.40` | Claude API 客户端 |
| `apscheduler>=3.10` | daemon 模式调度 |
| `click>=8.1` | CLI |
| `pydantic>=2.6` + `pydantic-settings>=2.2` | 数据模型 |
| `pyyaml>=6.0` | YAML 配置 |
| `python-dotenv>=1.0` | .env |
| `jinja2>=3.1` | HTML 邮件模板 |
| `loguru>=0.7` | 日志 |

---

## 7. Claude 处理细节

### 7.1 Prompt 模板:`prompts/market_brief.md`

3 个被 `_build_user_prompt` 替换的占位符:

| 占位符 | 替换为 |
|---|---|
| `{user_profile}` | `config/user_profile.yaml` 的 `profile` 段(JSON) |
| `{ignore_keywords}` | `profile.ignore_keywords` 用「、」拼接 |
| `{raw_items}` | 全部条目(最多 80 条),`summary` 截到 120 字 |

### 7.2 CLI 拆分点

`# 抓取到的原始条目` 之前的部分作为 system prompt,之后作为 user prompt。

### 7.3 JSON 容错(同前)

`_extract_json` 按以下顺序容错:
1. 剥离 `` ```json ... ``` `` 围栏
2. 退化:取第一个 `{` 到最后一个 `}` 之间的内容
3. 把中文引号 `“”‘’` 替换成半角
4. 状态机启发式:**字符串值内未转义的 `"`** 替换为 `「」`
5. 仍失败 → 原始输出落到 `logs/claude_raw_output.txt`,然后 raise 让外层重试

### 7.4 商机日报结构(对应 `schemas/market_brief.json`)

```json
{
  "date": "YYYY-MM-DD",
  "headline_tldr": ["…", "…", "…"],
  "competitors": [
    {
      "name": "电科28所",
      "signals": [{ "title", "url", "signal_type", "published", "summary" }],
      "gold_mine": "2-3 句商机判断"
    }
  ],
  "tenders_by_domain": {
    "计算机":      [TenderItem],
    "大数据":      [TenderItem],
    "网络安全":    [TenderItem],
    "软件测评":    [TenderItem]
  },
  "actions": [
    { "action": "具体动作", "priority": "P0|P1|P2", "rationale": "…" }
  ]
}
```

- 每个竞品最多 2-3 条信号 + 1 段金矿;无信号则整段省略
- 每个领域最多 5 条招标,按 `match_score` 倒序,只留 ≥6 分
- 行动 3-5 条,分 P0/P1/P2 三档

---

## 8. 邮件渲染

- `src/briefing/renderer.py` 暴露 3 个函数:
  - `render_markdown(brief)` → 写 `data/briefs/brief_{date}.md` 同时返回文本
  - `render_html(brief)` → Jinja2 模板,内联 CSS(响应式、最大宽度 760px、七〇六所蓝 `#1f4e79`)
  - `render_text(brief)` → 纯文本兜底
- 邮件用 `multipart/alternative`,text + html 双份
- 主题:`七〇六所市场商机日报 · YYYY-MM-DD`
- 异常通知主题:`⚠️ 七〇六所市场商机日报运行异常 · YYYY-MM-DD`

---

## 9. 部署与调度

### 9.1 Windows 任务计划(推荐)

```powershell
& "C:\Users\86528\news-briefing\scripts\install_schtask.ps1"
```

**管理命令**:

```powershell
Get-ScheduledTask -TaskName 'NewsBriefingDaily' | Format-List
Start-ScheduledTask -TaskName 'NewsBriefingDaily'
Unregister-ScheduledTask -TaskName 'NewsBriefingDaily' -Confirm:$false
```

### 9.2 常驻 daemon

```bash
python -m briefing daemon
```

按 `.env` 的 `DAILY_RUN_HOUR:MINUTE` cron 触发。

---

## 10. 快速开始(从零)

```bash
# 1. 激活虚拟环境(已有)
cd C:\Users\86528\news-briefing
.venv\Scripts\activate
pip install -r requirements.txt

# 2. 编辑 .env(填 MAIL_PASS 授权码 + 二选一配置 Claude 通道)

# 3. 编辑 config/recipients.yaml(确认收件人地址)

# 4. ⚠️ 必做:F12 实配 4 个竞品官网的 CSS selector
#    见 §5.4

# 5. 第一次跑,先确认采集正常(不发邮件)
python -m briefing collect_only
#    预期:5 行,每行 "电科XX所-新闻动态    N 条";N >= 0
#    若 N == 0:看 logs/briefing.log,确认 selector 是否选对;回 sources.yaml 调整

# 6. 本地预览(Claude 处理 + Markdown,不发送)
python -m briefing preview

# 7. 完整跑一遍(真发邮件)
python -m briefing run_once

# 8. 注册每日 08:00 自动执行(管理员 PowerShell)
& ".\scripts\install_schtask.ps1"
```

---

## 11. 常见维护操作

| 场景 | 操作 |
|---|---|
| **官网改版 selector 失效** | F12 重新选节点,更新 `sources.yaml` 的 `list_selector` 等字段;`collect_only` 验证 |
| **加新竞品** | 在 `sources.yaml` 加一条 `type: website` 源,沿用现有 selector 字段;`prompts/market_brief.md` 不需改(用 source 字段自动归类) |
| **加新招标源** | 沿用 `type: plap` 或新建 collector;`prompts/market_brief.md` 的 source 字段自动归到"军队采购网-采购公告"对应段 |
| **改收件人** | 改 `config/recipients.yaml` |
| **改 focus 领域** | 改 `config/user_profile.yaml`;同时改 `renderer.py:DOMAIN_ORDER` 与 `prompts/market_brief.md` 的领域清单 |
| **改 prompt** | 改 `prompts/market_brief.md`,保留 `{user_profile}` `{ignore_keywords}` `{raw_items}` 3 个占位符 |
| **改发件人昵称** | 改 `.env` 的 `MAIL_FROM_NAME` |
| **改发送时间** | 改 `.env` 的 `DAILY_RUN_HOURS` / `DAILY_RUN_MINUTE`,重新执行 `install_schtask.ps1` |
| **Claude 通道切换** | `.env` 里 `USE_CLAUDE_CLI` 取反 |
| **看历史日报** | `data/briefs/brief_*.md` |
| **看今日原始抓取** | `data/raw_items.json` |
| **排查 Claude 输出** | `logs/claude_raw_output.txt` |

---

## 12. 安全红线

- `.env` 含 163 授权码与 API Key,**绝对不要提交到 Git**(已 gitignore)
- `config/recipients.yaml` 也在 gitignore 内
- **泄露 163 授权码**请立即到 mail.163.com 后台重置
- 本日报**仅整合公开信息,绝不含涉密内容**
- 不要把 Windows 任务计划跑在**睡眠/休眠**的机器上

---

## 13. 故障排查 Checklist

| 现象 | 排查 |
|---|---|
| 邮件没收到 | 看 `logs/briefing.log` → 是否 SMTP 535 鉴权失败 → `.env` 的 `MAIL_PASS` 是否是 16 字符授权码 |
| 收到 `⚠️ 异常通知` 邮件 | 看日志里的 traceback;`logs/claude_raw_output.txt` 有 Claude 原始输出(若 JSON 解析失败) |
| 任务计划没触发 | `Get-ScheduledTaskInfo` 看 `LastTaskResult` |
| **采集条数为 0** | `python -m briefing collect_only` 看每源统计 → 90% 是 selector 不对 → F12 重配 `list_selector`(见 §5.4) |
| **plap 翻页失败** | 看日志里实际请求的 URL;若是 `?page=2` 形式,把 `page_param: pageNo` 改成 `page` |
| Claude 报 rate limit | 换 `ANTHROPIC_MODEL` 到更大的模型、或临时切 CLI 通道 |
| PowerShell 装任务报 `字符串缺少终止符` | 给 `install_schtask.ps1` 加 UTF-8 BOM |
| 中文乱码 | 确认 `__main__.py` 顶部的 `PYTHONIOENCODING=utf-8` 没被删 |

---

## 14. 改造记录(0.1.0 → 0.2.0)

| 维度 | 0.1.0(旧) | 0.2.0(本版) |
|---|---|---|
| 数据源 | 30+ RSS(CCTV/澎湃/arXiv 等) | 4 竞品官网 + 1 军队采购网 |
| 采集器 | RSSCollector | **WebsiteCollector**(新增)+ **PlapCollector**(新增) |
| 模型 | Brief(4 段:sections) | **Brief(3 段:competitors/tenders_by_domain/actions)** |
| Prompt | 4 桶分类(政策/行业/技术/智库) | **三段式(竞品金矿/招标/今日行动)** |
| 邮件主题 | 每日新闻简报 | **七〇六所市场商机日报** |
| RECENT_DAYS | 1 | **7**(商机常 1-2 周有效) |
| DEDUP_WINDOW_HOURS | 24 | **72** |
| BRIEF_MAX_WORDS | 1500 | **2500** |