-- ============================================================
-- 企业价值投资分析台 · 数据层 Schema
-- 核心原则：统一事实表（current_facts）是唯一权威数据源，
--          所有智能体读取同一份带时间戳的快照，杜绝数据打架。
-- ============================================================

PRAGMA foreign_keys = ON;

-- ── 公司主表 ──────────────────────────────────────────
CREATE TABLE IF NOT EXISTS companies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker          TEXT NOT NULL UNIQUE,           -- yfinance 代码（IBM / TSM / 0700.HK）
    name            TEXT NOT NULL,                  -- 中文名
    name_en         TEXT,                           -- 英文名
    market          TEXT,                           -- 市场 NYSE/NASDAQ/HKEX/KRX
    currency        TEXT DEFAULT 'USD',             -- 交易货币
    report_currency TEXT DEFAULT 'USD',             -- 财报报告货币（算PB需换算）
    sector          TEXT,                           -- 行业
    group_name      TEXT,                           -- 用户分组（七姐妹/半导体/中概股…）
    tracking_level  TEXT DEFAULT 'watch',           -- watch/coverage/holding/exited
    is_holding      INTEGER DEFAULT 0,              -- 是否持仓
    position_pct    REAL,                           -- 仓位比例
    cost_price      REAL,                           -- 成本价
    buy_date        TEXT,                           -- 买入日期
    thesis_summary  TEXT,                           -- 投资论点摘要
    report_path     TEXT,                           -- 最新 V3.0 报告路径
    created_at      TEXT DEFAULT (datetime('now','localtime')),
    updated_at      TEXT DEFAULT (datetime('now','localtime'))
);

-- ── 统一事实表：每家公司的最新权威快照（核心）──────────
-- 所有智能体读这里。snapshot_at 标明"数据截至何时"，解决一致性问题。
CREATE TABLE IF NOT EXISTS current_facts (
    company_id      INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
    -- 价格事实
    price           REAL,                           -- 最新收盘价
    price_date      TEXT,                           -- 价格所属日期
    currency        TEXT,                           -- 价格货币
    market_cap      REAL,                           -- 市值
    -- 估值指标
    pe_ttm          REAL,
    pb              REAL,
    ps_ttm          REAL,
    ev_ebitda       REAL,
    dividend_yield  REAL,
    -- 财务事实（最新季度）
    latest_quarter  TEXT,                           -- 如 2026Q2
    revenue         REAL,                           -- 营收
    revenue_yoy     REAL,                           -- 营收同比 %
    gross_margin    REAL,                           -- 毛利率 %
    operating_margin REAL,                          -- 营业利润率 %
    net_margin      REAL,                           -- 净利率 %
    fcf             REAL,                           -- 自由现金流
    roe             REAL,                           -- 净资产收益率 %
    roic            REAL,                           -- 投入资本回报率 %
    -- 元数据（一致性的关键）
    snapshot_at     TEXT DEFAULT (datetime('now','localtime')),  -- 数据快照时间戳
    source          TEXT DEFAULT 'yfinance',
    raw_json        TEXT                            -- 原始数据备份（可追溯）
);

-- ── 历史价格（日级）──────────────────────────────────
CREATE TABLE IF NOT EXISTS price_history (
    company_id  INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    date        TEXT NOT NULL,
    open        REAL, high REAL, low REAL, close REAL,
    volume      INTEGER,
    PRIMARY KEY (company_id, date)
);

-- ── 历史财务（季度）──────────────────────────────────
CREATE TABLE IF NOT EXISTS financial_history (
    company_id  INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    period      TEXT NOT NULL,                      -- 2026Q2
    revenue         REAL,
    gross_profit    REAL,
    operating_income REAL,
    net_income      REAL,
    fcf             REAL,
    total_assets    REAL,
    total_debt      REAL,
    cash            REAL,
    gross_margin    REAL,
    operating_margin REAL,
    net_margin      REAL,
    roe             REAL,
    roic            REAL,
    report_date     TEXT,
    PRIMARY KEY (company_id, period)
);

-- ── 数据拉取日志（追踪每次刷新，便于排查）──────────────
CREATE TABLE IF NOT EXISTS fetch_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    fetched_at  TEXT DEFAULT (datetime('now','localtime')),
    data_type   TEXT,                               -- price/financial/full
    status      TEXT,                               -- success/error
    message     TEXT
);

