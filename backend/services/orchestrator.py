# -*- coding: utf-8 -*-
"""编排器：把指令中心的分析请求，变成 codex exec 调用智能体 skill，
跑完后解析结构化 JSON 边车文件，回灌数据库（valuations/theses/reports）。

这是 Phase 2 的核心——让"确认发起"真正调度智能体跑分析。
"""
import json
import re
import shutil
import subprocess
import threading
import datetime
import uuid
from pathlib import Path

from database.db import get_conn
from services import notifier
from services import llm_client
try:
    from duckduckgo_search import DDGS
except Exception:
    DDGS = None

# 分析框架：优先用仓库内置（可移植，随代码分发），兜底 ~/.codex/skills（本机开发）
FRAMEWORK_DIR = Path(__file__).resolve().parent.parent / "frameworks"
FRAMEWORK_FILES = {
    "value_investment": "value_investment_V3.0.md",
    "financial_trend": "financial_trend_V3.1.md",
}
_LEGACY_FRAMEWORK_PATHS = {
    "value_investment": Path.home() / ".codex/skills/value-investment-analyst/references/价值投资分析框架_V3.0_完整版.md",
    "financial_trend": Path.home() / ".codex/skills/financial-analyst/references/财报趋势深度解读_Prompt_V3.1.md",
}


def _load_framework(task_type):
    """加载分析框架 markdown：优先仓库内置，兜底 ~/.codex/skills。"""
    candidates = []
    if task_type in FRAMEWORK_FILES:
        candidates.append(FRAMEWORK_DIR / FRAMEWORK_FILES[task_type])
    legacy = _LEGACY_FRAMEWORK_PATHS.get(task_type)
    if legacy:
        candidates.append(legacy)
    for path in candidates:
        try:
            if path.exists():
                return path.read_text(encoding="utf-8")
        except Exception:
            continue
    return ""


def _fetch_rich_data(ticker):
    """从 yfinance 实时拉取深度分析所需的完整真实数据（5季利润表/资产负债/现金流/分析师目标价/机构评级）。
    每项独立容错，单项失败不影响整体。返回格式化文本，供智能体写出数据扎实的报告。"""
    import yfinance as yf
    lines = []
    try:
        t = yf.Ticker(ticker)
    except Exception as e:
        return f"（yfinance 连接失败：{str(e)[:60]}）"

    def val(df, key, col=0):
        try:
            if df is not None and key in df.index:
                v = df.iloc[df.index.get_loc(key), col]
                if v is not None and str(v) not in ("nan", "None", ""):
                    return float(v)
        except Exception:
            pass
        return None

    def yi(v):
        return f"{v/1e8:.1f}亿" if v is not None else "—"

    # 1. 市场数据（52周区间/市值）
    try:
        fi = t.fast_info
        lp = getattr(fi, "last_price", None); lo = getattr(fi, "year_low", None)
        hi = getattr(fi, "year_high", None); mc = getattr(fi, "market_cap", None)
        if lp:
            mc_s = (f"{mc/1e12:.2f}万亿" if mc and mc > 1e12 else (f"{mc/1e9:.0f}B" if mc else "—"))
            lines.append(f"【市场数据】现价 {lp:.2f} ｜ 52周区间 {lo:.2f}–{hi:.2f} ｜ 市值 {mc_s}")
    except Exception:
        pass

    # 2. 完整季度利润表（最近5季）
    try:
        qi = t.quarterly_income_stmt
        if qi is not None and not qi.empty:
            n = min(5, qi.shape[1])
            dates = [str(qi.columns[i])[:10] for i in range(n)]
            lines.append(f"【季度利润表 · 最近{n}季（金额单位：亿；EPS：元）】")
            lines.append("  指标 \\ 季度 | " + " | ".join(dates))
            for label, key, div in [("营业收入", "Total Revenue", 1e8), ("毛利", "Gross Profit", 1e8),
                                    ("营业利润", "Operating Income", 1e8), ("净利润", "Net Income", 1e8),
                                    ("摊薄EPS", "Diluted EPS", 1)]:
                if key in qi.index:
                    vals = []
                    for i in range(n):
                        v = val(qi, key, i)
                        vals.append(f"{v/div:.1f}" if v is not None else "—")
                    lines.append(f"  {label} | " + " | ".join(vals))
            # 毛利率/净利率
            if "Total Revenue" in qi.index and "Gross Profit" in qi.index:
                gm, nm = [], []
                for i in range(n):
                    rev = val(qi, "Total Revenue", i); gp = val(qi, "Gross Profit", i); ni = val(qi, "Net Income", i)
                    gm.append(f"{gp/rev*100:.1f}%" if (rev and gp is not None) else "—")
                    nm.append(f"{ni/rev*100:.1f}%" if (rev and ni is not None) else "—")
                lines.append(f"  毛利率 | " + " | ".join(gm))
                lines.append(f"  净利率 | " + " | ".join(nm))
    except Exception as e:
        lines.append(f"（利润表获取失败：{str(e)[:50]}）")

    # 3. 资产负债表（最新季）
    try:
        qb = t.quarterly_balance_sheet
        if qb is not None and not qb.empty:
            cash = val(qb, "Cash And Cash Equivalents")
            if cash is None:
                cash = val(qb, "Cash Cash Equivalents And Short Term Investments")
            debt = val(qb, "Total Debt"); eq = val(qb, "Stockholders Equity"); assets = val(qb, "Total Assets")
            net = (cash - debt) if (cash is not None and debt is not None) else None
            lines.append(f"【资产负债表 · 最新季】现金 {yi(cash)} ｜ 总债务 {yi(debt)} ｜ 净现金 {yi(net)} ｜ 股东权益 {yi(eq)} ｜ 总资产 {yi(assets)}")
    except Exception as e:
        lines.append(f"（资产负债表获取失败：{str(e)[:50]}）")

    # 4. 现金流（近4季合计≈TTM）
    try:
        qc = t.quarterly_cashflow
        if qc is not None and not qc.empty:
            n = min(4, qc.shape[1])
            def sumn(key):
                if key not in qc.index:
                    return None
                s = 0.0; cnt = 0
                for i in range(n):
                    v = val(qc, key, i)
                    if v is not None:
                        s += v; cnt += 1
                return s if cnt > 0 else None
            ocf = sumn("Operating Cash Flow"); capex = sumn("Capital Expenditure"); fcf = sumn("Free Cash Flow")
            buy = sumn("Repurchase Of Capital Stock"); div = sumn("Cash Dividends Paid")
            lines.append(f"【现金流 · 近4季合计≈TTM】经营现金流 {yi(ocf)} ｜ 资本开支 {yi(capex)} ｜ 自由现金流 {yi(fcf)} ｜ 回购 {yi(buy)} ｜ 分红 {yi(div)}")
    except Exception as e:
        lines.append(f"（现金流获取失败：{str(e)[:50]}）")

    # 5. 分析师目标价
    try:
        apt = t.analyst_price_targets
        if apt and apt.get("mean"):
            lines.append(f"【分析师目标价】均值 {apt.get('mean'):.1f} ｜ 中位 {apt.get('median'):.1f} ｜ 区间 {apt.get('low'):.1f}–{apt.get('high'):.1f} ｜ 现价 {apt.get('current'):.1f}")
    except Exception:
        pass

    # 6. 机构评级分布
    try:
        rec = t.recommendations
        if rec is not None and not rec.empty:
            r = rec.iloc[-1]
            lines.append(f"【机构评级分布 · 最新】强烈买入 {int(r.get('strongBuy',0))} ｜ 买入 {int(r.get('buy',0))} ｜ 持有 {int(r.get('hold',0))} ｜ 卖出 {int(r.get('sell',0))} ｜ 强烈卖出 {int(r.get('strongSell',0))}")
    except Exception:
        pass

    return "\n".join(lines) if lines else ""


