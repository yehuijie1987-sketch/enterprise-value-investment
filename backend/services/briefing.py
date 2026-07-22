# -*- coding: utf-8 -*-
"""晨报生成服务：程序化收集今日事实 + 智能体合成 CEO 摘要，存库供晨报视图读取。

设计：
- gather_facts()：程序化收集异动/预警/催化剂/最新分析/数据状态（快、可靠）
- generate()：事实 + 智能体 CEO 摘要（codex exec，失败回退模板）→ 存 briefings 表
- latest()：取最新晨报
"""
import json
import subprocess
import datetime
import uuid
from pathlib import Path

from database.db import get_conn
from services.orchestrator import CODEX_BIN, PROJECT_ROOT, RESULTS_DIR


def _today():
    return datetime.datetime.now().strftime("%Y-%m-%d")

def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def gather_facts():
    """程序化收集晨报事实。"""
    conn = get_conn()
    # 价格异动（最近2日涨跌幅）
    movers = []
    for c in conn.execute("SELECT id,ticker,name FROM companies").fetchall():
        ps = conn.execute("SELECT close FROM price_history WHERE company_id=? ORDER BY date DESC LIMIT 2",
                          (c["id"],)).fetchall()
        if len(ps) >= 2 and ps[1]["close"]:
            chg = round((ps[0]["close"] - ps[1]["close"]) / ps[1]["close"] * 100, 2)
            movers.append({"ticker": c["ticker"], "name": c["name"], "chg": chg, "price": round(ps[0]["close"], 2)})
    movers.sort(key=lambda x: abs(x["chg"]), reverse=True)
    # 预警（接近/触发的可证伪条件）
    alerts = [dict(r) for r in conn.execute("""SELECT co.ticker,co.name,th.condition,th.indicator,th.threshold,th.status
        FROM theses th JOIN companies co ON co.id=th.company_id WHERE th.status IN ('near','triggered')""")]
    # 催化剂（未来14天）
    catalysts = [dict(r) for r in conn.execute("""SELECT c.date,co.ticker,c.event,c.direction FROM catalysts c
        LEFT JOIN companies co ON co.id=c.company_id WHERE c.date>=date('now') ORDER BY c.date LIMIT 12""")]
    # 最近完成的分析
    recent = [dict(r) for r in conn.execute(
        "SELECT ticker,task_type,status,finished_at FROM analysis_jobs WHERE status='done' ORDER BY finished_at DESC LIMIT 5")]
    # 数据状态
    nc = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    nf = conn.execute("SELECT COUNT(*) FROM current_facts").fetchone()[0]
    lr = conn.execute("SELECT MAX(fetched_at) FROM fetch_log WHERE data_type='refresh_all'").fetchone()[0]
    conn.close()
    return {"date": _today(), "movers": movers[:8], "alerts": alerts, "catalysts": catalysts,
            "recent_analyses": recent,
            "data_status": {"company_count": nc, "facts_count": nf, "last_refresh": lr}}


def _template_summary(f):
    """模板兜底 CEO 摘要。"""
    mv = f["movers"][0] if f["movers"] else None
    mv_str = f"{mv['name']}({mv['ticker']}) {'+' if mv['chg']>=0 else ''}{mv['chg']}%" if mv else "无显著异动"
    cat_str = f["catalysts"][0]["event"][:30] if f["catalysts"] else "近期无"
    return (f"今日（{f['date']}）监控 {f['data_status']['company_count']} 家公司。"
            f"最大异动：{mv_str}。预警：{len(f['alerts'])} 条可证伪条件接近/触发。"
            f"未来催化剂 {len(f['catalysts'])} 个，最近：{cat_str}。")


def generate(use_agent=True):
    """生成晨报并存库。返回 briefing dict。"""
    facts = gather_facts()
    summary = _template_summary(facts)
    role_briefs = {}
    if use_agent:
        try:
            out = _run_briefing_agent(facts)
            summary = out.get("ceo_summary", summary)
            role_briefs = out.get("role_briefs", {})
        except Exception as e:
            summary = _template_summary(facts) + f"（智能体摘要失败：{str(e)[:50]}）"
    briefing = {**facts, "ceo_summary": summary, "role_briefs": role_briefs, "generated_at": _now()}
    _store(briefing)
    return briefing


def _run_briefing_agent(facts):
    """codex exec 合成 CEO 摘要 + 四角色简报。"""
    job_id = "brief_" + uuid.uuid4().hex[:8]
    result_file = RESULTS_DIR / f"{job_id}.json"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    facts_json = json.dumps(facts, ensure_ascii=False, indent=1, default=str)
    schema = {"ceo_summary": "3-5句CEO摘要",
              "role_briefs": {"risk": "风控一句话", "industry": "行业一句话",
                              "financial": "财务一句话", "valuation": "估值一句话"}}
    prompt = f"""你是「企业价值投资分析台」的晨报汇总智能体。基于以下今日数据生成晨报摘要。

【今日数据】
{facts_json}

【任务】
1. ceo_summary：写给 CEO 的摘要（3-5句），点明今天最该关注什么（异动/预警/催化剂），简洁有力，不要套话。
2. role_briefs：四个角色各一句话简报（risk风控 / industry行业 / financial财务 / valuation估值）。

【输出】用文件工具把结果写成合法 JSON 到 {result_file}，格式：
{json.dumps(schema, ensure_ascii=False, indent=1)}
只写这个文件，不要做其他事。"""
    cmd = [CODEX_BIN, "exec", "--ephemeral", "--skip-git-repo-check",
           "--sandbox", "workspace-write", "-C", str(PROJECT_ROOT), prompt]
    subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=str(PROJECT_ROOT))
    if result_file.exists():
        return json.loads(result_file.read_text(encoding="utf-8"))
    raise RuntimeError("智能体未产出摘要文件")


def _store(briefing):
    conn = get_conn()
    conn.execute("""INSERT INTO briefings (briefing_type,date,title,content,priority_items,created_at)
                    VALUES (?,?,?,?,?,?)""",
                 ("morning", briefing["date"], f"晨报 {briefing['date']}",
                  json.dumps(briefing, ensure_ascii=False, default=str),
                  json.dumps(briefing.get("alerts", []), ensure_ascii=False), _now()))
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
