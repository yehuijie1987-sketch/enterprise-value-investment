# -*- coding: utf-8 -*-
"""晨报生成服务（晨报智能体 briefing-analyst 五步工作流）。

工作流（对应 briefing-analyst skill）：
  第一步 确定覆盖范围：被追踪企业按产业分组 + 内部监控数据（异动/预警/催化剂）
  第二步 采集企业动态：联网搜索每家被追踪企业最近 1-3 天新闻并研判
  第三步 采集产业动态：联网搜索每个产业动态并研判
  第四步 研判分析：每条消息标注 利好/利空/中性 + 影响分析
  第五步 生成日报：CEO 摘要 + 今日关注清单 + 企业/产业动态

设计：人工触发（无定时任务），晨报存 briefings 表（briefing_type='morning'），支持历史回看。
"""
import json
import datetime

from database.db import get_conn
from services import llm_client


def _today():
    return datetime.datetime.now().strftime("%Y-%m-%d")

def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ── 第一步：确定覆盖范围 ──────────────────────────
def gather_facts():
    """程序化收集内部监控数据：异动/预警/催化剂/最近分析/数据状态。"""
    conn = get_conn()
    movers = []
    for c in conn.execute("SELECT id,ticker,name FROM companies").fetchall():
        ps = conn.execute("SELECT close FROM price_history WHERE company_id=? ORDER BY date DESC LIMIT 2",
                          (c["id"],)).fetchall()
        if len(ps) >= 2 and ps[1]["close"]:
            chg = round((ps[0]["close"] - ps[1]["close"]) / ps[1]["close"] * 100, 2)
            movers.append({"ticker": c["ticker"], "name": c["name"], "chg": chg, "price": round(ps[0]["close"], 2)})
    movers.sort(key=lambda x: abs(x["chg"]), reverse=True)
    alerts = [dict(r) for r in conn.execute("""SELECT co.ticker,co.name,th.condition,th.indicator,th.threshold,th.status
        FROM theses th JOIN companies co ON co.id=th.company_id WHERE th.status IN ('near','triggered')""")]
    catalysts = [dict(r) for r in conn.execute("""SELECT c.date,co.ticker,c.event,c.direction FROM catalysts c
        LEFT JOIN companies co ON co.id=c.company_id WHERE c.date>=date('now') AND c.date<=date('now','+14 days')
        ORDER BY c.date LIMIT 12""")]
    recent = [dict(r) for r in conn.execute(
        "SELECT ticker,task_type,status,finished_at FROM analysis_jobs WHERE status='done' ORDER BY finished_at DESC LIMIT 5")]
    nc = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    nf = conn.execute("SELECT COUNT(*) FROM current_facts").fetchone()[0]
    lr = conn.execute("SELECT MAX(fetched_at) FROM fetch_log WHERE data_type='refresh_all'").fetchone()[0]
    conn.close()
    return {"date": _today(), "movers": movers[:8], "alerts": alerts, "catalysts": catalysts,
            "recent_analyses": recent,
            "data_status": {"company_count": nc, "facts_count": nf, "last_refresh": lr}}


def gather_scope():
    """被追踪企业按产业（group_name）分组。"""
    conn = get_conn()
    rows = conn.execute("SELECT ticker,name,group_name,is_holding FROM companies ORDER BY group_name, id").fetchall()
    conn.close()
    groups = {}
    for r in rows:
        g = r["group_name"] or "其他"
        groups.setdefault(g, []).append({"ticker": r["ticker"], "name": r["name"], "is_holding": r["is_holding"]})
    return groups


def _template_summary(f):
    """模板兜底 CEO 摘要（智能体失败时用）。"""
    mv = f["movers"][0] if f["movers"] else None
    mv_str = f"{mv['name']}({mv['ticker']}) {'+' if mv['chg']>=0 else ''}{mv['chg']}%" if mv else "无显著异动"
    cat_str = f["catalysts"][0]["event"][:30] if f["catalysts"] else "近期无"
    return (f"今日（{f['date']}）监控 {f['data_status']['company_count']} 家公司。"
            f"最大异动：{mv_str}。预警：{len(f['alerts'])} 条可证伪条件接近/触发。"
            f"未来催化剂 {len(f['catalysts'])} 个，最近：{cat_str}。")


