# -*- coding: utf-8 -*-
"""智能体群聊会议引擎。

四个智能体像真实投资小组一样开会辩论：
- 首轮陈述（行业→财务→估值→风控）
- 交叉辩论（风控先反驳→其他人回应）
- CEO 随时插话→相关方回应
- 主持人总结→会议决议

每个智能体发言 = 一次 codex exec 调用，输入含完整会议上下文。
"""
import json
import subprocess
import uuid
import datetime
from pathlib import Path

from database.db import get_conn
from services.orchestrator import CODEX_BIN, PROJECT_ROOT, RESULTS_DIR

SPEAKER_ORDER = ["industry", "financial", "valuation", "risk"]
DEBATE_ORDER = ["risk", "industry", "financial", "valuation"]
SPEAKER_NAMES = {"moderator": "主持人", "industry": "行业研究员", "financial": "财务分析师",
                 "valuation": "估值分析师", "risk": "风控专员", "ceo": "CEO"}
SPEAKER_SKILLS = {"industry": "industry-analyst", "financial": "financial-analyst",
                  "valuation": "value-investment-analyst", "risk": "risk-controller"}

_ROLE_FOCUS = {
    "industry": "行业研究员：看产业景气、产业链位置、需求传导、竞争格局。",
    "financial": "财务分析师：看营收/利润趋势、毛利率、现金流、盈利质量。",
    "valuation": "估值分析师：看 PE/PB/ROE、内在价值、安全边际、贵不贵。",
    "risk": "风控专员：专挑风险、反驳乐观、压力测试、可证伪条件。你是反对派。",
}


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ── 数据访问 ──────────────────────────────────────
def get_meeting_meta(meeting_id):
    conn = get_conn()
    r = conn.execute("SELECT * FROM meetings WHERE id=?", (meeting_id,)).fetchone()
    conn.close()
    return dict(r) if r else None


def get_messages(meeting_id):
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM meeting_messages WHERE meeting_id=? ORDER BY seq", (meeting_id,))]
    conn.close()
    return rows


def _next_seq(meeting_id):
    conn = get_conn()
    r = conn.execute("SELECT MAX(seq) m FROM meeting_messages WHERE meeting_id=?", (meeting_id,)).fetchone()
    conn.close()
    return (r["m"] or 0) + 1


def _add_message(meeting_id, role, content):
    conn = get_conn()
    conn.execute("INSERT INTO meeting_messages (meeting_id,seq,speaker_role,speaker_name,content) VALUES (?,?,?,?,?)",
                 (meeting_id, _next_seq(meeting_id), role, SPEAKER_NAMES.get(role, role), content))
    conn.commit()
    conn.close()


def _set_phase(meeting_id, phase):
    conn = get_conn()
    conn.execute("UPDATE meetings SET phase=? WHERE id=?", (phase, meeting_id))
    conn.commit()
    conn.close()


def _current_phase_messages(meeting_id):
    """当前阶段的消息（最后一条主持人消息之后的）。"""
    msgs = get_messages(meeting_id)
    last_mod = -1
    for i, m in enumerate(msgs):
        if m["speaker_role"] == "moderator":
            last_mod = i
    return msgs[last_mod + 1:] if last_mod >= 0 else msgs


# ── 公司上下文（精简，喂给发言智能体）──────────────
def _gather_company_context(ticker):
    conn = get_conn()
    co = conn.execute("SELECT * FROM companies WHERE ticker=?", (ticker,)).fetchone()
    if not co:
        conn.close()
        return f"公司 {ticker} 不在追踪列表。"
    cid = co["id"]
    f = conn.execute("SELECT * FROM current_facts WHERE company_id=?", (cid,)).fetchone()
    fins = conn.execute("""SELECT period,revenue,gross_margin,net_margin FROM financial_history
        WHERE company_id=? ORDER BY period DESC LIMIT 4""", (cid,)).fetchall()
    ind = conn.execute("SELECT * FROM industry_context WHERE company_id=?", (cid,)).fetchone()
    conn.close()

    lines = [f"公司：{co['name']}（{ticker}，{co['group_name']}）"]
    if f:
        lines.append(f"现价 {f['price']} {f['currency']} | PE {f['pe_ttm']} | PB {f['pb']} | ROE {f['roe']}% | 毛利率 {f['gross_margin']}%")
    if fins:
        trend = "；".join(f"{r['period']}营收{round(r['revenue']/1e8,1) if r['revenue'] else '?'}亿/毛利{r['gross_margin']}%" for r in fins)
        lines.append(f"近四季：{trend}")
    if ind:
        lines.append(f"产业：{ind['industry']}（景气{ind['sentiment']}）| 链位置：{ind['chain_position']} | 传导：{ind['transmission_direction']}/{ind['transmission_strength']} | 瓶颈：{ind['bottleneck']}")
    return "\n".join(lines)


def _format_history(meeting_id):
    msgs = get_messages(meeting_id)
    return "\n".join(f"{m['speaker_name']}：{m['content']}" for m in msgs)