def _gather_company_context_full(ticker):
    """深度分析用的公司上下文（含近四季财务）。"""
    conn = get_conn()
    co = conn.execute("SELECT * FROM companies WHERE ticker=?", (ticker,)).fetchone()
    if not co:
        conn.close()
        return f"公司 {ticker} 不在追踪列表。", None
    cid = co["id"]
    f = conn.execute("SELECT * FROM current_facts WHERE company_id=?", (cid,)).fetchone()
    fins = conn.execute("""SELECT period,revenue,gross_margin,operating_margin,net_margin,roe
        FROM financial_history WHERE company_id=? ORDER BY period DESC LIMIT 4""", (cid,)).fetchall()
    conn.close()
    lines = [f"公司：{co['name']}（{ticker}，{co['group_name']}，报告币种 {co['report_currency']}）"]
    if f:
        lines.append(f"现价 {f['price']} {f['currency']} | PE {f['pe_ttm']} | PB {f['pb']} | ROE {f['roe']}% | 毛利率 {f['gross_margin']}% | 市值 {round((f['market_cap'] or 0)/1e9,1)}B")
    if fins:
        lines.append("近四季：" + "；".join(f"{r['period']}营收{round(r['revenue']/1e8,1) if r['revenue'] else '?'}亿/毛利{r['gross_margin']}%/净利{r['net_margin']}%" for r in fins))
    # 新版：从产业链条地图读取（替代旧 industry_context 表）
    try:
        from services.industry_tracking import get_company_industry_context, get_company_transmissions
        positions = get_company_industry_context(cid)
        for cp in (positions or []):
            lines.append(f"产业链位置：{cp['industry_name']} / {cp['chain_name']} / {cp['node_name']}（市占{cp.get('market_share','')}）")
        signals = get_company_transmissions(cid, active_only=True)
        for s in (signals or [])[:3]:
            lines.append(f"⚡传导信号：[{s['industry_name']}] {s['event_title']} → {s['direction']}/{s['strength']}（{s.get('action_hint','')}）")
    except ImportError:
        pass
    # 实时拉取 yfinance 完整财务数据（真实值，报告应优先引用这些具体数字）
    try:
        rich = _fetch_rich_data(ticker)
        if rich:
            lines.append("── 以下为 yfinance 实时拉取的完整财务数据（真实值，撰写报告请优先引用这些具体数字，避免笼统估算）──")
            lines.append(rich)
    except Exception as e:
        print(f"[数据] {ticker} yfinance 补充数据失败：{str(e)[:60]}")
    return "\n".join(lines), co['name']


# 产业→公司交接结构化契约
HANDOFF_SCHEMA = {
    "ticker": "公司代码", "industry": "所属产业",
    "sentiment": "景气状态：扩张/复苏/筑底/收缩", "sentiment_detail": "景气说明",
    "chain_position": "公司在产业链中的位置",
    "transmission_direction": "传导方向：正面/负面/中性",
    "transmission_strength": "传导强度：强/中/弱", "transmission_lag": "传导时滞",
    "transmission_path": "传导路径", "bottleneck": "当前瓶颈",
    "key_indicators": [{"name": "指标名", "current": "当前值", "signal": "领先/同步/滞后"}],
    "industry_thesis": "产业级核心判断", "industry_risks": ["产业风险1", "产业风险2"],
    "analyzed_at": "YYYY-MM-DD",
}


def risk_analyze_direct(ticker):
    """风险评估（tool calling 多轮研究）：压力测试 + 魔鬼代言人 + 可证伪条件。"""
    ctx, name = _gather_company_context_full(ticker)
    schema_json = json.dumps(RESULT_SCHEMA, ensure_ascii=False, indent=1)
    system = f"""你是投资小组的【风控专员】，是团队的反对派。请充分使用工具（web_search 查风险因素/最新负面信息、get_company_financials 查财务、get_industry_context 查产业风险）做深入风险评估，多轮求证。"""
    user = f"""【风险评估任务】对 {name}（{ticker}）做风险评估。
【公司数据】
{ctx}

【任务】
1. 压力测试：温和回调/中度危机/重度危机三情景，估算各情景下行空间。
2. 魔鬼代言人：5 条尖锐反方论证 + 事前验尸（假设一年后亏损40%，最可能原因）。
3. 可证伪条件：列出需监控的指标 + 触发阈值。
4. 风控结论：风险等级 + 仓位约束建议。

请调用工具查询最新风险因素和负面信息。研究充分后，按以下两部分格式输出最终回复：

【第一部分·报告原文】撰写一份数据扎实、论述深入的完整风险评估报告（Markdown 格式），目标 6000 汉字以上，包含：一、压力测试（温和回调/中度危机/重度危机三情景，结合真实估值数据详述各情景下行空间）；二、魔鬼代言人（5条尖锐反方论证 + 事前验尸）；三、可证伪条件台账（指标+阈值+检查频率）；四、风控结论与仓位约束建议。要求：优先引用上方 yfinance 真实财务数据（估值/现金流/债务/盈利能力）支撑风险判断；引用外部信息标注来源；多用表格；逐节充分论述，拒绝套话。
【第二部分·结构化结论】在报告最末尾用 ```json 代码块输出结构化结论（重点填 rating/main_risks/falsifiable_conditions/key_conclusion）：
{schema_json}

务必：先完整报告正文，再以 ```json 结论代码块收尾。"""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    try:
        text = llm_client.chat_with_tools(messages, ANALYSIS_TOOLS, _execute_tool,
                                          tier="strong", temperature=0.4, max_tokens=12000, max_iterations=10)
        return _extract_report_and_json(text)
    except Exception as e:
        print(f"[风控] {ticker} tool calling 失败，回退单次搜索：{str(e)[:60]}")
        text = llm_client.chat(user, tier="strong", system=system, web_search=True, temperature=0.4, max_tokens=12000)
        return _extract_report_and_json(text)


def industry_handoff_direct(ticker):
    """产业→公司交接（tool calling 多轮研究）：产业景气 + 产业链定位 + 传导。"""
    ctx, name = _gather_company_context_full(ticker)
    schema_json = json.dumps(HANDOFF_SCHEMA, ensure_ascii=False, indent=1)
    system = f"""你是投资小组的【行业研究员】。请充分使用工具（web_search 查产业数据/政策/技术进展、get_company_financials 查公司、get_industry_context 查已有产业判断）做深入产业分析，多轮求证。"""
    user = f"""【产业交接任务】对 {name}（{ticker}）所属产业做结构化交接分析。
【公司数据】
{ctx}

【任务】分析该公司所属产业：产业景气状态、公司在产业链中的位置、产业需求如何传导到该公司（方向/强度/时滞/路径）、当前瓶颈、关键产业指标、产业级核心判断与风险。

请调用工具查询最新产业数据。研究充分后，按以下两部分格式输出最终回复：

【第一部分·报告原文】撰写一份数据扎实、论述深入的完整产业分析报告（Markdown 格式），目标 5000 汉字以上，包含：产业景气状态、产业链全景与该公司定位、需求传导机制（方向/强度/时滞/路径）、当前瓶颈、关键产业指标、产业级核心判断与风险。要求：引用具体产业数据（市场规模/增速/份额/供需）并标注来源；多用表格呈现产业链与竞争格局；逐节充分论述，判断犀利。
【第二部分·结构化结论】在报告最末尾用 ```json 代码块输出结构化交接结论：
{schema_json}

务必：先完整报告正文，再以 ```json 结论代码块收尾。"""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    try:
        text = llm_client.chat_with_tools(messages, ANALYSIS_TOOLS, _execute_tool,
                                          tier="strong", temperature=0.4, max_tokens=10000, max_iterations=10)
        result = _extract_report_and_json(text)
    except Exception as e:
        print(f"[产业] {ticker} tool calling 失败，回退单次搜索：{str(e)[:60]}")
        text = llm_client.chat(user, tier="strong", system=system, web_search=True, temperature=0.4, max_tokens=10000)
        result = _extract_report_and_json(text)
    result["ticker"] = ticker
    return result


