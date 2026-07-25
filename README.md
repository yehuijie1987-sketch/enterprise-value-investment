# 企业价值投资分析台

一个「**CEO + 4 个 AI 智能体投资小组**」协作的价值投资分析平台。你扮演 CEO，四个智能体（行业研究员 / 财务分析师 / 估值分析师 / 风控专员）像真实投资团队一样分工研究、群聊辩论、汇报决议，帮你做深度价值投资分析、财报趋势追踪、产业研判与风险控制。

- **深度分析 + 财报趋势**：直连大模型 API，遵循内置的 V3.0 价值投资 / V3.1 财报趋势 / V1.0 产业追踪分析框架，产出可验证的中文 DOCX 研究报告。
- **关键指标看板**：统一事实表驱动，持仓脉搏、八季财务趋势、估值与安全边际、催化剂日历。
- **智能体群聊会议**：四智能体依次陈述 → 交叉辩论 → 风控挑战 → CEO 拍板，决议自动回灌系统。
- **自动化**：晨报（07:00）/ 周报（周日 20:00）/ 财报到期自动触发分析 / macOS 通知 / PWA / 局域网访问。

---

## 快速开始（新机器 3 步跑起来）

```bash
# 1. 克隆
git clone https://github.com/yehuijie1987-sketch/enterprise-value-investment.git
cd enterprise-value-investment

# 2. 一键安装（建虚拟环境 + 装依赖 + 初始化数据库 + 导入核心公司）
./setup.sh

# 3. 配置大模型密钥（AI 功能必需）
cp .env.example .env
#    编辑 .env，填入你的 DASHSCOPE_API_KEY（见下文「获取 API key」）

# 4. 启动
./start.sh
#    浏览器打开 http://127.0.0.1:8000/
```

> 想拉到实时行情/财务数据，启动前先跑数据初始化（见下文，需联网）。

---

## 详细安装

### 环境要求
- Python 3.10+
- 联网（安装依赖、拉取 yfinance 数据、调用大模型 API）

### 获取大模型 API key
系统直连**阿里云百炼（DashScope）**，OpenAI 兼容协议：
1. 打开 [阿里云百炼控制台](https://bailian.console.aliyun.com/) → 「API-KEY 管理」→ 创建 API-KEY。
2. 把 key 填进 `.env` 的 `DASHSCOPE_API_KEY`。
3. 默认接入地址与模型（`LLM_BASE_URL` / `LLM_MODEL_*`）已在 `.env.example` 配好，一般无需改动；如用其他 OpenAI 兼容服务，自行修改即可。

> 没有 key 也能启动看界面，但所有 AI 分析 / 会议 / 产业研判功能不可用。

### 数据初始化（可选但推荐，需联网）
`setup.sh` 已建好空库并导入 5 家核心公司（IBM / TSM / ASML / NVDA / TCEHY）。要拉取实时数据：

```bash
.venv/bin/python scripts/fetch_facts.py          # 拉最新股价/估值/财务 → 统一事实表
.venv/bin/python scripts/backfill_financials.py  # 回填多季度财务历史（看板八季趋势）
```

- **添加更多公司**：用 `scripts/add_company.py`，或直接在系统里操作。
- **刷新全部数据**：`.venv/bin/python scripts/refresh_all.py`（等价于后端 `POST /api/refresh`）。
- **迁移已有数据**：也可直接拷贝你现有的 `data/analysis.db` 到本项目 `data/` 下（该文件被 gitignore，不随仓库分发）。

---

## 四个智能体的分工

| 智能体 | 职责 | 遵循框架 |
|--------|------|----------|
| 行业研究员 | 产业景气、产业链位置、需求传导、竞争格局 | `backend/frameworks/industry_V1.0.md` |
| 财务分析师 | 营收/利润趋势、毛利率、现金流、盈利质量 | `backend/frameworks/financial_trend_V3.1.md` |
| 估值分析师 | PE/PB/ROE、内在价值、安全边际、贵不贵 | `backend/frameworks/value_investment_V3.0.md` |
| 风控专员 | 专挑风险、反驳乐观、压力测试、可证伪条件（反对派） | 工具调用 + 风险框架 |

> 分析框架已**内置在仓库** `backend/frameworks/`，随代码分发——这是本系统可在任意机器运行的关键。若本机 `~/.codex/skills/` 存在同名框架，会优先用仓库版。

---

## 项目结构

```
├── backend/
│   ├── main.py              # FastAPI 入口（API + 页面托管 + 定时任务）
│   ├── database/            # schema.sql（14 张表）+ db.py
│   ├── frameworks/          # ★ 内置分析框架（可移植关键）
│   └── services/            # 编排管道 / 会议引擎 / 产业分析 / LLM 客户端 / 晨报…
├── prototypes/              # 前端单页（晨报指挥中心，由后端实时托管）
├── scripts/                 # 数据初始化/刷新/导入脚本
├── reports/                 # 生成的 DOCX 研究报告
├── data/                    # 数据库（gitignore，不分发）
├── setup.sh                 # 一键安装
├── start.sh                 # 启动服务（0.0.0.0:8000，支持局域网）
├── .env.example             # 环境变量模板
└── requirements.txt → backend/requirements.txt
```

---

## 部署上线（方向）

当前为本地/局域网单机部署。若要公网或独立应用部署，建议：
- **Web 部署**：把 FastAPI 服务放到服务器（uvicorn/gunicorn + 反向代理），配 HTTPS；`.env` 在服务器配置；数据库可换 PostgreSQL（当前为 SQLite）。
- **安全**：务必不要泄露 `.env`；公开仓库注意 `reports/` 内的分析内容是否适合公开。
- **多用户**：当前为单用户设计，多用户需加认证与会话隔离。

---

## 常见问题

**Q: 启动后界面是空的 / 没有数据？**
A: 数据库是空的。先跑「数据初始化」拉数据，或拷贝已有的 `data/analysis.db`。

**Q: 点「发起分析」报错「未配置 LLM API key」？**
A: 没配 `.env`。`cp .env.example .env` 并填入 `DASHSCOPE_API_KEY`。

**Q: 分析质量不高 / 像丢了方法论？**
A: 检查 `backend/frameworks/` 下三个框架文件是否完整（应随仓库一起克隆）。

**Q: yfinance 拉数据失败？**
A: 免费源偶发限流，重试即可；部分 ADR 的 PB/ROE 字段已在数据层做校正。
