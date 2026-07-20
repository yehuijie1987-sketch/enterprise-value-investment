# 企业价值投资分析台 · 平台架构设计

> 日期：2026-07-20
> 状态：设计中（头脑风暴阶段）

---

## 一、设计哲学

**不造新轮子，搭台让已有的脑子唱戏。**

四个智能体 skill 已经成熟（V3.0/V3.1/V1.0），平台层的工作是：
- 给它们**喂数据**（数据管道）
- 让它们**按节奏跑**（编排调度）
- 让 CEO **看得见**（看板 UI）
- 让 CEO **能对话**（交互层）

---

## 二、整体架构

```
┌─────────────────────────────────────────────────────────────────────┐
│                         CEO 交互层                                   │
│                                                                     │
│   ┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐     │
│   │  晨报面板  │    │  会议模式  │    │  指标看板  │    │  预警中心  │     │
│   └──────────┘    └──────────┘    └──────────┘    └──────────┘     │
│                                                                     │
│   载体：本地 Web 应用 (localhost:3000)                                │
│   交互：浏览器 + Codex 对话                                          │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
┌─────────────────────────────▼───────────────────────────────────────┐
│                        编排调度层                                    │
│                                                                     │
│   ┌─────────────────────────────────────────────────────────────┐   │
│   │              coordinator skill (总调度)                       │   │
│   │                                                             │   │
│   │  晨报流程：                                                  │   │
│   │    06:00 数据刷新 → 07:00 风控巡检 → 07:30 各角色简报         │   │
│   │    → 08:00 晨报汇总 → CEO 打开即看                           │   │
│   │                                                             │   │
│   │  会议流程：                                                  │   │
│   │    CEO 发起议题 → 分派研究任务 → 各角色并行分析                │   │
│   │    → 汇总汇报 → CEO 追问 → 风控挑战 → 拍板                   │   │
│   │                                                             │   │
│   │  预警流程：                                                  │   │
│   │    数据刷新 → 阈值检查 → 触发? → 即时通知 CEO                 │   │
│   │                                                             │   │
│   │  财报季流程：                                                │   │
│   │    检测财报发布 → 触发 V3.0/V3.1 分析 → 更新看板              │   │
│   │    → 风控更新可证伪条件状态 → 晨报特别版                       │   │
│   └─────────────────────────────────────────────────────────────┘   │
│                                                                     │
│   调用：                                                             │
│   ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌────────────┐      │
│   │ industry-  │ │ financial- │ │ value-     │ │ risk-      │      │
│   │ analyst    │ │ analyst    │ │ investment │ │ controller │      │
│   └────────────┘ └────────────┘ └────────────┘ └────────────┘      │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
┌─────────────────────────────▼───────────────────────────────────────┐
│                         数据层                                       │
│                                                                     │
│   ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐     │
│   │  结构化数据    │  │  非结构化数据  │  │  知识库               │     │
│   │              │  │              │  │                      │     │
│   │  yfinance    │  │  agent-reach │  │  132份历史报告        │     │
│   │  (股价/财务)  │  │  (新闻/搜索)  │  │  V3.0/V3.1 报告     │     │
│   │              │  │              │  │  产业追踪报告         │     │
│   │  日级刷新     │  │  事件驱动     │  │  公司分组清单         │     │
│   └──────┬───────┘  └──────┬───────┘  └──────────┬───────────┘     │
│          │                 │                      │                  │
│          ▼                 ▼                      ▼                  │
│   ┌─────────────────────────────────────────────────────────────┐   │
│   │                    SQLite 数据库                              │   │
│   │                                                             │   │
│   │  companies     │ 持仓公司基本信息、分组、代码                   │   │
│   │  prices        │ 日级股价、市值、成交量                        │   │
│   │  financials    │ 季度财务数据（营收、利润、FCF等）              │   │
│   │  indicators    │ 计算后的关键指标（PE、PB、ROE等）             │   │
│   │  alerts        │ 预警线设置和触发记录                          │   │
│   │  reports       │ 分析报告索引（路径、日期、类型、结论）          │   │
│   │  theses        │ 投资论点和可证伪条件追踪                      │   │
│   │  briefings     │ 晨报/会议纪要存档                            │   │
│   │  events        │ 事件日志（财报发布、新闻、预警）               │   │
│   └─────────────────────────────────────────────────────────────┘   │
│                                                                     │
│   定时任务：                                                         │
│   · 每日 18:00 (美股收盘后) 拉取最新股价和指标                        │
│   · 每日 06:00 检查是否有新财报/公告发布                              │
│   · 每周一 生成周报数据                                              │
│   · 财报季 自动触发深度分析                                          │
└─────────────────────────────────────────────────────────────────────┘
```