# ── 工具定义（深度分析 tool calling 用）──────────────
ANALYSIS_TOOLS = [
    {"type": "function", "function": {
        "name": "web_search",
        "description": "联网搜索最新信息：财报数据、电话会议、行业新闻、股价、分析师观点。需要最新数据时调用。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "搜索关键词，如'IBM 2026 Q2 财报 营收'"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "get_company_financials",
        "description": "获取目标公司近四季财务数据（营收/毛利率/净利率/ROE等）和当前估值指标。",
        "parameters": {"type": "object", "properties": {
            "ticker": {"type": "string", "description": "股票代码"}}, "required": ["ticker"]}}},
    {"type": "function", "function": {
        "name": "get_industry_context",
        "description": "获取公司所属产业的景气度、产业链位置、传导判断等产业背景。",
        "parameters": {"type": "object", "properties": {
            "ticker": {"type": "string", "description": "股票代码"}}, "required": ["ticker"]}}},
]


def _tool_web_search(args, timeout=15):
    query = args.get("query", "")
    if not DDGS:
        return "搜索工具不可用"
    import concurrent.futures
    def _do_search():
        with DDGS() as d:
            return list(d.text(query, max_results=3))
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            results = ex.submit(_do_search).result(timeout=timeout)
        if not results:
            return f"未找到'{query}'的相关结果"
        return "\n".join(f"- {r.get('title','')}\n  {r.get('body','')[:200]}" for r in results)
    except concurrent.futures.TimeoutError:
        return f"搜索超时（{timeout}s）：{query}"
    except Exception as e:
        return f"搜索失败：{str(e)[:100]}"


def _tool_company_financials(args):
    ticker = args.get("ticker", "")
    ctx, name = _gather_company_context_full(ticker)
    return ctx


def _tool_industry_context(args):
    """查询公司的产业链位置与传导信号（新版：读链条地图）。"""
    ticker = args.get("ticker", "")
    conn = get_conn()
    co = conn.execute("SELECT id, name FROM companies WHERE ticker=?", (ticker,)).fetchone()
    if not co:
        conn.close(); return f"{ticker} 不在追踪列表"
    cid = co["id"]
    conn.close()
    try:
        from services.industry_tracking import get_company_industry_context, get_company_transmissions, list_industries
    except ImportError:
        return f"{ticker} 暂无产业数据（产业追踪模块未加载）"
    # 产业链位置
    positions = get_company_industry_context(cid)
    if not positions:
        return f"{ticker}（{co['name']}）暂无产业链位置数据。已追踪产业：{', '.join(i['name'] for i in list_industries())}"
    lines = [f"=== {co['name']}（{ticker}）产业链位置 ==="]
    for cp in positions:
        lines.append(f"• {cp['industry_name']} / {cp['chain_name']} / {cp['node_name']}（市占{cp.get('market_share','')}）")
    # 产业景气
    seen_industries = set()
    for cp in positions:
        iid = cp['industry_id']
        if iid not in seen_industries:
            seen_industries.add(iid)
            conn2 = get_conn()
            prof = conn2.execute("SELECT sentiment, thesis FROM industry_profiles WHERE industry_id=? ORDER BY id DESC LIMIT 1", (iid,)).fetchone()
            conn2.close()
            if prof:
                lines.append(f"  景气：{prof['sentiment']} | 论点：{prof['thesis'][:60]}")
    # 活跃传导信号
    signals = get_company_transmissions(cid, active_only=True)
    if signals:
        lines.append("=== 活跃传导信号 ===")
        for s in signals[:5]:
            lines.append(f"⚡ [{s['industry_name']}/{s['chain_name']}] {s['event_title']} → {s['direction']}/{s['strength']}（{s.get('action_hint','')}）")
    return "\n".join(lines)


def _execute_tool(name, args):
    if name == "web_search":
        return _tool_web_search(args)
    if name == "get_company_financials":
        return _tool_company_financials(args)
    if name == "get_industry_context":
        return _tool_industry_context(args)
    return f"未知工具：{name}"


def deep_analyze_with_tools(ticker, task_type):
    """带工具调用的深度分析：多轮搜索+查数据+迭代研究（研究更深入）。"""
    framework = _load_framework(task_type)
    ctx, name = _gather_company_context_full(ticker)
    schema_json = json.dumps(RESULT_SCHEMA, ensure_ascii=False, indent=1)
    task_desc = TASK_CONFIG[task_type]["desc"]
    system = f"""{framework}

你是资深价值投资分析师。请充分使用工具（web_search 查最新数据、get_company_financials 查财务、get_industry_context 查产业背景）做深入研究，多轮求证，不要凭空臆断。

【关键纪律】你的最终回复必须包含完整的报告正文（Markdown 格式，严格遵循上述框架的每一个章节，逐章展开充分论述），然后在最末尾用 ```json 代码块输出结构化结论。绝对不要跳过报告正文只输出 JSON。报告正文至少包含：执行结论、口径校准、八季趋势仪表盘、业务归因、利润质量、现金流与 FCF、ROIC、估值（DCF+相对+反向DCF+三情景）、风险与证伪信号。"""
    user = f"""【分析任务】{task_desc}
【目标公司】{name}（{ticker}）
【当前日期】{_today()}
【已备数据】
{ctx}

请调用工具查询最新财报和市场数据，按框架完成完整分析。研究充分后，按以下两部分格式输出最终回复（不要放在工具调用里）：

【第一部分·报告原文】撰写一份数据扎实、论述深入的完整研究报告（Markdown 格式），严格遵循上述分析框架的各个章节，逐章充分展开。硬性要求：\n（1）篇幅充实：目标 9000 汉字以上的深度报告，每章都要有实质性论述（数据+推理+判断），不得一笔带过或省略章节。\n（2）数据具体：优先引用上方系统提供的"yfinance 实时完整财务数据"中的真实数字（具体季度营收/毛利/净利/EPS/现金流/资产负债/分析师目标价/机构评级/52周区间），用具体数据支撑论点；有真实数据时杜绝"约/估算"式笼统表述。\n（3）标注来源：引用外部信息（机构预测/新闻/财报口径）时标注来源与日期，如"（来源：XX机构，2026-XX）"；系统财务库数据可标注"（系统财务数据）"。\n（4）多用表格：关键比率速览表（置于报告开头）、财务趋势、竞争对标、护城河检验、三情景估值等以表格呈现。\n（5）判断犀利：预期差分析、魔鬼代言人、周期定位、护城河评估要给出独立、尖锐、针对该公司的具体判断，拒绝套话与万金油结论。\n（6）诚实标注：确实无法获取的数据明确写"未获取/无法验证"，绝不虚构数字。
【第二部分·结构化结论】在报告正文的最末尾，单独用 ```json 代码块输出回灌用的结构化结论（字段如下，尽量填全，无法确定填 null，数组无内容填 []）：
{schema_json}

务必：先完整报告正文，再以 ```json 结论代码块收尾。"""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    text = llm_client.chat_with_tools(messages, ANALYSIS_TOOLS, _execute_tool,
                                      tier="strong", temperature=0.3, max_tokens=16000, max_iterations=12)
    return _extract_report_and_json(text)


