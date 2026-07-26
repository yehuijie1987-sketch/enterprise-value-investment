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
import re
import subprocess
import uuid
import datetime
from pathlib import Path

from database.db import get_conn
from services.orchestrator import CODEX_BIN, PROJECT_ROOT, RESULTS_DIR
from services import llm_client

SPEAKER_ORDER = ["industry", "financial", "valuation", "risk"]
DEBATE_ORDER = ["risk", "industry", "financial", "valuation"]
SPEAKER_NAMES = {"moderator": "主持人", "industry": "行业研究员", "financial": "财务分析师",
                 "valuation": "估值分析师", "risk": "风控专员", "ceo": "CEO"}
SPEAKER_SKILLS = {"industry": "industry-analyst", "financial": "financial-analyst",
                  "valuation": "value-investment-analyst", "risk": "risk-controller"}

_ROLE_FOCUS = {
    "industry": "行业研究员：看产业景气、产业链位置、需求传导、竞争格局。你有产业链条地图数据（公司上下文中的'产业链位置'和'⚡传导信号'），请基于这些结构化数据分析，不要泛泛而谈。",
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


def list_meetings(limit=30):
    """历史会议列表（最新在前），含决议字段。"""
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT id,topic,ticker,phase,status,summary,decision,created_at "
        "FROM meetings ORDER BY created_at DESC LIMIT ?", (limit,))]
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
    conn.close()

    lines = [f"公司：{co['name']}（{ticker}，{co['group_name']}）"]
    if f:
        lines.append(f"现价 {f['price']} {f['currency']} | PE {f['pe_ttm']} | PB {f['pb']} | ROE {f['roe']}% | 毛利率 {f['gross_margin']}%")
    if fins:
        trend = "；".join(f"{r['period']}营收{round(r['revenue']/1e8,1) if r['revenue'] else '?'}亿/毛利{r['gross_margin']}%" for r in fins)
        lines.append(f"近四季：{trend}")

    # 新版：从产业链条地图读取公司位置（替代旧 industry_context 表）
    try:
        from services.industry_tracking import get_company_industry_context, get_company_transmissions
        chain_positions = get_company_industry_context(cid)
        if chain_positions:
            for cp in chain_positions:
                lines.append(f"产业链位置：{cp['industry_name']} / {cp['chain_name']} / {cp['node_name']}（市占{cp.get('market_share','')}）")
        # 活跃传导信号
        signals = get_company_transmissions(cid, active_only=True)
        if signals:
            for s in signals[:3]:
                lines.append(f"⚡传导信号：[{s['industry_name']}] {s['event_title']} → {s['direction']}/{s['strength']}（{s.get('action_hint','')}）")
    except ImportError:
        pass

    return "\n".join(lines)


def _format_history(meeting_id):
    msgs = get_messages(meeting_id)
    return "\n".join(f"{m['speaker_name']}：{m['content']}" for m in msgs)


# ── 智能体发言 ────────────────────────────────────
def _agent_speak(meeting_id, role, instruction):
    """智能体发言：直连 LLM API（快，秒级）。"""
    meeting = get_meeting_meta(meeting_id)
    ticker, topic = meeting["ticker"], meeting["topic"]
    ctx = _gather_company_context(ticker)
    history = _format_history(meeting_id)
    role_name = SPEAKER_NAMES[role]
    prompt = f"""你是投资小组的【{role_name}】，正在开投资决策会议。

【你的视角】{_ROLE_FOCUS[role]}
【议题】{topic}（公司：{ticker}）
【公司数据（已备好）】
{ctx}

【会议记录】
{history}

【轮到你发言】{instruction}
要求：观点鲜明、有数据支撑；不同意前面观点就直接、具体地反驳。发言 150 字内。直接输出发言内容，不要任何前缀或标题。"""
    try:
        speech = llm_client.chat(prompt, tier="fast", temperature=0.7, max_tokens=600)
    except Exception as e:
        speech = f"（发言失败：{str(e)[:80]}）"
    speech = speech.strip()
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


