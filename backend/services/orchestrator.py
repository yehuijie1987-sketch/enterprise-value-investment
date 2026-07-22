# -*- coding: utf-8 -*-
"""编排器：把指令中心的分析请求，变成 codex exec 调用智能体 skill，
跑完后解析结构化 JSON 边车文件，回灌数据库（valuations/theses/reports）。

这是 Phase 2 的核心——让"确认发起"真正调度智能体跑分析。
"""
import json
import shutil
import subprocess
import threading
import datetime
import uuid
from pathlib import Path

from database.db import get_conn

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
}


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def build_prompt(ticker, name, market, report_ccy, currency, task_type, job_id):
    """构造给智能体的分析提示词。"""
    cfg = TASK_CONFIG[task_type]
    schema_json = json.dumps(RESULT_SCHEMA, ensure_ascii=False, indent=2)
    result_file = f"data/results/{job_id}.json"
    report_file = f"reports/{ticker}_{cfg['report_type']}_{_today()}.docx"
    return f"""你是「企业价值投资分析台」的分析智能体，正在执行一项自动化分析任务。

【任务类型】{cfg['desc']}
【使用 skill】{cfg['skill']}（请遵循该 skill 的完整框架与方法论）
【目标公司】{name}（代码 {ticker}，市场 {market}，报告币种 {report_ccy}，交易币种 {currency}）
【当前日期】{_today()}

【数据基础】
- 公司最新统一事实数据：本地 SQLite 数据库 data/analysis.db 的 current_facts 表
- 多季度财务历史：financial_history 表
- 可用 sqlite3 命令查询（如 sqlite3 data/analysis.db "SELECT * FROM current_facts WHERE company_id=(SELECT id FROM companies WHERE ticker='{ticker}')"）
- 也可联网获取最新财报/股价/新闻

【执行步骤】
1. 按 {cfg['skill']} skill 的框架完成完整、严谨的分析
2. 生成中文 DOCX 报告，保存到 {report_file}
3. 【关键·必须完成】分析结束后，用文件写入工具把结构化结论写成**合法 JSON** 到：
   {result_file}
   JSON 的字段结构严格如下（尽量填全；确实无法确定的数值填 null；数组字段无内容则填 []）：
{schema_json}

【纪律】
- {result_file} 必须是可被 json.loads 解析的合法 JSON，这是系统自动回灌数据库的唯一依据，务必保证格式正确
- ticker 字段填 "{ticker}"，task_type 填 "{task_type}"，analyzed_at 填 "{_today()}"
- falsifiable_conditions 必须是结构化数组，每项含 condition/indicator/threshold/check_frequency 四个键
- 严格区分【报告事实】【管理层口径】【分析推断】【模型假设】，不得虚构数据
- 完成后简短确认即可，无需在对话中复述全部内容"""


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


def _run_job(ctx):
    """后台执行：codex exec 跑 skill → 解析结果 → 回灌。"""
    job_id = ctx["job_id"]
    conn = get_conn()
    conn.execute("UPDATE analysis_jobs SET status='running' WHERE id=?", (job_id,))
    conn.commit()
    prompt = build_prompt(ctx["ticker"], ctx["name"], ctx["market"],
                          ctx["report_ccy"], ctx["currency"], ctx["task_type"], job_id)
    result_path = RESULTS_DIR / f"{job_id}.json"
    try:
        cmd = [CODEX_BIN, "exec", "--ephemeral", "--skip-git-repo-check",
               "--sandbox", "workspace-write", "-C", str(PROJECT_ROOT), prompt]
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=2400, cwd=str(PROJECT_ROOT))  # 40 分钟超时
        if not result_path.exists():
            raise RuntimeError(f"智能体未产出结果文件。codex 退出码 {proc.returncode}。"
                               f"stderr 尾部: {proc.stderr[-500:]}")
        result = json.loads(result_path.read_text(encoding="utf-8"))
        _ingest(conn, ctx, result, str(result_path))
        conn.execute("UPDATE analysis_jobs SET status='done', result_path=?, report_path=?, finished_at=? WHERE id=?",
                     (str(result_path), result.get("report_path"), _now(), job_id))
        conn.commit()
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

    # 3. 报告索引
    conn.execute("""INSERT INTO reports
        (company_id,report_type,title,file_path,period,rating,intrinsic_value,safety_margin,key_conclusion)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (cid, cfg["report_type"], f"{ctx['name']}_{cfg['report_type']}_{result.get('analyzed_at','')}",
         result.get("report_path"), None, result.get("rating"),
         result.get("intrinsic_value"), result.get("safety_margin"), result.get("key_conclusion")))
    conn.commit()

    # 4. 催化剂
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