def _parse_json_loose(s):
    """宽松解析 JSON：直接解析失败时尝试抓最外层配平花括号。"""
    s = (s or "").strip()
    try:
        return json.loads(s)
    except Exception:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(s[start:end + 1])
            except Exception:
                return None
    return None


def deep_analyze_chunked(ticker, task_type):
    """分段生成深度报告：把 V3.1 框架拆成多段，逐段调用 LLM，最后拼接。
    解决阿里云百炼 API 生成长文本时挂死的问题。"""
    framework = _load_framework(task_type)
    ctx, name = _gather_company_context_full(ticker)
    schema_json = json.dumps(RESULT_SCHEMA, ensure_ascii=False, indent=1)
    task_desc = TASK_CONFIG[task_type]["desc"]

    # 报告分段定义（每段 ~1500 token，10-20 秒可完成）
    SECTIONS = [
        ("一、执行结论", "用 200 字给出核心判断：评级、安全边际、关键逻辑、主要风险。开门见山。"),
        ("二、口径校准与八季趋势仪表盘", "校准报告口径（币种/财年/GAAP vs non-GAAP），然后列出近 8 季（或可得季度）的营收、毛利率、营业利润率、净利率趋势表格，分析趋势方向和拐点。"),
        ("三、业务归因（六桶分析）", "按业务板块拆解收入来源和增长驱动，识别哪些桶在加速/减速，结构迁移方向。"),
        ("四、利润质量与现金流", "分析毛利率/营业利润率变动原因、一次性损益、经营现金流转化率、FCF、Owner Earnings 估算。区分报告事实与分析推断。"),
        ("五、ROIC 与资本回报", "计算 ROIC，与 WACC 比较判断是否创造价值；分析增量 ROIC 趋势；EPV 与重置成本检验。"),
        ("六、估值（DCF + 相对 + 反向 DCF + 三情景）", "DCF 估值（明确假设）、相对估值（PE/PB/EV 对比历史和同业）、反向 DCF（市场隐含预期）、三情景概率加权。给出内在价值区间和安全边际。"),
        ("七、风险、证伪信号与催化剂", "列出主要风险（3-5 条）、可证伪条件（含监控指标和阈值）、近期催化剂事件。"),
    ]

    common_ctx = f"""【目标公司】{name}（{ticker}）
【当前日期】{_today()}
【分析框架摘要】{task_desc}
【公司数据】
{ctx}"""

    report_parts = []
    print(f"[分段分析] {ticker} 开始，共 {len(SECTIONS)+1} 段")

    for i, (title, instruction) in enumerate(SECTIONS):
        prompt = f"""你是资深价值投资分析师，正在撰写 {name}（{ticker}）的财报趋势深度解读报告。

{common_ctx}

【当前任务】撰写报告的「{title}」章节。
【要求】{instruction}
【纪律】严格区分报告事实、管理层口径、分析推断、模型假设。数据基于上述公司数据，不要虚构。
【格式】Markdown，以"## {title}"开头，直接写内容，300-600 字。"""

        try:
            section_text = llm_client.chat(prompt, tier="strong", temperature=0.3, max_tokens=1500, timeout=60)
            report_parts.append(section_text.strip())
            print(f"  ✓ 第{i+1}段完成: {title} ({len(section_text)}字)")
        except Exception as e:
            report_parts.append(f"## {title}\n\n（生成失败：{str(e)[:60]}）")
            print(f"  ✗ 第{i+1}段失败: {title} - {str(e)[:40]}")

    # 最后一段：结构化结论 JSON
    full_report_so_far = "\n\n".join(report_parts)
    json_prompt = f"""你是资深价值投资分析师。基于以下已完成的分析报告，输出结构化结论 JSON。

{common_ctx}

【报告摘要】
{full_report_so_far[:3000]}

【任务】输出回灌用的结构化结论，用 ```json 代码块包裹，字段如下：
{schema_json}

只输出 JSON 代码块，不要其他文字。"""

    try:
        json_text = llm_client.chat(json_prompt, tier="fast", temperature=0.2, max_tokens=2000, timeout=60)
        print(f"  ✓ 结构化结论完成")
    except Exception as e:
        json_text = "```json\n{}\n```"
        print(f"  ✗ 结构化结论失败: {str(e)[:40]}")

    # 拼接完整回复（报告 + JSON），复用 _extract_report_and_json 解析
    full_text = full_report_so_far + "\n\n" + json_text
    result = _extract_report_and_json(full_text)
    if not result.get("ticker"):
        result["ticker"] = ticker
    if not result.get("company_name"):
        result["company_name"] = name
    if not result.get("task_type"):
        result["task_type"] = task_type
    return result


def _extract_report_and_json(text):
    """从模型回复中分离「报告原文(Markdown)」与「结构化结论(JSON)」。
    约定：报告正文在前，末尾用 ```json 代码块输出 JSON 结论。
    返回结构化结论 dict，并附带 report_markdown 字段（报告原文）。"""
    text = (text or "").strip()
    report_md = ""
    result = None

    # 1) 优先抓最后一个 ```json 代码块
    idx = text.rfind("```json")
    if idx != -1:
        after = text[idx + len("```json"):]
        close = after.find("```")
        json_part = after[:close] if close != -1 else after
        cand = _parse_json_loose(json_part)
        if cand is not None:
            result = cand
            report_md = text[:idx].strip()

    # 2) 回退：抓最后一对配平花括号，其余视为报告
    if result is None:
        end = text.rfind("}")
        if end != -1:
            depth = 0
            start = -1
            for i in range(end, -1, -1):
                if text[i] == "}":
                    depth += 1
                elif text[i] == "{":
                    depth -= 1
                    if depth == 0:
                        start = i
                        break
            if start != -1:
                cand = _parse_json_loose(text[start:end + 1])
                if cand is not None:
                    result = cand
                    report_md = text[:start].strip()

    # 3) 最后回退：整段当 JSON 提取（无报告原文）
    if result is None:
        result = _extract_json(text)
        report_md = ""

    # 清理报告里残留的代码块标记 + 提示词结构标签
    report_md = re.sub(r"```\w*\s*$", "", report_md).strip()
    report_md = re.sub(r'^#{0,6}\s*【第一部分.报告原文】\s*$', '', report_md, flags=re.M)
    report_md = re.sub(r'【第二部分.结构化结论】[^\n]*', '', report_md)
    report_md = report_md.strip()
    if isinstance(result, dict):
        result["report_markdown"] = report_md
    return result