---

## 三、编排调度层详细设计

### 3.1 Coordinator Skill（总调度）

这是整个系统的"灵魂"——一个编排 skill，知道什么时候调用谁、按什么顺序、怎么汇总。

**核心职责：**
- 管理日常节奏（晨报、巡检、周报）
- 响应 CEO 指令（发起会议、追问、拍板）
- 协调四个角色的协作
- 汇总各角色输出，生成 CEO 可读的简报

### 3.2 晨报流程

```
┌─────────────────────────────────────────────────────────────────┐
│                    晨报生成流程（每日自动）                        │
└─────────────────────────────────────────────────────────────────┘

  06:00  数据刷新
         │  yfinance 拉取昨日收盘数据
         │  更新 prices + indicators 表
         │  检查是否有新财报/公告
         ▼
  06:30  风控巡检 (risk-controller)
         │  逐项检查预警线
         │  更新 theses 表中的可证伪条件状态
         │  生成巡检结果
         ▼
  07:00  各角色简报（并行）
         │
         ├─ 行业研究员：产业动态速递
         │    · 关注的产业有无重大新闻/政策
         │    · 关键行业指标变化（如半导体：SOX指数、WFE数据）
         │    · 产业链传导信号
         │
         ├─ 财务分析师：财务异动提醒
         │    · 有无新财报发布
         │    · 已发布财报的关键指标 vs 预期
         │    · 需要深入分析的标的
         │
         ├─ 估值分析师：估值变动提醒
         │    · 股价 vs 内在价值的距离变化
         │    · 安全边际显著变化的标的
         │    · 接近买入/卖出区间的标的
         │
         └─ 风控专员：风险日报
              · 预警扫描结果
              · 组合健康度
              · 今日需关注事件
         ▼
  07:30  晨报汇总 (coordinator)
         │  整合四个角色的简报
         │  按优先级排序（🔴 > 🟠 > 🟡 > 信息）
         │  生成 CEO 可读的一页纸晨报
         ▼
  08:00  CEO 打开看板
         看到今日晨报 + 指标看板 + 预警状态
```

**晨报输出格式：**

```markdown
# 📋 投资小组晨报 | 2026-07-20（周一）

## 🔴 需要您关注（{n}项）
1. **IBM Q2 财报将于 7/22 发布** — 风控提醒：V3.0 可证伪条件
   "Q2营收增速<3% CC"待验证。当前预期 +4.2% CC。
   → 建议：财报后触发 V3.1 快速分析。

## 🟠 值得注意（{n}项）
1. **半导体：台积电 6 月营收创历史新高** — 行业研究员：
   验证 AI 算力需求持续的论点。N2 预订情况良好。
   → 对持仓影响：TSM、ASML 正面。

## 🟡 信息更新（{n}项）
1. 美联储 7 月议息会议下周召开，市场预期维持不变。
2. ...

## 📊 组合快照
| 指标 | 数值 | 变化 |
|------|------|------|
| 组合总市值 | $XXX,XXX | +1.2% |
| 本周最大涨幅 | NVDA +4.3% | |
| 本周最大跌幅 | IBM -2.1% | |
| 预警状态 | 0🔴 1🟠 3🟡 | |

## 📅 本周关注
· 7/22 IBM Q2 财报
· 7/24 美联储议息
· 7/25 台积电 Q2 电话会
```

### 3.3 会议模式流程