# ── 智能体发言 ────────────────────────────────────
def _agent_speak(meeting_id, role, instruction):
    meeting = get_meeting_meta(meeting_id)
    ticker, topic = meeting["ticker"], meeting["topic"]
    ctx = _gather_company_context(ticker)
    history = _format_history(meeting_id)
    role_name = SPEAKER_NAMES[role]
    skill = SPEAKER_SKILLS[role]
    seq = _next_seq(meeting_id)
    result_file = RESULTS_DIR / f"meeting_{meeting_id}_{role}_{seq}.json"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    prompt = f"""你是投资小组的【{role_name}】，正在开投资决策会议。请基于下面已提供的数据直接发言。

【你的视角】{_ROLE_FOCUS[role]}
【议题】{topic}（公司：{ticker}）
【公司数据（已备好，无需再查）】
{ctx}

【会议记录】
{history}

【轮到你】{instruction}

【硬性要求】
- 不要联网搜索、不要调用任何工具查数据、不要写报告——数据已提供，直接基于它发言
- 观点鲜明、有数据支撑；不同意前面观点就直接反驳
- 发言 150 字内
- 唯一动作：用文件写入工具把 {{"speech": "你的发言"}} 写成合法 JSON 到 {result_file}，然后结束。不要做其他任何事。"""

    cmd = [CODEX_BIN, "exec", "--ephemeral", "--skip-git-repo-check",
           "--sandbox", "workspace-write", "-C", str(PROJECT_ROOT), "-"]
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=600, cwd=str(PROJECT_ROOT))
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "")[-300:]
            _add_message(meeting_id, role, f"（发言失败 exit={proc.returncode}：{err[:150]}）")
            return None
    except subprocess.TimeoutExpired:
        _add_message(meeting_id, role, "（发言超时 600s）")
        return None
    except Exception as e:
        _add_message(meeting_id, role, f"（发言异常 {type(e).__name__}：{str(e)[:120]}）")
        return None

    speech = "（智能体未产出发言）"
    if result_file.exists():
        try:
            speech = json.loads(result_file.read_text(encoding="utf-8"))["speech"]
        except Exception as e:
            speech = f"（发言解析失败：{str(e)[:60]}）"
    _add_message(meeting_id, role, speech)
    return speech


# ── 发言人选择 ────────────────────────────────────
def get_next_speaker(meeting_id):
    """返回 (role, instruction)，若当前阶段无人待发言返回 None。"""
    meeting = get_meeting_meta(meeting_id)
    phase = meeting["phase"]
    phase_msgs = _current_phase_messages(meeting_id)
    spoken = [m["speaker_role"] for m in phase_msgs if m["speaker_role"] in SPEAKER_ORDER]

    if phase == "round1":
        for role in SPEAKER_ORDER:
            if role not in spoken:
                return role, "陈述你的专业观点（200字内，有数据支撑）"
        return None
    elif phase == "debate":
        for role in DEBATE_ORDER:
            if role not in spoken:
                if role == "risk":
                    return role, "反驳其他人刚才的乐观观点，尖锐指出被忽视的风险（150字内）"
                return role, "回应风控专员的质疑，捍卫或修正你的观点（150字内）"
        return None
    return None


# ── 会议流程控制 ──────────────────────────────────
def start_meeting(topic, ticker):
    meeting_id = uuid.uuid4().hex[:12]
    conn = get_conn()
    conn.execute("INSERT INTO meetings (id,topic,ticker,phase,status) VALUES (?,?,?,?,?)",
                 (meeting_id, topic, ticker, "round1", "active"))
    conn.commit()
    conn.close()
    _add_message(meeting_id, "moderator",
                 f"各位，今天讨论：「{topic}」（{ticker}）。请按 行业→财务→估值→风控 顺序陈述观点，每人 200 字内。")
    return meeting_id


def advance(meeting_id):
    """推进会议到下一位发言者（或阶段转换）。返回新消息或 None。"""
    meeting = get_meeting_meta(meeting_id)
    if not meeting or meeting["status"] != "active":
        return None
    nxt = get_next_speaker(meeting_id)
    if nxt:
        role, instruction = nxt
        _agent_speak(meeting_id, role, instruction)
        return get_messages(meeting_id)[-1]
    # 当前阶段无人待发言 → 阶段转换
    return _transition_phase(meeting_id)


def _transition_phase(meeting_id):
    meeting = get_meeting_meta(meeting_id)
    phase = meeting["phase"]
    if phase == "round1":
        _add_message(meeting_id, "moderator", "首轮陈述完毕。进入辩论环节——风控专员先反驳，其他人随后回应。")
        _set_phase(meeting_id, "debate")
        _agent_speak(meeting_id, "risk", "反驳其他人刚才的乐观观点，尖锐指出被忽视的风险（150字内）")
        return get_messages(meeting_id)[-1]
    elif phase == "debate":
        return close_meeting(meeting_id)
    return None


