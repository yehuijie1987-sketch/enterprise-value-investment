# -*- coding: utf-8 -*-
"""产业深度分析：产业研究员智能体遵循 industry-analyst skill 框架，
产出完整产业深度分析报告（DOCX）+ 结构化产业分析（回灌 industry_context）。

产业→公司映射用 C 方案：智能体识别 key_players + 现有分组(group_name)兜底。
"""
import json
import datetime
from pathlib import Path

from database.db import get_conn
from services import llm_client
from services.orchestrator import ANALYSIS_TOOLS, _execute_tool

# 产业分析框架：优先仓库内置（可移植），兜底 ~/.codex/skills（本机开发）
_REPO_INDUSTRY_FRAMEWORK = Path(__file__).resolve().parent.parent / "frameworks" / "industry_V1.0.md"
INDUSTRY_FRAMEWORK_PATH = Path.home() / ".codex/skills/industry-analyst/references/产业追踪分析框架_V1.0_完整版.md"

# 产业分析结构化输出契约
INDUSTRY_SCHEMA = {
    "industry": "产业名称",
    "sentiment": "景气状态：扩张/复苏/筑底/收缩",
    "sentiment_detail": "景气说明（2-3句）",
    "cycle_position": "周期位置",
    "value_chain": "产业链结构（上游→中游→下游）",
    "key_players": [{"name": "公司名", "ticker": "代码", "position": "产业链位置", "thesis": "核心判断"}],
    "key_indicators": [{"name": "指标名", "current": "当前值", "signal": "领先/同步/滞后"}],
    "drivers": ["驱动因素"],
    "risks": ["风险"],
    "catalysts": [{"date": "日期", "event": "事件", "direction": "正面/负面"}],
    "industry_thesis": "产业核心判断（2-3句）",
    "report_markdown": "完整产业深度报告（markdown，按框架15章）",
    "analyzed_at": "YYYY-MM-DD",
}


def _load_industry_framework():
    for path in (_REPO_INDUSTRY_FRAMEWORK, INDUSTRY_FRAMEWORK_PATH):
        try:
            if path.exists():
                return path.read_text(encoding="utf-8")
        except Exception:
            continue
    return ""


def industry_analyze(industry):
    """产业研究员智能体做产业深度分析（联网研究 + tool calling + 完整报告）。"""
    framework = _load_industry_framework()
    schema_json = json.dumps(INDUSTRY_SCHEMA, ensure_ascii=False, indent=1)
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    system = f"""{framework}

你是资深产业研究员。请充分使用工具（web_search 查最新产业数据、get_company_financials 查关键公司财务）做深入研究，多轮求证。"""
    user = f"""【分析任务】对「{industry}」产业做深度分析（Initiation 首次覆盖模式）。
【当前日期】{today}

请按框架完成完整产业深度分析：产业全景、产业链定位与竞争格局、技术路线、行业财务、估值、多空辩论、风险矩阵、催化剂日历、跨产业联动等。

【输出要求】只输出一个结构化 JSON（字段如下）：
{schema_json}

其中：
- key_players：识别产业链关键玩家（公司名 + 股票代码 + 产业链位置 + 核心判断），尽量给准确代码
- report_markdown：完整的产业深度报告（markdown 格式，按框架章节组织，3000-6000字）
- 最终的 JSON 直接作为最后回复输出，不要 markdown 代码块标记。"""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    text = llm_client.chat_with_tools(messages, ANALYSIS_TOOLS, _execute_tool,
                                      tier="strong", temperature=0.4, max_tokens=6000, max_iterations=5)
    try:
        return _extract_json(text)
    except ValueError:
        # 模型返回了文字分析而非 JSON：回退一次，让它整理成 JSON
        return _convert_to_json(text, industry)


def _convert_to_json(text, industry):
    """回退：把模型的文字分析整理成结构化 JSON。"""
    schema_json = json.dumps(INDUSTRY_SCHEMA, ensure_ascii=False, indent=1)
    prompt = f"""把以下关于「{industry}」产业的分析内容，整理成结构化 JSON。
字段结构如下（report_markdown 放完整的产业报告正文）：
{schema_json}

【分析内容】
{text[:7000]}

只输出合法 JSON，不要任何额外文字或 markdown 代码块标记。"""
    return llm_client.chat_json(prompt, tier="strong", temperature=0.2, max_tokens=8000)


def _extract_json(text):
    text = (text or "").strip()
    if "```" in text:
        for part in text.split("```"):
            part = part.strip()
            if part.startswith("json"):
                part = part[4:].strip()
            if part.startswith("{"):
                text = part
                break
    try:
        return json.loads(text)
    except Exception:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            pass
    raise ValueError(f"无法提取产业分析 JSON：{text[:100]}")