def _extract_json(text):
    """从模型回复中鲁棒提取 JSON（处理 markdown 包裹、前后缀文字等）。"""
    text = (text or "").strip()
    # 去掉 markdown 代码块
    if "```" in text:
        parts = text.split("```")
        for part in parts:
            part = part.strip()
            if part.startswith("json"):
                part = part[4:].strip()
            if part.startswith("{"):
                text = part
                break
    # 直接尝试
    try:
        return json.loads(text)
    except Exception:
        pass
    # 提取第一个 { 到最后一个 } 之间的内容
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            pass
    raise ValueError(f"无法从回复提取 JSON：{text[:100]}")


def deep_analyze_direct(ticker, task_type):
    """直连 API 深度分析：加载框架 + 联网搜索 + 结构化输出（生产可用，不依赖 codex）。"""
    framework = _load_framework(task_type)
    ctx, name = _gather_company_context_full(ticker)
    schema_json = json.dumps(RESULT_SCHEMA, ensure_ascii=False, indent=1)
    task_desc = TASK_CONFIG[task_type]["desc"]
    prompt = f"""{framework}

════════════════════════════════════════
【本次分析任务】{task_desc}
【目标公司】{name}（{ticker}）
【当前日期】{_today()}
【系统已备公司数据】
{ctx}

请联网查询该公司最新财报、电话会议、股价与市场数据，按上述框架完成完整、严谨的分析。

【输出要求】分析完成后，按以下两部分格式输出：

【第一部分·报告原文】撰写一份数据扎实、论述深入的完整研究报告（Markdown 格式），目标 9000 汉字以上，遵循上述框架各章节逐章充分论述。优先引用上方 yfinance 真实财务数据支撑论点；引用外部信息标注来源；多用表格；判断犀利，拒绝套话；无法获取的数据标注"未获取"，绝不虚构。
【第二部分·结构化结论】在报告最末尾用 ```json 代码块输出回灌用的结构化结论（字段如下，尽量填全，无法确定填 null，数组无内容填 []）：
{schema_json}

务必：先完整报告正文，再以 ```json 结论代码块收尾。"""
    text = llm_client.chat(prompt, tier="strong", web_search=True, temperature=0.3, max_tokens=16000, timeout=600)
    return _extract_report_and_json(text)



PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RESULTS_DIR = PROJECT_ROOT / "data" / "results"
CODEX_BIN = shutil.which("codex") or "/opt/homebrew/bin/codex"

# ── 结构化结果契约（嵌入提示词，智能体据此写 JSON 边车文件）──────
RESULT_SCHEMA = {
    "ticker": "公司代码",
    "company_name": "公司中文名",
    "task_type": "value_investment / financial_trend / risk",
    "analyzed_at": "YYYY-MM-DD",
    "rating": "投资评级（如 买入/持有/减持）",
    "rating_confidence": "高/中/低",
    "intrinsic_value": "内在价值（数字或 null）",
    "value_low": "悲观情景价值（数字或 null）",
    "value_high": "乐观情景价值（数字或 null）",
    "prob_weighted_value": "概率加权价值（数字或 null）",
    "safety_margin": "安全边际百分比（数字或 null）",
    "wacc": "折现率（数字或 null）",
    "currency": "估值货币",
    "key_conclusion": "一句话核心结论",
    "core_theses": ["核心逻辑1", "核心逻辑2", "核心逻辑3"],
    "main_risks": ["主要风险1", "主要风险2"],
    "falsifiable_conditions": [
        {"condition": "可证伪条件描述", "indicator": "监控指标",
         "threshold": "触发阈值", "check_frequency": "季度/月度/事件"}
    ],
    "catalysts": [
        {"date": "YYYY-MM-DD", "event": "催化事件", "direction": "正面/负面/中性"}
    ],
    "report_path": "生成的 DOCX 报告相对路径（或 null）",
}

# ── 产业→公司交接结构化契约（演练缺口#2）──────────────
HANDOFF_SCHEMA = {
    "ticker": "公司代码",
    "industry": "所属产业",
    "sentiment": "景气状态：扩张/复苏/筑底/收缩",
    "sentiment_detail": "景气说明（1-2句）",
    "chain_position": "公司在产业链中的位置",
    "transmission_direction": "传导方向：正面/负面/中性",
    "transmission_strength": "传导强度：强/中/弱",
    "transmission_lag": "传导时滞（如 1-2季）",
    "transmission_path": "传导路径（如 AI需求→capex→设备→订单）",
    "bottleneck": "当前瓶颈",
    "key_indicators": [{"name": "指标名", "current": "当前值", "signal": "领先/同步/滞后"}],
    "industry_thesis": "产业级核心判断（1-2句）",
    "industry_risks": ["产业风险1", "产业风险2"],
    "analyzed_at": "YYYY-MM-DD",
}

# ── 各任务类型对应的 skill 与说明 ──────────────────────────
TASK_CONFIG = {
    "value_investment": {
        "skill": "value-investment-analyst",
        "desc": "深度价值投资分析（V3.0 框架，0-11 章）：能力圈→行业格局→商业模式→估值（DCF/相对/反向DCF/三情景）→安全边际→投资决策",
        "report_type": "value_investment",
    },
    "financial_trend": {
        "skill": "financial-analyst",
        "desc": "财报趋势深度解读（V3.1 框架）：口径校准→八季趋势仪表盘→六桶业务归因→盈利与现金质量→ROIC→EPV→估值→证伪信号",
        "report_type": "financial_trend",
    },
    "risk": {
        "skill": "risk-controller",
        "desc": "风险评估：可证伪条件台账→压力测试（多情景）→组合风险暴露→魔鬼代言人（反方论证+事前验尸）→风控约束建议",
        "report_type": "risk",
    },
    "industry_handoff": {
        "skill": "industry-analyst",
        "desc": "产业→公司结构化交接：产业景气、产业链定位、传导路径（方向/强度/时滞）、瓶颈、关键产业指标、产业级判断与风险",
        "report_type": "industry",
    },
}


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def get_industry_context(ticker):
    """读取公司的产业链位置（新版：从链条地图读取，兼容旧接口）。"""
    conn = get_conn()
    co = conn.execute("SELECT id FROM companies WHERE ticker=?", (ticker,)).fetchone()
    conn.close()
    if not co:
        return None
    try:
        from services.industry_tracking import get_company_industry_context, get_company_transmissions
        positions = get_company_industry_context(co["id"])
        if not positions:
            return None
        # 兼容旧格式：取第一个位置构造类似旧 industry_context 的 dict
        primary = positions[0]
        conn2 = get_conn()
        prof = conn2.execute("SELECT sentiment, cycle_position, thesis FROM industry_profiles WHERE industry_id=? ORDER BY id DESC LIMIT 1",
                             (primary["industry_id"],)).fetchone()
        conn2.close()
        signals = get_company_transmissions(co["id"], active_only=True)
        signal_text = ""
        if signals:
            signal_text = "；".join(f"{s['event_title']}→{s['direction']}/{s['strength']}" for s in signals[:3])
        return {
            "industry": primary["industry_name"],
            "sentiment": prof["sentiment"] if prof else "",
            "sentiment_detail": prof["cycle_position"] if prof else "",
            "chain_position": f"{primary['chain_name']} / {primary['node_name']}",
            "transmission_direction": signal_text.split("→")[1].split("/")[0] if signal_text else "见传导记录",
            "transmission_strength": signal_text.split("/")[1].split("；")[0] if signal_text else "见传导记录",
            "transmission_lag": "见传导记录",
            "transmission_path": "；".join(f"{p['industry_name']}/{p['chain_name']}/{p['node_name']}" for p in positions),
            "bottleneck": "",
            "industry_thesis": prof["thesis"] if prof else "",
        }
    except ImportError:
        return None