-- ── 常用索引 ─────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_price_hist_co ON price_history(company_id, date);
CREATE INDEX IF NOT EXISTS idx_fin_hist_co   ON financial_history(company_id, period);
CREATE INDEX IF NOT EXISTS idx_companies_grp ON companies(group_name);

-- ── 报告索引（关联公司，记录已有的分析报告/原始财报）────────
CREATE TABLE IF NOT EXISTS reports (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id      INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    report_type     TEXT,        -- value_investment/financial_trend/industry/technical/earnings_source/other
    title           TEXT,
    file_path       TEXT,
    period          TEXT,        -- 如 2026Q1
    rating          TEXT,        -- 投资评级（待从报告提取）
    intrinsic_value REAL,        -- 内在价值（待提取）
    current_price   REAL,
    safety_margin   REAL,
    key_conclusion  TEXT,        -- 一句话结论（待提取）
    review_status   TEXT DEFAULT 'approved',  -- 审阅状态：pending待审阅/approved已回灌/discarded已丢弃（历史默认approved）
    result_path     TEXT,        -- 结构化 JSON 边车路径（data/results/{job}.json）
    job_id          TEXT,        -- 关联 analysis_jobs.id
    task_type       TEXT,        -- 任务类型（回灌路由用）
    created_at      TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_reports_co ON reports(company_id);

-- ── 分析任务（编排管道：跟踪每次智能体分析）──────────────
CREATE TABLE IF NOT EXISTS analysis_jobs (
    id           TEXT PRIMARY KEY,            -- job_id (uuid)
    ticker       TEXT NOT NULL,
    task_type    TEXT NOT NULL,               -- value_investment/financial_trend/risk/meeting
    status       TEXT DEFAULT 'pending',      -- pending/running/done/error
    result_path  TEXT,                        -- data/results/{id}.json
    report_path  TEXT,                        -- DOCX 报告路径
    error        TEXT,
    created_at   TEXT DEFAULT (datetime('now','localtime')),
    finished_at  TEXT
);

-- ── 估值叠加（V3.0 分析产出的估值结论，替代原型写死的 V30_OVERLAY）──
CREATE TABLE IF NOT EXISTS valuations (
    company_id        INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
    rating            TEXT,                   -- 投资评级
    rating_confidence TEXT,                   -- 置信度
    intrinsic_value   REAL,                   -- 内在价值
    value_low         REAL,                   -- 悲观
    value_high        REAL,                   -- 乐观
    prob_weighted_value REAL,                 -- 概率加权
    safety_margin     REAL,                   -- 安全边际 %
    wacc              REAL,
    currency          TEXT,
    key_conclusion    TEXT,                   -- 一句话结论
    source_job        TEXT,
    analyzed_at       TEXT,
    updated_at        TEXT DEFAULT (datetime('now','localtime'))
);

-- ── 投资论点 / 可证伪条件（结构化，演练缺口#3：风控直接读取）──
CREATE TABLE IF NOT EXISTS theses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id      INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    thesis_type     TEXT,                     -- bull/bear/falsifiable
    condition       TEXT,                     -- 可证伪条件描述
    indicator       TEXT,                     -- 监控指标
    threshold       TEXT,                     -- 阈值
    check_frequency TEXT,                     -- 检查频率
    status          TEXT DEFAULT 'valid',     -- valid/pending/near/triggered/invalidated
    source_job      TEXT,
    created_at      TEXT DEFAULT (datetime('now','localtime')),
    updated_at      TEXT DEFAULT (datetime('now','localtime'))
);

-- ── 催化剂（分析报告回灌 + 晨报催化剂板块）──────────────
CREATE TABLE IF NOT EXISTS catalysts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER REFERENCES companies(id) ON DELETE CASCADE,  -- NULL=市场/宏观级
    date       TEXT,             -- 催化事件日期
    event      TEXT,             -- 事件描述
    direction  TEXT,             -- 正面/负面/中性
    source_job TEXT,
    triggered_job TEXT,            -- 自动触发分析后的 job_id（防重复触发）
    created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_catalysts_date ON catalysts(date);