def _pick_respondent(text):
    """根据 CEO 发言内容选最相关的回应者。"""
    rules = [("风险", "risk"), ("止损", "risk"), ("下行", "risk"), ("跌", "risk"),
             ("估值", "valuation"), ("贵", "valuation"), ("便宜", "valuation"), ("价格", "valuation"),
             ("财务", "financial"), ("毛利", "financial"), ("现金流", "financial"), ("利润", "financial"),
             ("行业", "industry"), ("产业", "industry"), ("竞争", "industry")]
    for kw, role in rules:
        if kw in text:
            return role
    return "risk"  # 默认让风控（反对派）回应


def ceo_speak(meeting_id, content):
    """CEO 插话，并触发最相关的智能体回应。"""
    _add_message(meeting_id, "ceo", content)
    meeting = get_meeting_meta(meeting_id)
    if meeting["status"] != "active":
        return get_messages(meeting_id)[-1]
    respondent = _pick_respondent(content)
    _agent_speak(meeting_id, respondent, f"CEO 刚说：「{content}」。请针对 CEO 的话直接回应（150字内）。")
    return get_messages(meeting_id)[-1]


def close_meeting(meeting_id):
    """主持人汇总讨论，生成结构化会议决议并回灌数据库。"""
    history = _format_history(meeting_id)
    meeting = get_meeting_meta(meeting_id)
    result_file = RESULTS_DIR / f"meeting_{meeting_id}_summary.json"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    prompt = f"""你是投资会议主持人。汇总以下讨论，形成结构化会议决议。

【议题】{meeting['topic']}（{meeting['ticker']}）
【完整讨论】
{history}

【任务】归纳各方观点与分歧、风控的关键警告，给出明确决议。

【输出】用文件工具把以下结构的合法 JSON 写到 {result_file}（只写这个文件）：
{{
  "summary": "会议总结（200字内：各方观点、分歧、风控警告、最终结论）",
  "decision": {{
    "action": "建仓/加仓/持有/减仓/清仓/观望 之一",
    "position_pct": 建议仓位百分比数字（如 3，不确定填 null）,
    "stop_loss": 止损价数字（无则 null）,
    "rationale": "决策理由（一句话）",
    "new_conditions": [
      {{"condition": "新的可证伪条件", "indicator": "监控指标", "threshold": "触发阈值", "check_frequency": "季度/月度/事件"}}
    ]
  }}
}}"""
    cmd = [CODEX_BIN, "exec", "--ephemeral", "--skip-git-repo-check",
           "--sandbox", "workspace-write", "-C", str(PROJECT_ROOT), "-"]
    summary = "（总结生成失败）"
    decision = None
    try:
        subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=600, cwd=str(PROJECT_ROOT))
        if result_file.exists():
            data = json.loads(result_file.read_text(encoding="utf-8"))
            summary = data.get("summary", summary)
            decision = data.get("decision")
    except Exception as e:
        summary = f"（总结失败：{str(e)[:60]}）"

    _add_message(meeting_id, "moderator", f"【会议决议】{summary}")
    # 回灌决策到数据库
    _apply_decision(meeting_id, meeting["ticker"], decision, summary)
    return get_messages(meeting_id)[-1]


# 决策动作 → 公司跟踪状态映射
_ACTION_TO_LEVEL = {
    "建仓": ("holding", 1), "加仓": ("holding", 1), "持有": ("holding", 1),
    "减仓": ("reducing", 1), "清仓": ("exited", 0), "观望": ("watch", 0),
}


def _apply_decision(meeting_id, ticker, decision, summary):
    """把会议决议回灌数据库：公司状态 + 证伪条件 + 决议存档。"""
    conn = get_conn()
    co = conn.execute("SELECT id FROM companies WHERE ticker=?", (ticker,)).fetchone()
    # 决议存档到 meetings
    conn.execute("UPDATE meetings SET phase='done', status='done', summary=?, decision=? WHERE id=?",
                 (summary, json.dumps(decision, ensure_ascii=False) if decision else None, meeting_id))
    if not co or not decision:
        conn.commit(); conn.close()
        return
    cid = co["id"]
    action = (decision.get("action") or "").strip()
    # 更新公司跟踪状态
    if action in _ACTION_TO_LEVEL:
        level, is_hold = _ACTION_TO_LEVEL[action]
        conn.execute("UPDATE companies SET tracking_level=?, is_holding=? WHERE id=?", (level, is_hold, cid))
    # 更新建议仓位与论点摘要
    pos = decision.get("position_pct")
    if pos is not None:
        conn.execute("UPDATE companies SET position_pct=? WHERE id=?", (pos, cid))
    rationale = decision.get("rationale")
    if rationale:
        conn.execute("UPDATE companies SET thesis_summary=? WHERE id=?", (f"[会议决议·{action}] {rationale}", cid))
    # 新的可证伪条件入 theses 表
    for nc in (decision.get("new_conditions") or []):
        if isinstance(nc, dict) and nc.get("condition"):
            conn.execute("""INSERT INTO theses
                (company_id,thesis_type,condition,indicator,threshold,check_frequency,status,source_job)
                VALUES (?,?,?,?,?,?,?,?)""",
                (cid, "falsifiable", nc.get("condition"), nc.get("indicator"),
                 nc.get("threshold"), nc.get("check_frequency"), "valid", f"meeting:{meeting_id}"))
    conn.commit()
    conn.close()