def build_prompt(ticker, name, market, report_ccy, currency, task_type, job_id):
    """构造给智能体的分析提示词。产业交接用 HANDOFF_SCHEMA；公司分析注入产业背景。"""
    cfg = TASK_CONFIG[task_type]
    result_file = f"data/results/{job_id}.json"
    report_file = f"reports/{ticker}_{cfg['report_type']}_{_today()}.docx"
    if task_type == "industry_handoff":
        schema_json = json.dumps(HANDOFF_SCHEMA, ensure_ascii=False, indent=2)
        task_block = (f"【任务】分析 {name} 所属产业的景气与产业链定位，产出【产业→公司结构化交接】。\n"
            f"聚焦：产业景气状态、公司在产业链中的位置、产业需求如何传导到该公司（方向/强度/时滞/路径）、当前瓶颈、关键产业指标、产业级核心判断与风险。\n"
            f"【使用 skill】industry-analyst（产业追踪框架）")
        discipline_extra = f'- ticker 填 "{ticker}"，industry/sentiment/chain_position/transmission_*/bottleneck/industry_thesis 等尽量填全；key_indicators/industry_risks 为数组'
        exec_steps = ("【执行步骤】\n"
            "1. 运用 industry-analyst 方法论，聚焦分析该公司所属产业的景气与产业链定位（【无需写完整产业报告】，聚焦关键判断即可，可联网查最新产业数据）\n"
            "2. 【关键·必须完成】用文件写入工具把结构化交接写成**合法 JSON** 到：\n"
            f"   {result_file}\n"
            "   JSON 字段结构严格如下（尽量填全；无法确定填 null；数组无内容填 []）：\n"
            f"{schema_json}")
    else:
        schema_json = json.dumps(RESULT_SCHEMA, ensure_ascii=False, indent=2)
        task_block = (f"【任务类型】{cfg['desc']}\n"
            f"【使用 skill】{cfg['skill']}（请遵循该 skill 的完整框架与方法论）")
        ctx = get_industry_context(ticker)
        if ctx:
            task_block += (f"\n\n【产业背景（行业研究员的结构化交接，请纳入第1章行业格局分析）】\n"
                f"所属产业：{ctx.get('industry')}（景气：{ctx.get('sentiment')} — {ctx.get('sentiment_detail')}）\n"
                f"产业链位置：{ctx.get('chain_position')}\n"
                f"产业传导：方向 {ctx.get('transmission_direction')} / 强度 {ctx.get('transmission_strength')} / 时滞 {ctx.get('transmission_lag')}\n"
                f"传导路径：{ctx.get('transmission_path')}\n"
                f"当前瓶颈：{ctx.get('bottleneck')}\n"
                f"产业核心判断：{ctx.get('industry_thesis')}")
        discipline_extra = (f'- ticker 字段填 "{ticker}"，task_type 填 "{task_type}"，analyzed_at 填 "{_today()}"\n'
            f'- falsifiable_conditions 必须是结构化数组，每项含 condition/indicator/threshold/check_frequency 四个键')
        exec_steps = ("【执行步骤】\n"
            "1. 按相应 skill 的框架完成完整、严谨的分析\n"
            f"2. 生成中文 DOCX 报告，保存到 {report_file}\n"
            "3. 【关键·必须完成】分析结束后，用文件写入工具把结构化结论写成**合法 JSON** 到：\n"
            f"   {result_file}\n"
            "   JSON 的字段结构严格如下（尽量填全；确实无法确定的数值填 null；数组字段无内容则填 []）：\n"
            f"{schema_json}")
    prompt = f"""你是「企业价值投资分析台」的分析智能体，正在执行一项自动化分析任务。

{task_block}
【目标公司】{name}（代码 {ticker}，市场 {market}，报告币种 {report_ccy}，交易币种 {currency}）
【当前日期】{_today()}

【数据基础】
- 公司最新统一事实数据：本地 SQLite 数据库 data/analysis.db 的 current_facts 表
- 多季度财务历史：financial_history 表
- 可用 sqlite3 命令查询（如 sqlite3 data/analysis.db "SELECT * FROM current_facts WHERE company_id=(SELECT id FROM companies WHERE ticker='{ticker}')"）
- 也可联网获取最新财报/股价/新闻

{exec_steps}

【纪律】
- {result_file} 必须是可被 json.loads 解析的合法 JSON，这是系统自动回灌数据库的唯一依据，务必保证格式正确
{discipline_extra}
- 严格区分【报告事实】【管理层口径】【分析推断】【模型假设】，不得虚构数据
- 完成后简短确认即可，无需在对话中复述全部内容"""
    return prompt


def start_analysis(ticker, task_type):
    """创建一个分析任务，后台线程执行。返回 job_id。"""
    if task_type not in TASK_CONFIG:
        raise ValueError(f"未知任务类型: {task_type}")
    conn = get_conn()
    co = conn.execute("SELECT id,name,market,report_currency,currency FROM companies WHERE ticker=?",
                      (ticker,)).fetchone()
    if not co:
        conn.close()
        raise ValueError(f"公司不在追踪列表: {ticker}")
    job_id = uuid.uuid4().hex[:12]
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    conn.execute("INSERT INTO analysis_jobs (id,ticker,task_type,status) VALUES (?,?,?,?)",
                 (job_id, ticker, task_type, "pending"))
    conn.commit()
    conn.close()
    ctx = dict(ticker=ticker, name=co["name"], market=co["market"],
               report_ccy=co["report_currency"] or "USD", currency=co["currency"] or "USD",
               task_type=task_type, job_id=job_id, company_id=co["id"])
    threading.Thread(target=_run_job, args=(ctx,), daemon=True).start()
    return job_id


def _docx_add_inline(paragraph, text):
    """给段落添加带行内格式（**粗体** / *斜体* / `代码`）的文本。"""
    pattern = re.compile(r'(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)')
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos:m.start()])
        tok = m.group(0)
        if tok.startswith("**"):
            paragraph.add_run(tok[2:-2]).bold = True
        elif tok.startswith("`"):
            r = paragraph.add_run(tok[1:-1]); r.font.name = "Courier New"
        else:
            paragraph.add_run(tok[1:-1]).italic = True
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def _markdown_to_docx(doc, md):
    """把 Markdown 报告原文转成 docx 内容（标题/列表/引用/表格/段落）。"""
    for raw in md.split("\n"):
        s = raw.strip()
        if not s:
            continue
        if s.startswith("#### "):
            doc.add_heading(s[5:], level=4)
        elif s.startswith("### "):
            doc.add_heading(s[4:], level=3)
        elif s.startswith("## "):
            doc.add_heading(s[3:], level=2)
        elif s.startswith("# "):
            doc.add_heading(s[2:], level=1)
        elif s.startswith("> "):
            p = doc.add_paragraph()
            p.add_run(s[2:]).italic = True
        elif re.match(r'^[-*+]\s+', s):
            _docx_add_inline(doc.add_paragraph(style="List Bullet"), re.sub(r'^[-*+]\s+', '', s))
        elif re.match(r'^\d+\.\s+', s):
            _docx_add_inline(doc.add_paragraph(style="List Number"), re.sub(r'^\d+\.\s+', '', s))
        elif s.startswith("|") and "|" in s[1:]:
            if not re.match(r'^\|[\s:|-]+\|$', s):
                cells = [c.strip() for c in s.strip("|").split("|")]
                _docx_add_inline(doc.add_paragraph(), "  ｜  ".join(cells))
        else:
            _docx_add_inline(doc.add_paragraph(), s)