```
┌─────────────────────────────────────────────────────────────────┐
│                    会议模式（CEO 发起）                           │
└─────────────────────────────────────────────────────────────────┘

  CEO: "分析一下比亚迪值不值得现在建仓"
         │
         ▼
  Phase 1: 分派研究（并行，各角色独立工作）
         │
         ├─ 行业研究员 → 新能源车产业链现状 + 比亚迪在链条中的位置
         │               竞争格局（vs 特斯拉、吉利、长安）
         │               产业政策影响
         │
         ├─ 财务分析师 → V3.1 财报趋势分析
         │               最近 8 季关键指标
         │               盈利质量 + 现金流
         │
         ├─ 估值分析师 → V3.0 深度估值
         │               DCF + 可比公司 + 反向 DCF
         │               安全边际判断
         │
         └─ 风控专员 → 风险评估
                      能力圈评估（是否在 CEO 能力圈内）
                      主要风险 + 压力测试
                      魔鬼代言人反方论证
         ▼
  Phase 2: 汇报（按顺序）
         │
         │  行业研究员先讲（大背景）
         │  → 财务分析师讲（数字说话）
         │  → 估值分析师讲（值多少钱）
         │  → 风控专员最后讲（泼冷水）
         ▼
  Phase 3: CEO 追问
         │
         │  CEO: "你说毛利率改善，但竞争这么激烈，能持续吗？"
         │  → 财务分析师 + 行业研究员联合回答
         │
         │  CEO: "如果特斯拉打价格战呢？"
         │  → 风控专员压力测试 + 估值分析师情景分析
         ▼
  Phase 4: 风控挑战（强制环节）
         │
         │  风控专员：事前验尸 + 五项反方论证
         │  "假设一年后亏损 40%，最可能的原因是..."
         ▼
  Phase 5: CEO 拍板
         │
         │  CEO: "建 5% 观察仓，分两批，止损 -15%"
         │  → 系统记录决策 + 设置预警线
         │  → 更新持仓清单
         │  → 风控建立监控台账
         ▼
  会议纪要存档
```

### 3.4 财报季自动流程

```
检测到新财报发布
    │
    ├─ 是否在关注列表中？
    │   ├─ 否 → 记录事件，不触发分析
    │   └─ 是 ↓
    │
    ├─ 快速扫描（5分钟内）
    │   · 营收/利润 vs 一致预期
    │   · 关键指标 vs 可证伪条件
    │   · 管理层指引变化
    │
    ├─ 是否触发可证伪条件？
    │   ├─ 是 → 🔴 立即通知 CEO + 触发完整分析
    │   └─ 否 → 进入正常分析队列
    │
    ├─ 触发 V3.1 财报趋势分析（自动）
    │   · 更新 8 季趋势
    │   · 业务归因
    │   · 红旗信号检查
    │
    ├─ 触发 V3.0 估值更新（如需要）
    │   · 更新财务预测
    │   · 重新计算内在价值
    │   · 安全边际变化
    │
    ├─ 风控更新
    │   · 更新可证伪条件状态
    │   · 调整预警线（如估值变化）
    │   · 组合影响评估
    │
    └─ 生成"财报特别版"晨报
        · 比日常晨报更详细
        · 包含分析结论和行动建议
```

### 3.5 预警流程

```
数据刷新 / 事件检测
    │
    ├─ 价格预警检查
    │   · 跌破关注线？→ 🟡 记录
    │   · 跌破警告线？→ 🟠 通知
    │   · 跌破行动线？→ 🔴 紧急通知
    │
    ├─ 事件预警检查（agent-reach 扫描新闻）
    │   · 管理层变动？
    │   · 监管行动？
    │   · 重大合同/诉讼？
    │
    ├─ 可证伪条件检查
    │   · 有新数据发布？
    │   · 条件状态变化？
    │
    └─ 触发 → 生成预警通知
        · 什么触发了
        · 当前值 vs 阈值
        · 影响评估
        · 建议动作
        · 是否需要召集"会议"
```

---

## 四、数据层详细设计

### 4.1 数据库 Schema