# ── 第二/三/四步：采集 + 研判 ─────────────────────
def _analyze_group(group, companies):
    """对一个产业组：联网搜索产业动态 + 组内公司动态（限近24小时），并研判影响。"""
    tickers = "、".join(f"{c['name']}({c['ticker']})" for c in companies)
    today = _today()
    prompt = f"""你是「企业价值投资分析台」的晨报研究员，正在执行每日晨报的"采集+研判"步骤。今天是 {today}。

【产业】{group}
【被追踪公司】{tickers}

【任务】
1. 联网搜索该产业【最近 48 小时（今日 {today}、昨日与前日）】的产业级动态（政策/供需/价格/技术/竞争格局）。
2. 联网搜索每家被追踪公司【最近 48 小时】的新闻/公告/财报/分析师观点。
3. 对每条消息研判：影响方向（利好/利空/中性）+ 对投资的影响 + 是否需行动。

【时效与准确性纪律·必须严格遵守】
- 只报告搜索结果中【明确发布时间在最近 48 小时内】的新闻；超过 48 小时（3 天前及更早）的旧闻一律不要报告（宁可缺，绝不要旧）。
- 每条消息必须标注 source（来源媒体/机构名称）和 date（发布日期，格式 YYYY-MM-DD）。
- 严禁用你的训练记忆编造新闻、数据或日期；无法从搜索结果确认发布时间的，date 填"待核实"。
- 某公司/产业近 24 小时无重要动态，直接省略，不要用旧闻或泛泛表述凑数。
- summary/analysis 中的数字必须来自搜索结果，不要臆造。

【输出】直接输出合法 JSON（不要 markdown 标记）：
{{
  "industry_news": {{"industry": "{group}", "headline": "产业动态标题", "summary": "产业动态摘要(2-3句)", "impact": "利好/利空/中性", "analysis": "对持仓公司的影响分析", "source": "来源", "date": "YYYY-MM-DD"}},
  "company_news": [
    {{"ticker": "代码", "name": "公司名", "headline": "消息标题", "summary": "消息摘要(1-2句)", "impact": "利好/利空/中性", "analysis": "影响研判", "source": "来源", "date": "YYYY-MM-DD"}}
  ]
}}
只输出近 48 小时有实质内容的消息。"""
    try:
        return llm_client.chat_json(prompt, tier="fast", web_search=True, temperature=0.4, timeout=300)
    except Exception as e:
        return {"industry_news": None, "company_news": [], "_error": str(e)[:60]}


def _filter_fresh(news, max_age_days=2):
    """时效过滤：丢弃发布日期超过 max_age_days 个自然日的旧闻（宁缺勿旧）；date 缺失/待核实的保留并标注。
    max_age_days=2 ≈ 48 小时（保留今日往前 2 个自然日）。"""
    from datetime import datetime, timedelta
    cutoff_day = (datetime.now() - timedelta(days=max_age_days)).date()
    fresh = []
    for n in news:
        if not isinstance(n, dict):
            continue
        d = str(n.get("date", "")).strip()
        try:
            nd = datetime.strptime(d[:10], "%Y-%m-%d").date()
            if nd >= cutoff_day:
                fresh.append(n)
        except Exception:
            n["date"] = d or "待核实"
            n["_unverified"] = True
            fresh.append(n)
    return fresh



# ── 催化剂交叉验证 ─────────────────────────────
def _validate_catalysts(catalysts, company_news):
    """用已采集的新闻交叉验证催化剂：如果新闻已报道某催化剂事件发生，标记为已过期并更新DB。
    返回过滤后的有效催化剂列表。"""
    if not catalysts or not company_news:
        return catalysts
    # 构建新闻关键词索引：ticker -> 所有新闻文本
    news_text_by_ticker = {}
    for n in company_news:
        tk = (n.get("ticker") or "").upper()
        if tk:
            news_text_by_ticker.setdefault(tk, []).append(
                f"{n.get('headline','')} {n.get('summary','')}".lower())
    # 催化剂事件关键词提取（财报/earnings 等高频场景）
    EVENT_KEYWORDS = ["财报", "earnings", "季报", "年报", "q1", "q2", "q3", "q4",
                      "电话会", "业绩", "revenue", "guidance"]
    valid, expired = [], []
    for cat in catalysts:
        tk = (cat.get("ticker") or "").upper()
        event = (cat.get("event") or "").lower()
        texts = news_text_by_ticker.get(tk, [])
        if not texts:
            valid.append(cat)
            continue
        # 检查：催化剂含财报类关键词 且 新闻中已出现同公司的财报报道
        cat_is_earnings = any(kw in event for kw in EVENT_KEYWORDS)
        if cat_is_earnings:
            news_mentions_earnings = any(
                any(kw in t for kw in EVENT_KEYWORDS) for t in texts)
            if news_mentions_earnings:
                expired.append(cat)
                continue
        valid.append(cat)
    # 更新DB：将已过期催化剂日期改为过去（不再出现在 upcoming 查询中）
    if expired:
        try:
            conn = get_conn()
            for cat in expired:
                conn.execute(
                    "UPDATE catalysts SET date=date('now','-1 day') WHERE event=? AND date>=date('now')",
                    (cat["event"],))
            conn.commit()
            conn.close()
        except Exception:
            pass
    return valid