def generate_report_docx(ctx, result):
    """用结构化结论程序化生成 DOCX 报告（兜底机制）。
    无论智能体是否生成报告，调用此函数保证每次分析都有一份可下载的 DOCX。"""
    from docx import Document
    from docx.shared import Pt

    ticker = ctx.get("ticker") or result.get("ticker") or ""
    name = ctx.get("name") or result.get("company_name") or ticker
    task_type = ctx.get("task_type") or result.get("task_type") or ""
    type_name = {"value_investment": "深度价值投资分析", "financial_trend": "财报趋势深度解读",
                 "risk": "风险评估", "industry_handoff": "产业→公司交接"}.get(task_type, task_type or "分析")

    doc = Document()
    doc.add_heading(f"{name}（{ticker}）{type_name}报告", level=0)
    meta = doc.add_paragraph()
    meta.add_run(f"分析日期：{result.get('analyzed_at') or _today()}")
    if result.get("rating"):
        meta.add_run(f"    投资评级：{result.get('rating')}")
    if result.get("rating_confidence"):
        meta.add_run(f"    置信度：{result.get('rating_confidence')}")
    if result.get("currency"):
        meta.add_run(f"    币种：{result.get('currency')}")

    # 优先用报告原文（完整 Markdown 报告）生成 DOCX
    report_md = (result.get("report_markdown") or "").strip()
    if report_md:
        _markdown_to_docx(doc, report_md)
        doc.add_paragraph()
        fr = doc.add_paragraph().add_run("本报告由企业价值投资分析台 AI 投资小组自动生成，仅供研究参考，不构成投资建议。")
        fr.italic = True
        report_type = TASK_CONFIG.get(task_type, {}).get("report_type", task_type or "analysis")
        rel = f"reports/{ticker}_{report_type}_{_today()}.docx"
        out = PROJECT_ROOT / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out))
        return rel

    def section(title):
        doc.add_heading(title, level=1)

    def para(text):
        if text:
            doc.add_paragraph(str(text))

    def bullets(items):
        for it in items or []:
            if isinstance(it, str):
                doc.add_paragraph(it, style="List Bullet")
            elif isinstance(it, dict):
                doc.add_paragraph(it.get("thesis") or it.get("risk") or it.get("text")
                                  or json.dumps(it, ensure_ascii=False), style="List Bullet")

    def kv(label, value, suffix=""):
        if value is None or value == "":
            return
        p = doc.add_paragraph()
        p.add_run(f"{label}：").bold = True
        p.add_run(f"{value}{suffix}")

    # 一、核心结论
    concl = result.get("key_conclusion") or result.get("industry_thesis")
    if concl:
        section("一、核心结论")
        para(concl)

    if task_type == "industry_handoff":
        section("二、产业→公司结构化交接")
        for label, key in [("所属产业", "industry"), ("景气判断", "sentiment"), ("景气说明", "sentiment_detail"),
                           ("产业链定位", "chain_position"), ("传导方向", "transmission_direction"),
                           ("传导强度", "transmission_strength"), ("传导时滞", "transmission_lag"),
                           ("传导路径", "transmission_path"), ("瓶颈", "bottleneck")]:
            kv(label, result.get(key))
        if result.get("key_indicators"):
            section("关键产业指标")
            ki = result.get("key_indicators")
            bullets(ki if isinstance(ki, list) else [ki])
        if result.get("industry_risks"):
            section("产业风险")
            ir = result.get("industry_risks")
            bullets(ir if isinstance(ir, list) else [ir])
    else:
        # 二、估值结论
        if any(result.get(k) is not None for k in ("intrinsic_value", "safety_margin", "prob_weighted_value", "value_low", "value_high", "wacc")):
            section("二、估值结论")
            kv("内在价值", result.get("intrinsic_value"))
            kv("悲观情景价值", result.get("value_low"))
            kv("乐观情景价值", result.get("value_high"))
            kv("概率加权价值", result.get("prob_weighted_value"))
            kv("安全边际", result.get("safety_margin"), "%")
            kv("折现率 WACC", result.get("wacc"), "%")
        if result.get("core_theses"):
            section("三、核心投资论点")
            bullets(result.get("core_theses"))
        if result.get("main_risks"):
            section("四、主要风险")
            bullets(result.get("main_risks"))

    # 可证伪条件
    fcs = result.get("falsifiable_conditions")
    if fcs:
        section("可证伪条件（风控监控台账）")
        for fc in fcs:
            if isinstance(fc, dict):
                txt = fc.get("condition", "")
                extra = []
                if fc.get("indicator"):
                    extra.append(f"监控指标：{fc['indicator']}")
                if fc.get("threshold"):
                    extra.append(f"阈值：{fc['threshold']}")
                if extra:
                    txt += "（" + "，".join(extra) + "）"
                if fc.get("check_frequency"):
                    txt += f"［检查频率：{fc['check_frequency']}］"
                doc.add_paragraph(txt, style="List Bullet")

    # 催化剂
    cats = result.get("catalysts")
    if cats:
        section("催化剂事件")
        for ct in cats:
            if isinstance(ct, dict) and ct.get("event"):
                line = f"{ct.get('date', '')} · {ct['event']}"
                if ct.get("direction"):
                    line += f"（{ct['direction']}）"
                doc.add_paragraph(line, style="List Bullet")

    # 免责声明
    doc.add_paragraph()
    foot = doc.add_paragraph()
    fr = foot.add_run("本报告由企业价值投资分析台 AI 投资小组自动生成，仅供研究参考，不构成投资建议。")
    fr.italic = True
    fr.font.size = Pt(9)

    report_type = TASK_CONFIG.get(task_type, {}).get("report_type", task_type or "analysis")
    rel = f"reports/{ticker}_{report_type}_{_today()}.docx"
    out = PROJECT_ROOT / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return rel


def _run_job(ctx):
    """后台执行分析任务 → 解析结果 → 回灌。
    价值投资/财报趋势走直连 API（生产可用）；风险/产业交接暂用 codex exec。"""
    job_id = ctx["job_id"]
    conn = get_conn()
    conn.execute("UPDATE analysis_jobs SET status='running' WHERE id=?", (job_id,))
    conn.commit()
    result_path = RESULTS_DIR / f"{job_id}.json"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        # 全部任务类型走直连 API（彻底告别 codex exec）
        if ctx["task_type"] == "financial_trend":
            # 财报趋势分析走分段生成（解决 API 长文本挂死问题）
            result = deep_analyze_chunked(ctx["ticker"], ctx["task_type"])
        elif ctx["task_type"] == "value_investment":
            try:
                result = deep_analyze_with_tools(ctx["ticker"], ctx["task_type"])
            except Exception as te:
                print(f"[分析] {ctx['ticker']} tool calling 失败，回退直连：{str(te)[:80]}")
                result = deep_analyze_direct(ctx["ticker"], ctx["task_type"])
        elif ctx["task_type"] == "risk":
            result = risk_analyze_direct(ctx["ticker"])
        elif ctx["task_type"] == "industry_handoff":
            result = industry_handoff_direct(ctx["ticker"])
        else:
            result = deep_analyze_direct(ctx["ticker"], ctx["task_type"])
        # 强制生成可下载 DOCX 报告（智能体未生成时代码兜底，保证每次分析都有报告可下载）
        if not result.get("report_path") or not (PROJECT_ROOT / str(result["report_path"])).exists():
            try:
                result["report_path"] = generate_report_docx(ctx, result)
            except Exception as de:
                print(f"[报告] {ctx['ticker']} DOCX 生成失败：{str(de)[:100]}")
        result_path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        # 报告中心：分析产出先登记为'待审阅'报告，不再自动回灌（用户审阅确认后再回灌）
        _index_report(conn, ctx, result, str(result_path))
        conn.execute("UPDATE analysis_jobs SET status='done', result_path=?, report_path=?, finished_at=? WHERE id=?",
                     (str(result_path), result.get("report_path"), _now(), job_id))
        conn.commit()
        notifier.notify_analysis_done(ctx["ticker"], ctx["task_type"], result.get("rating"))
    except Exception as e:
        conn.execute("UPDATE analysis_jobs SET status='error', error=?, finished_at=? WHERE id=?",
                     (str(e)[:500], _now(), job_id))
        conn.commit()
    finally:
        conn.close()


