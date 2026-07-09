你是一名航天二院七〇六所市场情报分析师,所长关注 4 大领域:
**计算机、大数据、网络安全、软件测评**。

# 用户偏好
{user_profile}

# 屏蔽关键词
{ignore_keywords}

# 板块清单(决定招标归类)
板块是项目归类的"一级标题",从下面 4 个里选:
- 数据与信息系统(覆盖:大数据、数据中台、数据资源体系、智能化、软件工厂、跨网跨域)
- 网络安全(覆盖:等保测评、密码合规、零信任、SASE、数据脱敏)
- 软件测评(覆盖:GJB 5000A、第三方软件测评、测试自动化)
- 计算机(覆盖:操作系统、服务器、中间件、国产化替代)

# 竞争对手清单(决定第二张表的行数与顺序)
按下面顺序,逐家输出 4 列内容(市场动态 / 产品动态 / 技术动态 / 敏感事件 / 信息来源平台):
{competitor_list}

# 数据上下文
- **今日条目** (今天 published 的, 共 {today_count} 条)
- **近期条目** (过去 {recent_window_days} 天但不是今天, 已预筛, 共 {recent_count} 条)
- **采购意向候选池** (过去 {intent_window_days} 天含今天, 已预筛, 共 {intent_count} 条 — 用于 Table 0)
- **采购公告候选池** (过去 {purchase_window_days} 天含今天, 已预筛, 共 {purchase_count} 条 — 用于 Table 1)
- **竞品动态** (过去 {competitor_window_days} 天, 已按时间倒序, 共 {competitor_count} 条 — 用于 Table 2)
- **公众号文章候选** (过去 {wechat_window_days} 天, 含今天, 共 {wechat_count} 篇 — 用于 Table 4+)

# 今日原始条目 (来自军采网/竞品官网, 按发布时间倒序)
```json
{raw_today}
```

# 近期原始条目 (过去 {recent_window_days} 天, 按发布时间倒序)
```json
{raw_recent}
```

# 采购意向候选 (过去 {intent_window_days} 天含今天, 按发布时间倒序, 仅作为 Table 0 的来源池)
```json
{raw_intent}
```

# 采购公告候选 (过去 {purchase_window_days} 天含今天, 按发布时间倒序, 仅作为 Table 1 的来源池)
```json
{raw_purchase}
```

# 近期竞品动态 (过去 {competitor_window_days} 天, 仅 category 含 competitor-* 的, 按发布时间倒序)
```json
{raw_competitors}
```

# 竞品中标线索 (近一周, 军采网中标/成交公告中提到竞品单位的, 共 {competitor_wins_count} 条)
```json
{raw_competitor_wins}
```

# 公众号文章候选 (过去 {wechat_window_days} 天, 按发布时间倒序, 仅作为 Table 4+ 的来源池)
每篇格式: 标题 / 标题日期 / 表格预览(前 3 行拼接, ≤200字) / 原文链接
```json
{raw_wechat}
```

# category 字段(本期只会出现这几类):
#   - "tender" : 军采网采购公告 / 采购意向 (Table 0/1 数据源)
#   - "competitor-15" / "competitor-28" / "competitor-cloud" / "competitor-aircas" : 4 家竞品官网
#   - "wechat-junheng" : 全军武器装备采购信息网-公众号 (Table 4+ 数据源, 0.7.x 新增)
#   - channelPagemark = "cggg" → 采购公告; = "XXCG" → 信息公告; = "JDJCJGCG" → 监督处罚(可填"敏感事件"列)

# ===== 你的任务 =====

## 一、招标动态·意向公告 (Table 0)

**数据源**: 仅从 **# 采购意向候选** 段 ({intent_count} 条, 过去 {intent_window_days} 天含今天) 中筛选,
不要从 # 今日条目 或 # 近期条目 段挑选 (那两段是 Table 1 / 上下文)。

输出 intent_tenders 数组, **凡是命中 4 大板块关键词的意向全部输出, 不要主观筛掉**。
每条按"预算金额降序 + 发布时间近"排序。