-- ── 晨报 / 会议纪要 ──────────────────────────────
CREATE TABLE IF NOT EXISTS briefings (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    briefing_type  TEXT,        -- morning/meeting/flash/weekly
    date           TEXT,
    title          TEXT,
    content        TEXT,        -- 完整 briefing JSON
    priority_items TEXT,        -- JSON: 需关注事项
    created_at     TEXT DEFAULT (datetime('now','localtime'))
);

-- ── 产业→公司结构化交接（演练缺口#2：行业研究员产出，公司分析读取）──
CREATE TABLE IF NOT EXISTS industry_context (
    company_id             INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
    industry               TEXT,    -- 所属产业
    sentiment              TEXT,    -- 景气状态：扩张/复苏/筑底/收缩
    sentiment_detail       TEXT,    -- 景气说明
    chain_position         TEXT,    -- 公司在产业链中的位置
    transmission_direction TEXT,    -- 传导方向：正面/负面/中性
    transmission_strength  TEXT,    -- 传导强度：强/中/弱
    transmission_lag       TEXT,    -- 传导时滞
    transmission_path      TEXT,    -- 传导路径描述
    bottleneck             TEXT,    -- 当前瓶颈
    key_indicators         TEXT,    -- 关键产业指标（JSON 数组）
    industry_thesis        TEXT,    -- 产业级核心判断
    industry_risks         TEXT,    -- 产业级风险（JSON 数组）
    source_job             TEXT,
    updated_at             TEXT DEFAULT (datetime('now','localtime'))
);

-- ── 智能体群聊会议 ──────────────────────────────
CREATE TABLE IF NOT EXISTS meetings (
    id         TEXT PRIMARY KEY,
    topic      TEXT,
    ticker     TEXT,
    phase      TEXT DEFAULT 'round1',   -- round1/debate/closing/done
    status     TEXT DEFAULT 'active',   -- active/done
    summary    TEXT,
    decision   TEXT,
    decision_status TEXT,        -- pending待确认/approved已回灌/discarded已丢弃（反馈5.8）
    created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS meeting_messages (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id   TEXT REFERENCES meetings(id) ON DELETE CASCADE,
    seq          INTEGER,
    speaker_role TEXT,      -- moderator/industry/financial/valuation/risk/ceo
    speaker_name TEXT,
    content      TEXT,
    created_at   TEXT DEFAULT (datetime('now','localtime'))
);

-- ============================================================
-- 产业追踪与传导（Phase 1：产业管理 + 链条地图）
-- 设计文档：docs/design/2026-07-26-产业追踪与传导设计.md
-- ============================================================

-- ── 产业主表（用户管理：我追踪哪些产业）──────────────────
CREATE TABLE IF NOT EXISTS industries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,       -- 半导体、AI算力、云计算
    scope       TEXT,                       -- 覆盖范围描述
    status      TEXT DEFAULT 'active',      -- active / archived
    created_at  TEXT DEFAULT (datetime('now','localtime')),
    updated_at  TEXT DEFAULT (datetime('now','localtime'))
);

-- ── 产业档案（每次分析/导入产生一个版本）────────────────
CREATE TABLE IF NOT EXISTS industry_profiles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    industry_id     INTEGER NOT NULL REFERENCES industries(id) ON DELETE CASCADE,
    mode            TEXT NOT NULL,          -- initiation / monthly / flash / import
    source_path     TEXT,                   -- 导入时的原始文件路径
    analyzed_at     TEXT,                   -- 分析日期
    sentiment       TEXT,                   -- 扩张/复苏/筑底/收缩
    cycle_position  TEXT,                   -- 周期位置描述
    thesis          TEXT,                   -- 一句话核心论点
    falsifiable     TEXT,                   -- 可证伪条件（JSON 数组）
    key_indicators  TEXT,                   -- 关键指标（JSON: [{name, type, current}]）
    report_markdown TEXT,                   -- 完整报告全文
    created_at      TEXT DEFAULT (datetime('now','localtime'))
);