```sql
-- 公司基本信息
CREATE TABLE companies (
    id INTEGER PRIMARY KEY,
    ticker TEXT NOT NULL,          -- 股票代码
    name TEXT NOT NULL,            -- 公司名称
    name_en TEXT,                  -- 英文名
    market TEXT,                   -- 上市市场 (NYSE/NASDAQ/HKEX)
    sector TEXT,                   -- 行业分组
    group_name TEXT,               -- 用户分组 (七姐妹/半导体/中概股...)
    currency TEXT DEFAULT 'USD',   -- 报告货币
    is_holding BOOLEAN DEFAULT 0,  -- 是否持仓
    position_pct REAL,            -- 仓位比例
    cost_price REAL,              -- 成本价
    buy_date TEXT,                -- 买入日期
    thesis_summary TEXT,          -- 投资论点摘要
    report_path TEXT,             -- 最新 V3.0 报告路径
    created_at TEXT,
    updated_at TEXT
);

-- 日级股价数据
CREATE TABLE prices (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL,
    volume INTEGER,
    market_cap REAL,
    UNIQUE(company_id, date)
);

-- 季度财务数据
CREATE TABLE financials (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    period TEXT NOT NULL,          -- 如 '2026Q1'
    fiscal_year INTEGER,
    fiscal_quarter INTEGER,
    revenue REAL,
    gross_profit REAL,
    operating_income REAL,
    net_income REAL,
    fcf REAL,                      -- 自由现金流
    total_assets REAL,
    total_debt REAL,
    cash REAL,
    shares_diluted REAL,
    eps REAL,
    report_date TEXT,              -- 财报发布日期
    source TEXT,
    UNIQUE(company_id, period)
);

-- 计算后的关键指标
CREATE TABLE indicators (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    date TEXT NOT NULL,
    pe_ttm REAL,
    pb REAL,
    ps_ttm REAL,
    ev_ebitda REAL,
    roe REAL,
    roic REAL,
    gross_margin REAL,
    operating_margin REAL,
    fcf_yield REAL,
    debt_to_equity REAL,
    current_ratio REAL,
    revenue_growth_yoy REAL,
    eps_growth_yoy REAL,
    dividend_yield REAL,
    UNIQUE(company_id, date)
);

-- 预警设置和记录
CREATE TABLE alerts (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    alert_type TEXT,               -- price/fundamental/event/thesis
    level TEXT,                    -- yellow/orange/red
    condition_desc TEXT,           -- 条件描述
    threshold REAL,               -- 阈值
    current_value REAL,           -- 当前值
    status TEXT DEFAULT 'active', -- active/triggered/resolved
    triggered_at TEXT,
    resolved_at TEXT,
    created_at TEXT
);

-- 投资论点和可证伪条件追踪
CREATE TABLE theses (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    thesis_type TEXT,              -- bull/bear/falsifiable
    description TEXT,              -- 论点/条件描述
    monitor_indicator TEXT,        -- 监控指标
    monitor_source TEXT,           -- 数据来源
    check_frequency TEXT,          -- daily/weekly/quarterly/event
    status TEXT DEFAULT 'valid',   -- valid/pending/near/triggered/invalidated
    last_checked TEXT,
    last_value TEXT,
    notes TEXT,
    created_at TEXT,
    updated_at TEXT
);

-- 报告索引
CREATE TABLE reports (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    report_type TEXT,              -- v3_value/v3.1_financial/industry/risk
    title TEXT,
    file_path TEXT,
    period TEXT,                   -- 分析期间
    rating TEXT,                   -- 投资评级
    intrinsic_value REAL,         -- 内在价值
    current_price REAL,           -- 分析时股价
    safety_margin REAL,           -- 安全边际
    key_conclusion TEXT,          -- 一句话结论
    created_at TEXT
);

-- 晨报/会议纪要
CREATE TABLE briefings (
    id INTEGER PRIMARY KEY,
    briefing_type TEXT,            -- morning/meeting/flash/weekly
    date TEXT,
    title TEXT,
    content TEXT,                  -- Markdown 内容
    priority_items TEXT,          -- JSON: 需关注事项
    created_at TEXT
);

-- 事件日志
CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    company_id INTEGER,            -- 可为空（行业事件）
    event_type TEXT,               -- earnings/news/policy/alert/decision
    title TEXT,
    description TEXT,
    impact TEXT,                   -- positive/negative/neutral
    severity TEXT,                 -- high/medium/low
    source TEXT,
    event_date TEXT,
    created_at TEXT
);
```

### 4.2 数据刷新策略