# ── 第五步：生成日报 ─────────────────────────────
def _ceo_summary(facts, company_news, industry_news):
    """综合企业/产业动态 + 内部监控，生成 CEO 摘要与今日关注清单。"""
    payload = {"内部监控": {"价格异动Top": facts["movers"][:5], "预警": facts["alerts"], "近期催化剂": facts["catalysts"][:6]},
               "企业动态": company_news, "产业动态": industry_news}
    prompt = f"""你是投资机构的晨报主笔。基于以下今日采集的企业与产业动态，写给 CEO 的晨报摘要。

【今日信息】
{json.dumps(payload, ensure_ascii=False, default=str)}

【任务】
1. ceo_summary（4-6句）：今天最该关注什么、是否需要行动，简洁有力，不要套话。
2. priorities（3-5条）：今日关注清单，每条一句话，按重要性排序。

【输出】合法 JSON {{"ceo_summary": "...", "priorities": ["...", "..."]}}（不要 markdown 标记）。"""
    return llm_client.chat_json(prompt, tier="fast", temperature=0.4, timeout=200)


def generate(use_agent=True):
    """生成每日晨报（晨报智能体五步工作流），存库返回 briefing。"""
    facts = gather_facts()                 # 第一步：内部监控
    scope = gather_scope()                 # 第一步：被追踪企业按产业分组
    company_news, industry_news = [], []
    ceo_summary, priorities = _template_summary(facts), []
    if use_agent:
        try:
            for group, companies in scope.items():   # 第二/三/四步
                out = _analyze_group(group, companies)
                company_news.extend(out.get("company_news") or [])
                ind = out.get("industry_news")
                if ind:
                    industry_news.append(ind)
            company_news = _filter_fresh(company_news)   # 时效过滤：丢弃旧闻
            industry_news = _filter_fresh(industry_news)
            facts["catalysts"] = _validate_catalysts(facts["catalysts"], company_news)  # 交叉验证
            ceo = _ceo_summary(facts, company_news, industry_news)  # 第五步
            ceo_summary = ceo.get("ceo_summary") or _template_summary(facts)
            priorities = ceo.get("priorities") or []
        except Exception as e:
            ceo_summary = _template_summary(facts) + f"（晨报智能体失败：{str(e)[:50]}）"
            priorities = []
    briefing = {**facts, "ceo_summary": ceo_summary, "priorities": priorities,
                "company_news": company_news, "industry_news": industry_news,
                "scope": {g: [c["ticker"] for c in cs] for g, cs in scope.items()},
                "generated_at": _now()}
    _store(briefing)
    return briefing


def _store(briefing):
    conn = get_conn()
    conn.execute("""INSERT INTO briefings (briefing_type,date,title,content,priority_items,created_at)
                    VALUES (?,?,?,?,?,?)""",
                 ("morning", briefing["date"], f"每日投资晨报 {briefing['date']}",
                  json.dumps(briefing, ensure_ascii=False, default=str),
                  json.dumps(briefing.get("priorities", []), ensure_ascii=False), _now()))
    conn.commit()
    conn.close()


def latest():
    conn = get_conn()
    r = conn.execute("SELECT * FROM briefings WHERE briefing_type='morning' ORDER BY created_at DESC LIMIT 1").fetchone()
    conn.close()
    if not r:
        return None
    d = dict(r)
    try:
        d["content"] = json.loads(d["content"])
    except Exception:
        pass
    return d


def list_briefings(limit=30):
    """历史晨报列表（最新在前）。"""
    conn = get_conn()
    rows = conn.execute("""SELECT id,briefing_type,date,title,created_at FROM briefings
        WHERE briefing_type='morning' ORDER BY created_at DESC LIMIT ?""", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_briefing(briefing_id):
    """按 id 取一份晨报（含完整内容）。"""
    conn = get_conn()
    r = conn.execute("SELECT * FROM briefings WHERE id=?", (briefing_id,)).fetchone()
    conn.close()
    if not r:
        return None
    d = dict(r)
    try:
        d["content"] = json.loads(d["content"])
    except Exception:
        pass
    return d
