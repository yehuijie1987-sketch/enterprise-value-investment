# -*- coding: utf-8 -*-
"""产业深度分析：产业研究员智能体遵循 industry-analyst skill 框架，
产出完整产业深度分析报告（DOCX）+ 结构化产业分析（回灌产业追踪新表）。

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
    "scope": "覆盖范围",
    "analyzed_at": "YYYY-MM-DD",
    "sentiment": "扩张/复苏/筑底/收缩",
    "cycle_position": "周期位置（一句话）",
    "thesis": "一句话核心论点",
    "falsifiable": ["可证伪条件1", "可证伪条件2"],
    "key_indicators": [{"name": "指标名", "type": "领先/同步/滞后", "current": "当前值"}],
    "chains": [
        {
            "chain_name": "子链名称（如AI算力链）",
            "description": "这条链的核心逻辑（一句话）",
            "is_primary": True,
            "nodes": [{"name": "节点名", "layer": "上游/中游/下游/终端", "order": 1}],
            "edges": [{"from": "节点A", "to": "节点B", "mechanism": "产能约束/价格传导/订单拉动/技术依赖/政策管制", "lag": "时滞", "strength": "强/中/弱", "note": "补充"}],
            "players": [{"node": "节点名", "name": "公司名", "ticker": "代码", "share": "市占率", "note": "角色说明"}]
        }
    ],
    "drivers": ["驱动因素"],
    "risks": ["风险"],
    "catalysts": [{"date": "日期", "event": "事件", "direction": "正面/负面"}],
    "report_markdown": "完整产业深度报告（markdown，按框架15章，3000-6000字）",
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
- chains：识别该产业的主要子链（如AI算力链、手机链等），每条链 5-8 个节点
- chains[].nodes：节点粒度以"能区分传导路径"为准，不要太细也不要太粗
- chains[].edges：节点间的传导关系，必须标注机制（产能约束/价格传导/订单拉动/技术依赖/政策管制）、时滞、强度
- chains[].players：每个节点上的关键公司（名称+代码+市占率），ticker 尽量准确
- falsifiable：2-4 个可证伪条件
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



def run_industry_analysis(industry):
    """完整产业深度分析流程：分析 → DOCX 报告 → 结构化入库（链条地图）。

    返回 {analysis, report_path, industry_id}。
    新版使用 industry_tracking.save_industry_profile 入库，通过产业追踪新表入库。
    """
    from services.industry_tracking import save_industry_profile

    analysis = industry_analyze(industry)
    analysis["industry"] = analysis.get("industry", industry)
    analysis["analyzed_at"] = analysis.get("analyzed_at", datetime.datetime.now().strftime("%Y-%m-%d"))
    report_path = generate_industry_docx(industry, analysis)
    # 新版入库：写入 industries + profiles + chains + nodes + edges + players
    industry_id = save_industry_profile(analysis, source_path=f"ai_analysis:{industry}")
    return {"analysis": analysis, "report_path": report_path, "industry_id": industry_id}