def _build_decision_prompt(meeting):
    history = _format_history(meeting["id"])
    return f"""你是投资会议主持人。汇总以下讨论，形成结构化会议决议。

【议题】{meeting['topic']}（{meeting['ticker']}）
【完整讨论】
{history}

【任务】归纳各方观点与分歧、风控的关键警告，给出明确决议。

【输出】直接输出以下结构的合法 JSON（不要写文件，不要 markdown 标记）：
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


def generate_decision(meeting_id):
    """生成会议决议（存为待确认，不回灌、不结束会议，可多次生成）。对应反馈 5.7 + 5.8。"""
    meeting = get_meeting_meta(meeting_id)
    if not meeting:
        raise ValueError("meeting not found")
    summary = "（总结生成失败）"
    decision = None
    try:
        data = llm_client.chat_json(_build_decision_prompt(meeting), tier="strong", temperature=0.3)
        summary = data.get("summary", summary)
        decision = data.get("decision")
    except Exception as e:
        summary = f"（总结失败：{str(e)[:60]}）"
    conn = get_conn()
    conn.execute("UPDATE meetings SET summary=?, decision=?, decision_status='pending' WHERE id=?",
                 (summary, json.dumps(decision, ensure_ascii=False) if decision else None, meeting_id))
    conn.commit()
    conn.close()
    _add_message(meeting_id, "moderator", f"【会议决议·待确认】{summary}")
    return get_messages(meeting_id)[-1]


# 决策动作 → 公司跟踪状态映射
_ACTION_TO_LEVEL = {
    "建仓": ("holding", 1), "加仓": ("holding", 1), "持有": ("holding", 1),
    "减仓": ("reducing", 1), "清仓": ("exited", 0), "观望": ("watch", 0),
}


def _apply_decision_to_company(meeting_id, ticker, decision):
    """把会议决议回灌到公司：跟踪状态 + 仓位 + 论点 + 证伪条件。不改变会议状态。"""
    conn = get_conn()
    co = conn.execute("SELECT id FROM companies WHERE ticker=?", (ticker,)).fetchone()
    if not co or not decision:
        conn.commit(); conn.close()
        return
    cid = co["id"]
    action = (decision.get("action") or "").strip()
    if action in _ACTION_TO_LEVEL:
        level, is_hold = _ACTION_TO_LEVEL[action]
        conn.execute("UPDATE companies SET tracking_level=?, is_holding=? WHERE id=?", (level, is_hold, cid))
    pos = decision.get("position_pct")
    if pos is not None:
        conn.execute("UPDATE companies SET position_pct=? WHERE id=?", (pos, cid))
    rationale = decision.get("rationale")
    if rationale:
        conn.execute("UPDATE companies SET thesis_summary=? WHERE id=?", (f"[会议决议·{action}] {rationale}", cid))
    for nc in (decision.get("new_conditions") or []):
        if isinstance(nc, dict) and nc.get("condition"):
            conn.execute("""INSERT INTO theses
                (company_id,thesis_type,condition,indicator,threshold,check_frequency,status,source_job)
                VALUES (?,?,?,?,?,?,?,?)""",
                (cid, "falsifiable", nc.get("condition"), nc.get("indicator"),
                 nc.get("threshold"), nc.get("check_frequency"), "valid", f"meeting:{meeting_id}"))
    conn.commit()
    conn.close()


def approve_decision(meeting_id):
    """确认回灌会议决议到数据库（反馈 5.8：先看再回灌）。"""
    meeting = get_meeting_meta(meeting_id)
    if not meeting:
        raise ValueError("meeting not found")
    decision = None
    if meeting.get("decision"):
        try:
            decision = json.loads(meeting["decision"])
        except Exception:
            decision = None
    _apply_decision_to_company(meeting_id, meeting["ticker"], decision)
    conn = get_conn()
    conn.execute("UPDATE meetings SET decision_status='approved' WHERE id=?", (meeting_id,))
    conn.commit()
    conn.close()
    _add_message(meeting_id, "moderator", "【决议已回灌】上述会议决议已写入公司跟踪状态与证伪台账。")
    return get_messages(meeting_id)[-1]


def discard_decision(meeting_id):
    """丢弃会议决议，不回灌（反馈 5.8）。"""
    meeting = get_meeting_meta(meeting_id)
    if not meeting:
        raise ValueError("meeting not found")
    conn = get_conn()
    conn.execute("UPDATE meetings SET decision_status='discarded' WHERE id=?", (meeting_id,))
    conn.commit()
    conn.close()
    _add_message(meeting_id, "moderator", "【决议已丢弃】上述决议未回灌系统。")
    return get_messages(meeting_id)[-1]


def close_meeting(meeting_id):
    """正式会议流程兼容入口：生成待确认决议（不再自动回灌/结束）。"""
    return generate_decision(meeting_id)

# ══════════ 群聊模式（新）══════════════════════════
# 用户发一条消息 → 四个智能体自动从各自专业视角回复，无需手动推进。

def start_chat(ticker=None, topic=None):
    """开始一个群聊会话（轻量，不需要议题也能聊）。"""
    mid = uuid.uuid4().hex[:12]
    conn = get_conn()
    conn.execute("INSERT INTO meetings (id,topic,ticker,phase,status) VALUES (?,?,?,?,?)",
                 (mid, topic or "自由讨论", ticker or "", "chat", "active"))
    conn.commit()
    conn.close()
    return mid


# @提及映射：CEO 可 @某智能体点名回答（支持全称/简称/英文）
_MENTION_MAP = {
    "行业研究员": "industry", "财务分析师": "financial", "估值分析师": "valuation", "风控专员": "risk",
    "行业": "industry", "财务": "financial", "估值": "valuation", "风控": "risk",
    "industry": "industry", "financial": "financial", "valuation": "valuation", "risk": "risk",
}


def _parse_mention(text):
    """解析消息开头的 @某智能体，返回 (role, 去掉@后的正文)。无@返回 (None, 原文)。"""
    t = text.strip()
    m = re.match(r'^[@＠]\s*([^\s@＠,，。！？]+)', t)
    if m:
        role = _MENTION_MAP.get(m.group(1))
        if role:
            return role, t[m.end():].strip()
    return None, text


def group_respond(meeting_id, user_message):
    """用户发消息后智能体回复。@某智能体时仅其点名回答；否则四个依次回复（含观点碰撞）。"""
    meeting = get_meeting_meta(meeting_id)
    if not meeting:
        raise ValueError("meeting not found")
    ticker = meeting.get("ticker") or ""

    # 记录用户消息
    _add_message(meeting_id, "ceo", user_message)

    # 构建上下文
    company_ctx = _gather_company_context(ticker) if ticker else "（未指定公司，讨论市场/组合层面问题）"

    target, clean_msg = _parse_mention(user_message)
    speakers = [target] if target else SPEAKER_ORDER

    new_msgs = []
    for idx, role in enumerate(speakers):
        focus = _ROLE_FOCUS[role]
        history = _format_history(meeting_id)  # 每轮刷新：能看到前面同事本轮发言，才能碰撞
        if target:
            note = f"\n- 【CEO 点名】CEO 专门 @你（{SPEAKER_NAMES[role]}）请你回答，请从你的专业角度针对性、深入地回应 CEO 的问题。"
            ceo_said = clean_msg or user_message
        else:
            note = ""
            if idx > 0:
                note = "\n- 【观点碰撞·必须】本轮前面已有同事发言，你必须明确回应其中至少一个具体观点：要么点名赞同并补充论据，要么点名指出其漏洞/数据问题并反驳，不要泛泛而谈。"
            ceo_said = user_message
        prompt = f"""你是一家价值投资机构的「{SPEAKER_NAMES[role]}」，正在参加投资小组群聊。

【你的专业视角】{focus}

【讨论的公司/背景】
{company_ctx}

【完整聊天记录】
{history}

【CEO 刚说】{ceo_said}

【要求】
- 从你的专业角度回应 CEO 的问题/观点，给出有价值的分析{note}
- 简洁有力，150-250字，不要废话
- 直接说内容，不要写"作为XX分析师"之类的开头
- 不要输出 JSON，直接输出你的发言文字"""

        try:
            reply = llm_client.chat(prompt, tier="fast", temperature=0.7, max_tokens=600)
            reply = reply.strip()
        except Exception as e:
            reply = f"（{SPEAKER_NAMES[role]}暂时无法发言：{str(e)[:50]}）"

        _add_message(meeting_id, role, reply)
        new_msgs.append({"speaker_role": role, "speaker_name": SPEAKER_NAMES[role], "content": reply})

    return new_msgs