-- ── 链条（一个产业可以有多条子链）──────────────────────
CREATE TABLE IF NOT EXISTS industry_chains (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    industry_id     INTEGER NOT NULL REFERENCES industries(id) ON DELETE CASCADE,
    chain_name      TEXT NOT NULL,          -- "AI算力链" / "手机链"
    description     TEXT,
    is_primary      INTEGER DEFAULT 0,     -- 是否主链
    created_at      TEXT DEFAULT (datetime('now','localtime')),
    updated_at      TEXT DEFAULT (datetime('now','localtime')),
    UNIQUE(industry_id, chain_name)
);

-- ── 链条节点 ──────────────────────────────────────────
CREATE TABLE IF NOT EXISTS chain_nodes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chain_id    INTEGER NOT NULL REFERENCES industry_chains(id) ON DELETE CASCADE,
    node_name   TEXT NOT NULL,
    layer       TEXT,                       -- 上游/中游/下游/终端
    node_order  INTEGER,
    description TEXT,
    UNIQUE(chain_id, node_name)
);

-- ── 链条连接（传导关系）────────────────────────────────
CREATE TABLE IF NOT EXISTS chain_edges (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chain_id        INTEGER NOT NULL REFERENCES industry_chains(id) ON DELETE CASCADE,
    from_node_id    INTEGER NOT NULL REFERENCES chain_nodes(id) ON DELETE CASCADE,
    to_node_id      INTEGER NOT NULL REFERENCES chain_nodes(id) ON DELETE CASCADE,
    mechanism       TEXT,                   -- 产能约束/价格传导/订单拉动/技术依赖/政策管制
    normal_lag      TEXT,                   -- "1-2季度"
    strength        TEXT,                   -- 强/中/弱
    note            TEXT,
    UNIQUE(chain_id, from_node_id, to_node_id)
);

-- ── 节点玩家（公司映射）────────────────────────────────
CREATE TABLE IF NOT EXISTS node_players (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id         INTEGER NOT NULL REFERENCES chain_nodes(id) ON DELETE CASCADE,
    company_id      INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    company_name    TEXT NOT NULL,
    ticker          TEXT,
    market_share    TEXT,
    role_note       TEXT,
    UNIQUE(node_id, ticker)
);

-- ============================================================
-- 产业追踪与传导（Phase 3：扰动事件 + 传导记录）
-- ============================================================

-- ── 扰动事件（改变链条上某节点供需/价格/产能的事件）────
CREATE TABLE IF NOT EXISTS transmission_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    industry_id     INTEGER NOT NULL REFERENCES industries(id) ON DELETE CASCADE,
    node_id         INTEGER REFERENCES chain_nodes(id) ON DELETE SET NULL,
    event_date      TEXT,
    title           TEXT NOT NULL,
    description     TEXT,
    source          TEXT,                   -- 晨报/新闻/财报/催化剂/手动
    status          TEXT DEFAULT 'active',  -- active/monitoring/resolved/noise
    created_at      TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_transmission_events_status ON transmission_events(status);

-- ── 传导记录（事件沿链条传到具体公司的推理记录）────────
CREATE TABLE IF NOT EXISTS transmission_records (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id            INTEGER NOT NULL REFERENCES transmission_events(id) ON DELETE CASCADE,
    chain_id            INTEGER NOT NULL REFERENCES industry_chains(id) ON DELETE CASCADE,
    -- 传导路径（经过的节点 ID 序列）
    path_nodes          TEXT,               -- JSON: [3,5,7,9]
    -- 影响目标
    target_company_id   INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    target_node_id      INTEGER REFERENCES chain_nodes(id) ON DELETE SET NULL,
    -- 传导判断
    direction           TEXT,               -- 正面/负面/中性
    strength            TEXT,               -- 强/中/弱
    lag                 TEXT,               -- 预计时滞
    mechanism           TEXT,               -- 传导机制
    hedge               TEXT,               -- 对冲/替代因素
    -- 生命周期
    status              TEXT DEFAULT 'predicted',  -- predicted/confirming/confirmed/faded/falsified
    predicted_at        TEXT DEFAULT (datetime('now','localtime')),
    resolved_at         TEXT,
    resolution_note     TEXT,
    -- 行动含义
    action_hint         TEXT
);
CREATE INDEX IF NOT EXISTS idx_transmission_records_status ON transmission_records(status);
CREATE INDEX IF NOT EXISTS idx_transmission_records_company ON transmission_records(target_company_id);