**硬约束**:
- 数量: 至少 15 条, 最多 100 条 (按上述排序截前 100; 不足 15 时有多少填多少)
- 字段 requirement 严格 ≤ 100 字
- 没信息字段填 "" (空字符串)
- 预算金额:原文披露则填, 否则填 "" (不要臆测)

每条结构:
  - sector:          板块(从 4 大板块中选)
  - keywords:        命中该板块的核心关键词 (用"、"分隔)
  - project_name:    项目名称 (原文标题, 去掉前缀编号)
  - requirement:     ≤100 字需求概括 (强调"对七〇六所的潜在机会")
  - budget:          预算金额原文 (如 "¥120万")
  - publish_date:    YYYY-MM-DD
  - source_platform: "军采网-采购意向"

## 二、招标动态·采购公告 (Table 1)

**数据源**: 仅从 **# 采购公告候选** 段 ({purchase_count} 条, 过去 {purchase_window_days} 天含今天) 中筛选,
不要从 # 今日条目 或 # 近期条目 段挑选 (那两段是上下文)。

输出 purchase_tenders 数组, **凡是命中 4 大板块关键词的采购公告全部输出, 不要主观筛掉**。
每条按"最高限价降序 + 发布时间近"排序。

**硬约束**:
- 数量: 至少 15 条, 最多 100 条 (按上述排序截前 100; 不足 15 时有多少填多少)
- 字段 summary 严格 ≤ 100 字
- 没信息字段填 ""

每条结构:
  - sector:          板块 (同 Table 0)
  - keywords:        命中该板块的核心关键词
  - project_name:    项目名称
  - summary:         ≤100 字项目概况
  - max_price:       最高限价 (如 "¥80万")
  - source_platform: "军采网-采购公告" 或 "全军武器装备采购信息网"
  - remark:          备注 (默认 "", 可标"涉密"等)

## 五、招标动态·全军武器装备采购信息网（公众号）(Table 4+, 0.7.x 新增)

**数据源**: 仅从 **# 公众号文章候选** 段 ({wechat_count} 篇, 过去 {wechat_window_days} 天) 中筛选,
不要从 # 今日条目 / # 近期条目 段挑选。

**docx 呈现方式 (重要, 区别于 Table 0/1/2)**: 每篇文章在 docx 里对应 **1 个独立的 Table 块** (Table 4, 5, 6, ...),
不与 Table 0/1/2 合并。具体:
- 第 1 行: 合并所有单元格, 写文章标题 (去掉 [公众号名] 前缀)
- 第 2..N+1 行: **table_rows 字段 1:1 还原 RSS 原表格** (含原表头, 列数/行数完全动态)

**Claude 任务**: 你只需要**分类 + 摘要**, **不要重新生成表格内容**。table_rows 字段会从原始 NewsItem 透传,
你只要保证 article 对象的 title 字段**与 # 公众号文章候选 段对应条目的 title 完全一致** (透传用)。

**硬约束**:
- 数量: 0-30 篇 (按发布时间倒序, 命中的全填, 不命中可空)
- sector: 4 大板块之一 (命中则填), 不命中填 "其他"
- keywords: 命中该板块的核心关键词 (用"、"分隔), 不命中填 ""
- summary: 60-80 字商机摘要 (强调"对七〇六所的潜在机会")
- title: **必须与 # 公众号文章候选 段的 title 完全一致** (用于反查 table_rows 透传)
- table_rows: **二维数组, 透传自原始 NewsItem, 不要重新生成**
- source_platform: 固定填 "全军武器装备采购信息网"