def generate_industry_docx(industry, analysis):
    """把产业报告 markdown 转成 DOCX。返回文件路径。"""
    from docx import Document
    from docx.shared import Pt, RGBColor
    doc = Document()
    # 标题
    title = doc.add_heading(f"{industry}产业深度分析报告", level=0)
    doc.add_paragraph(f"产业研究员 · {analysis.get('analyzed_at', '')} · Initiation 首次覆盖")
    doc.add_paragraph(f"景气：{analysis.get('sentiment', '')} | 周期位置：{analysis.get('cycle_position', '')}")
    doc.add_paragraph("")
    # 正文 markdown 转 DOCX（简易转换：标题 + 段落）
    md = analysis.get("report_markdown", "")
    for line in md.split("\n"):
        line = line.rstrip()
        if not line:
            continue
        if line.startswith("### "):
            doc.add_heading(line[4:].strip(), level=3)
        elif line.startswith("## "):
            doc.add_heading(line[3:].strip(), level=2)
        elif line.startswith("# "):
            doc.add_heading(line[2:].strip(), level=1)
        elif line.startswith("- ") or line.startswith("* "):
            doc.add_paragraph(line[2:].strip(), style="List Bullet")
        else:
            doc.add_paragraph(line)
    out_dir = Path(__file__).resolve().parent.parent.parent / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    date = analysis.get("analyzed_at", datetime.datetime.now().strftime("%Y%m%d"))
    out_path = out_dir / f"{industry}产业深度分析报告_{date}.docx"
    doc.save(str(out_path))
    return str(out_path)


def backfill_industry_context(industry, analysis):
    """C方案回灌：智能体识别的 key_players + 现有分组(group_name)兜底 → 更新这些公司的 industry_context。"""
    conn = get_conn()
    # 收集目标公司 ticker：key_players（智能体识别）
    tickers = set()
    for p in analysis.get("key_players", []):
        tk = (p.get("ticker") or "").strip()
        if tk:
            tickers.add(tk)
    # 分组兜底：找 group_name 含产业关键词的公司
    industry_keywords = [industry]
    for kw in industry_keywords:
        for r in conn.execute("SELECT ticker FROM companies WHERE group_name LIKE ?", (f"%{kw}%",)):
            tickers.add(r["ticker"])
    # 更新每个公司的 industry_context
    updated = []
    for tk in tickers:
        co = conn.execute("SELECT id FROM companies WHERE ticker=?", (tk,)).fetchone()
        if not co:
            continue
        # 找该公司在 key_players 里的位置/判断
        position, thesis = "", analysis.get("industry_thesis", "")
        for p in analysis.get("key_players", []):
            if (p.get("ticker") or "").strip() == tk:
                position = p.get("position", "")
                thesis = p.get("thesis", thesis)
                break
        conn.execute("""INSERT INTO industry_context
            (company_id, industry, sentiment, sentiment_detail, chain_position,
             transmission_direction, transmission_strength, transmission_lag, transmission_path,
             bottleneck, key_indicators, industry_thesis, industry_risks, source_job, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))
            ON CONFLICT(company_id) DO UPDATE SET
              industry=excluded.industry, sentiment=excluded.sentiment, sentiment_detail=excluded.sentiment_detail,
              chain_position=excluded.chain_position, industry_thesis=excluded.industry_thesis,
              industry_risks=excluded.industry_risks, source_job=excluded.source_job, updated_at=datetime('now','localtime')""",
            (co["id"], analysis.get("industry"), analysis.get("sentiment"), analysis.get("sentiment_detail"),
             position, "正面", "强", "见产业报告", analysis.get("value_chain", ""),
             "", json.dumps(analysis.get("key_indicators", []), ensure_ascii=False),
             thesis, json.dumps(analysis.get("risks", []), ensure_ascii=False),
             f"industry:{industry}"))
        updated.append(tk)
    conn.commit()
    conn.close()
    return updated


def run_industry_analysis(industry):
    """完整产业深度分析流程：分析 → DOCX 报告 → 回灌。返回 {analysis, report_path, updated_companies}。"""
    analysis = industry_analyze(industry)
    analysis["industry"] = analysis.get("industry", industry)
    analysis["analyzed_at"] = analysis.get("analyzed_at", datetime.datetime.now().strftime("%Y-%m-%d"))
    report_path = generate_industry_docx(industry, analysis)
    updated = backfill_industry_context(industry, analysis)
    return {"analysis": analysis, "report_path": report_path, "updated_companies": updated}