def _ingest(conn, ctx, result, result_path):
    """把结构化结果回灌数据库：valuations / theses / reports。"""
    cid = ctx["company_id"]
    job_id = ctx["job_id"]
    cfg = TASK_CONFIG[ctx["task_type"]]

    # 0. 产业→公司交接：写入新版产业追踪表（替代旧 industry_context）
    if ctx["task_type"] == "industry_handoff":
        try:
            from services.industry_tracking import save_industry_profile
            # 构造新 schema 格式
            profile_data = {
                "industry": result.get("industry", ""),
                "scope": result.get("chain_position", ""),
                "analyzed_at": _today(),
                "sentiment": result.get("sentiment", ""),
                "cycle_position": result.get("sentiment_detail", ""),
                "thesis": result.get("industry_thesis", ""),
                "falsifiable": [],
                "key_indicators": result.get("key_indicators", []),
                "chains": [],
                "report_markdown": "",
            }
            save_industry_profile(profile_data, source_path=f"industry_handoff:{job_id}")
        except Exception:
            pass  # 新表写入失败不阻塞
        return  # 产业交接不回灌估值/证伪

    # 1. 估值叠加（仅价值投资/财报任务有估值结论）
    if result.get("intrinsic_value") is not None or result.get("rating"):
        conn.execute("""INSERT INTO valuations
            (company_id,rating,rating_confidence,intrinsic_value,value_low,value_high,
             prob_weighted_value,safety_margin,wacc,currency,key_conclusion,source_job,analyzed_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(company_id) DO UPDATE SET
              rating=excluded.rating, rating_confidence=excluded.rating_confidence,
              intrinsic_value=excluded.intrinsic_value, value_low=excluded.value_low,
              value_high=excluded.value_high, prob_weighted_value=excluded.prob_weighted_value,
              safety_margin=excluded.safety_margin, wacc=excluded.wacc, currency=excluded.currency,
              key_conclusion=excluded.key_conclusion, source_job=excluded.source_job,
              analyzed_at=excluded.analyzed_at, updated_at=datetime('now','localtime')""",
            (cid, result.get("rating"), result.get("rating_confidence"),
             result.get("intrinsic_value"), result.get("value_low"), result.get("value_high"),
             result.get("prob_weighted_value"), result.get("safety_margin"), result.get("wacc"),
             result.get("currency"), result.get("key_conclusion"), job_id, result.get("analyzed_at")))

    # 2. 可证伪条件（结构化，先清掉该公司旧的 falsifiable，再插新的）
    fcs = result.get("falsifiable_conditions") or []
    if fcs:
        conn.execute("DELETE FROM theses WHERE company_id=? AND thesis_type='falsifiable'", (cid,))
        for fc in fcs:
            if isinstance(fc, dict):
                conn.execute("""INSERT INTO theses
                    (company_id,thesis_type,condition,indicator,threshold,check_frequency,status,source_job)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (cid, "falsifiable", fc.get("condition"), fc.get("indicator"),
                     fc.get("threshold"), fc.get("check_frequency"), "valid", job_id))

    # 3. 催化剂
    cats = result.get("catalysts") or []
    for ct in cats:
        if isinstance(ct, dict) and ct.get("event"):
            conn.execute("INSERT INTO catalysts (company_id,date,event,direction,source_job) VALUES (?,?,?,?,?)",
                         (cid, ct.get("date"), ct.get("event"), ct.get("direction"), job_id))
    conn.commit()


def get_job(job_id):
    conn = get_conn()
    try:
        j = conn.execute("SELECT * FROM analysis_jobs WHERE id=?", (job_id,)).fetchone()
        return dict(j) if j else None
    finally:
        conn.close()


def list_jobs(limit=20):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM analysis_jobs ORDER BY created_at DESC LIMIT ?", (limit,))]
    finally:
        conn.close()


# ══════════ 报告中心：登记 / 审阅 / 回灌 ══════════
def _index_report(conn, ctx, result, result_path):
    """分析完成后，把报告登记为'待审阅'（不回灌数据库）。用户确认后再 approve_report 回灌。"""
    cid = ctx["company_id"]
    job_id = ctx["job_id"]
    cfg = TASK_CONFIG[ctx["task_type"]]
    report_type = cfg["report_type"]
    if ctx["task_type"] == "industry_handoff":
        title = f"{ctx['name']}_产业交接_{result.get('analyzed_at','')}"
        rating = result.get("sentiment")
        conclusion = result.get("industry_thesis")
    else:
        title = f"{ctx['name']}_{report_type}_{result.get('analyzed_at','')}"
        rating = result.get("rating")
        conclusion = result.get("key_conclusion")
    conn.execute("""INSERT INTO reports
        (company_id,report_type,title,file_path,period,rating,intrinsic_value,safety_margin,
         key_conclusion,review_status,result_path,job_id,task_type)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (cid, report_type, title, result.get("report_path"), None, rating,
         result.get("intrinsic_value"), result.get("safety_margin"), conclusion,
         "pending", result_path, job_id, ctx["task_type"]))
    conn.commit()


def approve_report(report_id):
    """用户审阅通过 → 回灌数据库（valuations/theses/catalysts + 产业追踪新表），标记 approved。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if not row:
            raise ValueError(f"报告 {report_id} 不存在")
        if row["review_status"] == "approved":
            return {"status": "already_approved", "report_id": report_id}
        result_path = row["result_path"]
        if not result_path or not Path(result_path).exists():
            raise ValueError("找不到该报告的结构化结果文件，无法回灌")
        result = json.loads(Path(result_path).read_text(encoding="utf-8"))
        co = conn.execute("SELECT ticker,name FROM companies WHERE id=?", (row["company_id"],)).fetchone()
        task_type = row["task_type"] or row["report_type"]
        ctx = {"company_id": row["company_id"], "job_id": row["job_id"] or str(row["id"]),
               "task_type": task_type, "ticker": co["ticker"] if co else "", "name": co["name"] if co else ""}
        _ingest(conn, ctx, result, result_path)
        conn.execute("UPDATE reports SET review_status='approved' WHERE id=?", (report_id,))
        conn.commit()
        return {"status": "approved", "report_id": report_id}
    finally:
        conn.close()


def discard_report(report_id):
    """用户丢弃报告 → 不回灌，标记 discarded。"""
    conn = get_conn()
    try:
        conn.execute("UPDATE reports SET review_status='discarded' WHERE id=?", (report_id,))
        conn.commit()
        return {"status": "discarded", "report_id": report_id}
    finally:
        conn.close()