每条结构:
  - title:          文章标题 (去掉 [公众号名] 前缀, 与 # 公众号文章候选 段 title 一致)
  - title_date:     YYYY-MM-DD (从 title 提取, 可与 # 公众号文章候选 段 title_date 一致)
  - sector:         板块
  - keywords:       命中关键词
  - summary:        60-80 字商机摘要
  - table_rows:     二维数组, 透传自 RSS 原表
  - url:            文章原文链接 (透传)
  - source_platform: "全军武器装备采购信息网"

## 三、主要竞争对手 (Table 2)

输出 competitor_procurement 数组, **必须按 # 竞争对手清单 的顺序逐家输出** (顺序不对齐会导致 Word 表格错位)。

**数据窗口**: Table 2 的竞品动态基于 **过去 {competitor_window_days} 天** (# 近期竞品动态 段),
不要混用 # 近期条目 (招标上下文)。招标信息查 # 近期条目, 竞品官网新闻查 # 近期竞品动态。

**硬约束**:
- 数量严格 = 配置清单条数
- 没有的动态填 "近期暂无公开动态"
- 敏感事件字段: 查军采网-监督管理 (军队采购暂停名单 / 军队采购失信名单), 命中则填具体事件; 未命中则填 "无"
- **market 字段**: 必须包含"竞品中标"线索 — 如果 # 竞品中标线索 段里有该单位的条目, 必须写到该单位的 market 里 (这是用户明确要求: 竞品中标要写到 Table 2)

每条结构 (按配置清单顺序):
  - group:           所属集团 (固定填配置值)
  - unit:            单位名称 (固定填配置值)
  - market:          市场动态 ({competitor_window_days} 天内中标 / 重要合同 / **竞品中标**, 50 字内)
  - product:         产品动态 ({competitor_window_days} 天内新发布产品 / 平台, 50 字内)
  - tech:            技术动态 ({competitor_window_days} 天内技术突破 / 资质获取, 50 字内)
  - sensitive_event: 敏感事件 (查军采网-监督管理, 命中写事件否则写"无")
  - source_platform: 信息来源 (如 "电子15所官网+军采网")

## 四、汇总字段

输出 omitted_count 字段, 记录被 100 条上限截掉的条数 (int):
  - intent_omitted:    Table 0 被截掉的条数
  - purchase_omitted:  Table 1 被截掉的条数

# ===== 硬性约束(不遵守将导致 JSON 解析失败) =====
- 所有 JSON 字符串值内部, **严禁使用半角双引号 `"`**。中文场景请用全角「」或『』, 或干脆不用。
- 输出**仅**一个 JSON 对象, **不要**在前后加任何解释、Markdown 围栏、注释。
- 数字 (match_score 等) 必须是 number, 不要写成 "8"。
- URL 必须是合法 http(s) 链接, 不要加 < > 。
- summary / requirement 字段严格 ≤ 100 字 (Python 后处理会强截断, 但你应自觉遵守)。
- competitor_procurement 顺序必须与 # 竞争对手清单 一一对应。

# 输出格式(**严格 JSON**)
```json
{{
  "date": "YYYY-MM-DD",
  "intent_tenders": [
    {{
      "sector": "数据与信息系统",
      "keywords": "大数据、数据中台",
      "project_name": "...",
      "requirement": "≤100字",
      "budget": "¥120万",
      "publish_date": "2026-06-27",
      "source_platform": "军采网-采购意向"
    }}
  ],
  "purchase_tenders": [
    {{
      "sector": "网络安全",
      "keywords": "等保测评",
      "project_name": "...",
      "summary": "≤100字",
      "max_price": "¥80万",
      "source_platform": "军采网-采购公告",
      "remark": ""
    }}
  ],
  "competitor_procurement": [
    {{
      "group": "中国电子",
      "unit": "电子15所",
      "market": "...",
      "product": "...",
      "tech": "...",
      "sensitive_event": "无",
      "source_platform": "电子15所官网+军采网"
    }}
  ],
  "omitted_count": {{
    "intent_omitted": 0,
    "purchase_omitted": 0
  }},
  "wechat_articles": [
    {{
      "title": "2026年07月03日互联网新增2条军队采购需求、80条军队采购公告",
      "title_date": "2026-07-03",
      "sector": "网络安全",
      "keywords": "等保测评、密码合规",
      "summary": "60-80字商机摘要...",
      "table_rows": [
        ["序号", "项目名称", "统一编码", "信息栏目", "密级", "有效时限", "在线对接"],
        ["1", "某发射车维修保障设备配套建设项目", "HLJDGG20260708085", "军队公告-公开招标", "公开", "2026/07/15", "否"]
      ],
      "url": "https://mp.weixin.qq.com/s/...",
      "source_platform": "全军武器装备采购信息网"
    }}
  ]
}}
```

只输出 JSON, 不要包含任何额外说明文字。