| 数据类型 | 频率 | 方式 | 时间 |
|---------|------|------|------|
| 股价/市值 | 每日 | yfinance API | 美东 16:30 (收盘后) |
| 财务指标 | 每日计算 | 基于 prices + financials | 股价更新后 |
| 季度财务 | 事件驱动 | 检测财报发布 → agent-reach | 财报季 |
| 新闻/事件 | 每日 | agent-reach 扫描 | 晨报前 |
| 行业数据 | 每周/月 | agent-reach | 周一 |
| 可证伪条件 | 按频率 | 对照 theses 表 | 巡检时 |

### 4.3 公司分组（来自现有 公司分组清单.xlsx）

```
七姐妹：AAPL, MSFT, GOOG, AMZN, META, NVDA, TSLA
半导体：TSM, ASML, AMD, ARM, AVGO, INTC, MU, MRVL, ORCL, CRDO
中概股：BABA, PDD, BIDU, NTES, TCEHY, 1810.HK, 3690.HK, XPEV, PONY
软件股：CRM, NOW, SHOP, PLTR, APP, SNOW
加密货币：COIN, HOOD, CRCL
其他：000660.KS (SK海力士)
```

---

## 五、交互层设计

### 5.1 看板页面结构

```
┌─────────────────────────────────────────────────────────────────┐
│  企业价值投资分析台                                    2026-07-20  │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  [晨报] [看板] [会议] [预警] [报告库]                             │
│                                                                 │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  ┌─ 组合概览 ──────────────────────────────────────────────┐    │
│  │  总市值: $XXX,XXX  │  日涨跌: +1.2%  │  预警: 0🔴 1🟠  │    │
│  └─────────────────────────────────────────────────────────┘    │
│                                                                 │
│  ┌─ 持仓列表 ──────────────────────────────────────────────┐    │
│  │  公司 │ 代码 │ 仓位 │ 成本 │ 现价 │ 盈亏 │ 安全边际 │ 状态 │    │
│  │  ─────────────────────────────────────────────────────── │    │
│  │  苹果 │ AAPL │ 12% │ $180 │ $215 │ +19% │ 22%    │ ✅  │    │
│  │  台积电│ TSM  │ 10% │ $145 │ $178 │ +23% │ 18%    │ ✅  │    │
│  │  IBM  │ IBM  │  5% │ $210 │ $213 │ +1%  │ 14%    │ 🟡  │    │
│  │  ...  │      │     │      │      │      │        │     │    │
│  └─────────────────────────────────────────────────────────┘    │
│                                                                 │
│  ┌─ 指标趋势图 ────────────────────────────────────────────┐    │
│  │  [选择公司] [选择指标]                                    │    │
│  │                                                         │    │
│  │  📈 PE / PB / ROE / FCF Yield / 营收增速 ...            │    │
│  │  （8季趋势折线图）                                       │    │
│  └─────────────────────────────────────────────────────────┘    │
│                                                                 │
│  ┌─ 产业景气 ──────────────────────────────────────────────┐    │
│  │  半导体: 扩张期 ▲  │  AI算力: 强劲 ▲  │  新能源车: 平稳 → │    │
│  └─────────────────────────────────────────────────────────┘    │
│                                                                 │
│  ┌─ 可证伪条件追踪 ────────────────────────────────────────┐    │
│  │  IBM: Q2营收增速<3% CC  │ ⏳ 待验证 (7/22) │            │    │
│  │  TSM: N2良率<80%       │ ✅ 未触发        │            │    │
│  │  NVDA: 数据中心增速<20% │ ✅ 未触发        │            │    │
│  └─────────────────────────────────────────────────────────┘    │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

### 5.2 交互方式

| 场景 | 交互方式 | 说明 |
|------|---------|------|
| 看晨报 | 打开浏览器 | 每日自动生成，打开即看 |
| 看看板 | 打开浏览器 | 实时数据，可交互筛选 |
| 发起会议 | Codex 对话 | "帮我分析一下XX值不值得买" |
| 追问 | Codex 对话 | 在会议上下文中追问 |
| 拍板 | Codex 对话 | "建5%仓，止损-15%" → 系统记录 |
| 收到预警 | 系统通知 | macOS 通知 / 看板红色标记 |
| 查报告 | 报告库页面 | 按公司/类型/日期筛选 |

---

## 六、技术实现方案

### 6.1 技术栈

| 层 | 技术 | 理由 |
|----|------|------|
| 前端 | Next.js + TailwindCSS | 灵活、组件化、适合看板 |
| 图表 | ECharts | 金融图表支持好、中文友好 |
| 后端 | Python FastAPI | yfinance/pandas 生态、skill 兼容 |
| 数据库 | SQLite | 零运维、单用户够用 |
| 定时任务 | APScheduler | 轻量、Python 原生 |
| 智能体 | Codex + Skills | 已有成熟 skill，不重复造轮子 |
| 通知 | macOS osascript | 本地通知，简单直接 |

### 6.2 项目结构

```
企业价值投资分析台/
├── docs/
│   └── design/                    # 设计文档
├── backend/
│   ├── main.py                    # FastAPI 入口
│   ├── database/
│   │   ├── schema.sql             # 数据库 schema
│   │   ├── init_db.py             # 初始化
│   │   └── migrations/            # 迁移
│   ├── services/
│   │   ├── data_fetcher.py        # yfinance 数据拉取
│   │   ├── indicator_calc.py      # 指标计算
│   │   ├── alert_checker.py       # 预警检查
│   │   ├── scheduler.py           # 定时任务
│   │   └── notifier.py            # 通知
│   ├── api/
│   │   ├── companies.py           # 公司 CRUD
│   │   ├── prices.py              # 价格数据
│   │   ├── indicators.py          # 指标数据
│   │   ├── alerts.py              # 预警
│   │   ├── reports.py             # 报告索引
│   │   ├── briefings.py           # 晨报
│   │   └── theses.py              # 论点追踪
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── app/                   # Next.js pages
│   │   ├── components/
│   │   │   ├── Dashboard/         # 看板组件
│   │   │   ├── Briefing/          # 晨报组件
│   │   │   ├── Alerts/            # 预警组件
│   │   │   ├── Charts/            # 图表组件
│   │   │   └── Reports/           # 报告库组件
│   │   └── lib/                   # 工具函数
│   └── package.json
├── data/
│   └── analysis.db                # SQLite 数据库
├── scripts/
│   ├── init_companies.py          # 从 xlsx 导入公司列表
│   ├── backfill_prices.py         # 回填历史价格
│   └── import_reports.py          # 导入现有报告索引
└── README.md
```

### 6.3 最小闭环（Phase 1）

先跑通 3-5 家公司的完整流程：

**选择标准：**
- 有完整的 V3.0 + V3.1 报告
- 覆盖不同行业
- 包含持仓和非持仓

**建议首批：**
1. IBM（有 V3.0 + V3.1，即将发财报）
2. 台积电 TSM（有 V3.0 + V3.1，半导体核心）
3. ASML（有 V3.0，设备龙头）
4. 腾讯（有 V3.0，中概股代表）
5. NVDA（七姐妹代表）

**Phase 1 交付：**
- [x] 四个智能体 skill
- [ ] 数据管道（yfinance → SQLite）
- [ ] 基础看板（持仓列表 + 指标趋势）
- [ ] 预警检查（价格 + 可证伪条件）
- [ ] 晨报生成（手动触发）
- [ ] 报告索引（导入现有 132 份）

**Phase 2（验证后扩展）：**
- [ ] 定时自动化
- [ ] 会议模式 UI
- [ ] 产业景气看板
- [ ] 组合风险分析
- [ ] 扩展到全部 40 家

---

## 七、开放问题

1. **Codex 集成方式**：晨报生成是通过 Codex 定时任务触发，还是后端直接调 LLM API？
2. **知识库检索**：132 份报告如何做语义检索？向量数据库 vs 关键词索引？
3. **会议模式 UI**：是纯文字对话（Codex 内），还是需要一个"会议室"界面？
4. **数据可靠性**：yfinance 数据偶尔有缺失/错误，如何做数据校验？
5. **报告存储**：DOCX 报告存在本地文件系统，还是也入库？

---

*本文档为头脑风暴阶段的设计草案，待 CEO 审阅确认后进入实施规划。*
