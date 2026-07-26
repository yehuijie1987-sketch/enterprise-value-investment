# -*- coding: utf-8 -*-
"""企业价值投资分析台 · 后端 API。
- 托管原型页面（同源，无跨域）
- 暴露统一事实表 / 价格 / 季度财务 三类接口，供看板读取真实数据
"""
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from database.db import get_conn, init_db
import threading
import datetime
import json
from apscheduler.schedulers.background import BackgroundScheduler
from services.refresher import refresh_all
from services import orchestrator
from services import briefing
from services import automation
from services import meeting
from services import industry
from pydantic import BaseModel

app = FastAPI(title="企业价值投资分析台 API", version="0.1")

# ── 每日自动刷新（北京时间 06:00，美股收盘后拉最新数据供晨报）──
REFRESH_HOUR, REFRESH_MINUTE = 6, 0
_refresh_status = {"running": False, "last_run": None, "last_ok": None,
                   "last_fail": None, "log": []}

def _do_refresh(source="scheduled"):
    if _refresh_status["running"]:
        return
    _refresh_status["running"] = True
    _refresh_status["log"] = [f"[{source}] 开始刷新 {datetime.datetime.now():%H:%M:%S}"]
    def prog(tk, ok, msg):
        _refresh_status["log"].append(f"{'✓' if ok else '✗'} {tk} {msg}")
    try:
        ok, fail, _ = refresh_all(progress=prog)
        _refresh_status["last_ok"], _refresh_status["last_fail"] = ok, fail
        _refresh_status["log"].append(f"完成：{ok} 成功 / {fail} 失败")
    except Exception as e:
        _refresh_status["log"].append(f"刷新异常：{e}")
    finally:
        _refresh_status["last_run"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _refresh_status["running"] = False

scheduler = BackgroundScheduler()
scheduler.add_job(_do_refresh, "cron", hour=REFRESH_HOUR, minute=REFRESH_MINUTE, id="daily_refresh")

# 每日 06:30 财报发布提醒（不自动分析，CEO 拍板后手动触发）
AUTO_TRIGGER_HOUR, AUTO_TRIGGER_MINUTE = 6, 30
def _auto_trigger_scheduled():
    try:
        res = automation.check_earnings_notify()
        if res:
            print(f"[财报提醒] {len(res)} 家公司财报已发布，已通知CEO: {[r.get('ticker') for r in res]}")
    except Exception as e:
        print(f"[财报提醒] 失败: {e}")
scheduler.add_job(_auto_trigger_scheduled, "cron", hour=AUTO_TRIGGER_HOUR, minute=AUTO_TRIGGER_MINUTE, id="earnings_notify")

@app.on_event("startup")
def _startup():
    init_db()  # 幂等：建表 + 轻量迁移（补齐 reports 新列）
    scheduler.start()

@app.on_event("shutdown")
def _shutdown():
    scheduler.shutdown()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# ── PWA 静态资源 ──
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/manifest.json")
def manifest():
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")

@app.get("/sw.js")
def service_worker():
    # service worker 必须在根路径返回，scope 才覆盖全站
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")

PROTO = Path(__file__).resolve().parent.parent / "prototypes" / "分析台-晨报指挥中心-v1.html"


def q(sql, args=()):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


@app.get("/")
def index():
    """托管原型看板页面，并注入看板所需全部数据（公司/事实/季度财务），
    让前端无需 fetch 即可渲染，兼容内置浏览器等 fetch 受限环境。"""
    import json as _json
    html = PROTO.read_text(encoding="utf-8")
    companies = q("SELECT ticker, name FROM companies ORDER BY id")
    facts = _facts_with_chg()
    fins = {}
    for r in q("""SELECT c.ticker, fh.period, fh.revenue, fh.gross_margin, fh.operating_margin,
                         fh.net_margin, fh.roe FROM financial_history fh
                  JOIN companies c ON c.id=fh.company_id ORDER BY fh.period"""):
        fins.setdefault(r["ticker"], []).append({k: r[k] for k in
            ("period", "revenue", "gross_margin", "operating_margin", "net_margin", "roe")})
    # 最新晨报
    brief_row = q("SELECT content FROM briefings WHERE briefing_type='morning' ORDER BY created_at DESC LIMIT 1")
    briefing_content = None
    if brief_row:
        try:
            briefing_content = _json.loads(brief_row[0]["content"])
        except Exception:
            briefing_content = None
    inject = ("<script>"
              "window.__INJECTED_COMPANIES__=" + _json.dumps(companies, ensure_ascii=False) + ";"
              "window.__INJECTED_FACTS__=" + _json.dumps(facts, ensure_ascii=False, default=str) + ";"
              "window.__INJECTED_FINANCIALS__=" + _json.dumps(fins, ensure_ascii=False, default=str) + ";"
              "window.__INJECTED_BRIEFING__=" + _json.dumps(briefing_content, ensure_ascii=False, default=str) + ";"
              "</script>")
    # PWA 标签
    pwa_tags = ('<link rel="manifest" href="/manifest.json">'
                '<meta name="theme-color" content="#0a0d12">'
                '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">'
                '<link rel="icon" type="image/png" href="/static/favicon.png">'
                '<meta name="apple-mobile-web-app-capable" content="yes">'
                '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">'
                '<meta name="apple-mobile-web-app-title" content="投资分析台">')
    html = html.replace("</head>", pwa_tags + inject + "\n</head>", 1)
    # service worker 注册
    sw_reg = ('<script>if("serviceWorker" in navigator){'
              'window.addEventListener("load",()=>{navigator.serviceWorker.register("/sw.js").catch(()=>{});});'
              '}</script>')
    html = html.replace("</body>", sw_reg + "\n</body>", 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})


@app.get("/api/companies")
def companies():
    return q("""SELECT id,ticker,name,name_en,market,sector,group_name,
                tracking_level,report_currency FROM companies ORDER BY id""")


# ── 添加 / 移除跟踪公司 ──
class CompanyAddReq(BaseModel):
    ticker: str
    name: str = ""
    group_name: str = "自选"
    tracking_level: str = "watch"
    is_holding: bool = False
    thesis_summary: str = ""


@app.post("/api/companies")
def add_company(req: CompanyAddReq):
    """添加一家公司到跟踪列表，自动从 yfinance 拉取基本信息和最新数据。"""
    ticker = req.ticker.strip().upper()
    if not ticker:
        raise HTTPException(400, "ticker 不能为空")
    conn = get_conn()
    try:
        if conn.execute("SELECT id FROM companies WHERE ticker=?", (ticker,)).fetchone():
            raise HTTPException(409, f"{ticker} 已在跟踪列表中")
        # 自动拉取公司信息
        info = {"name_en": ticker, "market": "", "currency": "USD", "sector": ""}
        try:
            import yfinance as yf
            t = yf.Ticker(ticker)
            ti = t.info or {}
            info = {
                "name_en": ti.get("shortName") or ti.get("longName") or ticker,
                "market": ti.get("exchange", ""),
                "currency": ti.get("currency", "USD"),
                "sector": ti.get("sector", ""),
            }
        except Exception:
            pass
        name = req.name.strip() or info["name_en"]
        conn.execute("""INSERT INTO companies
            (ticker,name,name_en,market,currency,report_currency,sector,group_name,tracking_level,is_holding,thesis_summary)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (ticker, name, info["name_en"], info["market"], info["currency"], info["currency"],
             info["sector"], req.group_name, req.tracking_level, int(req.is_holding), req.thesis_summary))
        conn.commit()
        cid = conn.execute("SELECT id FROM companies WHERE ticker=?", (ticker,)).fetchone()["id"]
        # 拉取最新数据快照（失败不阻塞）
        facts_ok = False
        try:
            from services.data_fetcher import build_current_facts, store_facts
            facts = build_current_facts(ticker, info["currency"])
            store_facts(conn, cid, facts)
            facts_ok = True
        except Exception as e:
            print(f"[add_company] {ticker} 数据拉取失败: {e}")
        return {"status": "ok", "id": cid, "ticker": ticker, "name": name,
                "name_en": info["name_en"], "facts_fetched": facts_ok}
    finally:
        conn.close()


@app.delete("/api/companies/{ticker}")
def remove_company(ticker: str):
    """移除一家公司及其全部关联数据。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT id,name FROM companies WHERE ticker=?", (ticker,)).fetchone()
        if not row:
            raise HTTPException(404, f"{ticker} 不在跟踪列表中")
        cid = row["id"]
        conn.execute("PRAGMA foreign_keys=ON")
        for t in ["industry_context","catalysts","theses","valuations","reports",
                  "fetch_log","financial_history","price_history","current_facts"]:
            conn.execute(f"DELETE FROM {t} WHERE company_id=?", (cid,))
        conn.execute("DELETE FROM analysis_jobs WHERE ticker=?", (ticker,))
        conn.execute("DELETE FROM companies WHERE id=?", (cid,))
        conn.commit()
        return {"status": "ok", "removed": ticker, "name": row["name"]}
    finally:
        conn.close()


def _facts_with_chg():
    """全部公司统一事实 + 日涨跌幅（看板主数据源，index 注入与 /api/facts 共用）。"""
    rows = q("""SELECT c.ticker,c.name,c.group_name,c.market,c.report_currency,c.id AS cid,f.*
                FROM current_facts f JOIN companies c ON c.id=f.company_id ORDER BY c.id""")
    for r in rows:
        pc = q("""SELECT close FROM price_history WHERE company_id=?
                  ORDER BY date DESC LIMIT 2""", (r["cid"],))
        r.pop("cid", None)
        if len(pc) >= 2 and pc[1]["close"]:
            r["chg_pct"] = round((pc[0]["close"] - pc[1]["close"]) / pc[1]["close"] * 100, 2)
        else:
            r["chg_pct"] = None
    return rows


@app.get("/api/facts")
def facts():
    """全部公司的统一事实（看板主数据源），含日涨跌幅。"""
    return _facts_with_chg()


@app.get("/api/facts/{ticker}")
def fact(ticker: str):
    rows = q("""SELECT c.ticker,c.name,c.group_name,c.market,c.report_currency,f.*
                FROM current_facts f JOIN companies c ON c.id=f.company_id
                WHERE c.ticker=?""", (ticker,))
    if not rows:
        raise HTTPException(404, f"company {ticker} not found")
    return rows[0]


@app.get("/api/catalysts/upcoming")
def upcoming_catalysts():
    """未来 30 天的催化剂事件（晨报/看板用）。"""
    return q("""SELECT c.date, c.event, c.direction, c.source_job, co.ticker, co.name as company_name
                 FROM catalysts c LEFT JOIN companies co ON co.id=c.company_id
                 WHERE c.date >= date('now') AND c.date <= date('now','+30 days')
                 ORDER BY c.date LIMIT 20""")


@app.get("/api/catalysts/{ticker}")
def company_catalysts(ticker: str):
    """按公司取一年内全部催化剂（过去14天已验证 + 未来365天即将发生），看板用。"""
    rows = q("""SELECT c.date, c.event, c.direction, c.triggered_job FROM catalysts c
                JOIN companies co ON co.id=c.company_id
                WHERE co.ticker=? AND c.date>=date('now','-14 days') AND c.date<=date('now','+365 days')
                ORDER BY c.date""", (ticker,))
    return rows


@app.get("/api/prices/{ticker}")
def prices(ticker: str, days: int = 260):
    """价格历史（升序），供画股价曲线。"""
    cid = q("SELECT id FROM companies WHERE ticker=?", (ticker,))
    if not cid:
        raise HTTPException(404, f"company {ticker} not found")
    rows = q("""SELECT date,close FROM price_history WHERE company_id=?
                ORDER BY date DESC LIMIT ?""", (cid[0]["id"], days))
    return rows[::-1]   # 反转为升序


@app.get("/api/financials/{ticker}")
def financials(ticker: str):
    """季度财务历史（升序），供画八季趋势图。"""
    cid = q("SELECT id FROM companies WHERE ticker=?", (ticker,))
    if not cid:
        raise HTTPException(404, f"company {ticker} not found")
    return q("""SELECT period,revenue,gross_margin,operating_margin,net_margin,roe,fcf
                FROM financial_history WHERE company_id=? ORDER BY period""", (cid[0]["id"],))


@app.get("/api/health")
def health():
    n = q("SELECT COUNT(*) c FROM companies")[0]["c"]
    f = q("SELECT COUNT(*) c FROM current_facts")[0]["c"]
    return {"status": "ok", "companies": n, "facts": f}


@app.post("/api/refresh")
def trigger_refresh():
    """手动触发全量刷新（后台线程执行）。"""
    if _refresh_status["running"]:
        return {"status": "already_running", "last_run": _refresh_status["last_run"]}
    threading.Thread(target=_do_refresh, args=("manual",), daemon=True).start()
    return {"status": "started"}


@app.get("/api/refresh/status")
def refresh_status():
    """刷新状态（是否在跑、上次结果、日志）。"""
    return _refresh_status


# ══════════ 编排管道：分析任务 ══════════
class AnalyzeReq(BaseModel):
    ticker: str
    task_type: str = "value_investment"   # value_investment/financial_trend/risk


@app.post("/api/analyze")
def analyze(req: AnalyzeReq):
    """触发一次智能体分析（后台执行），返回 job_id。"""
    try:
        job_id = orchestrator.start_analysis(req.ticker, req.task_type)
        return {"status": "started", "job_id": job_id, "ticker": req.ticker, "task_type": req.task_type}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/analyze/jobs")
def analyze_jobs():
    """最近的分析任务列表。"""
    return orchestrator.list_jobs()


@app.get("/api/analyze/jobs/{job_id}")
def analyze_job(job_id: str):
    """单个任务状态。"""
    j = orchestrator.get_job(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    return j


@app.get("/api/valuations")
def valuations():
    """各公司的估值叠加（V3.0 分析产出，供看板替代写死的 V30_OVERLAY）。"""
    return q("""SELECT c.ticker, v.rating, v.rating_confidence, v.intrinsic_value,
                       v.value_low, v.value_high, v.prob_weighted_value, v.safety_margin,
                       v.wacc, v.currency, v.key_conclusion, v.analyzed_at
                FROM valuations v JOIN companies c ON c.id=v.company_id""")


@app.get("/api/theses-companies")
def theses_companies():
    """有退出纪律（可证伪条件）的公司列表 + 各自条数与预警数。"""
    return q("""SELECT c.ticker, c.name, c.tracking_level,
                    COUNT(*) as total,
                    SUM(CASE WHEN t.status IN ('near','triggered') THEN 1 ELSE 0 END) as alerts
                 FROM theses t JOIN companies c ON c.id=t.company_id
                 GROUP BY c.id ORDER BY alerts DESC, total DESC""")


@app.get("/api/theses/{ticker}")
def theses(ticker: str):
    """某公司的可证伪条件 / 投资论点（结构化，风控直接读取）。"""
    cid = q("SELECT id FROM companies WHERE ticker=?", (ticker,))
    if not cid:
        raise HTTPException(404, "company not found")
    return q("""SELECT thesis_type, condition, indicator, threshold, check_frequency, status
                FROM theses WHERE company_id=? ORDER BY id""", (cid[0]["id"],))


# ══════════ 晨报 ══════════
_briefing_status = {"running": False, "last": None}

@app.post("/api/briefing/generate")
def generate_briefing(use_agent: bool = True):
    """异步生成晨报（后台线程，立即返回）。use_agent=false 只用模板（快）。"""
    if _briefing_status["running"]:
        return {"status": "already_running"}
    def _run():
        _briefing_status["running"] = True
        try:
            b = briefing.generate(use_agent=use_agent)
            _briefing_status["last"] = b["generated_at"]
        except Exception as e:
            _briefing_status["last"] = f"error: {str(e)[:80]}"
        finally:
            _briefing_status["running"] = False
    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started", "use_agent": use_agent}


@app.get("/api/briefing/status")
def briefing_status():
    return _briefing_status


@app.get("/api/briefing/latest")
def latest_briefing():
    """最新晨报。"""
    b = briefing.latest()
    if not b:
        raise HTTPException(404, "尚无晨报，请先点「更新晨报」生成")
    return b


@app.get("/api/briefing/history")
def briefing_history(limit: int = 30):
    """历史晨报列表（最新在前）。反馈 6.4：历史晨报可查。"""
    return briefing.list_briefings(limit=limit)


@app.get("/api/briefing/{briefing_id}")
def briefing_detail(briefing_id: int):
    """按 id 取一份历史晨报（含完整内容）。"""
    b = briefing.get_briefing(briefing_id)
    if not b:
        raise HTTPException(404, "晨报不存在")
    return b


# ══════════ 报告中心（审阅后回灌）══════════
PROJECT_ROOT = Path(__file__).resolve().parent.parent

@app.get("/api/reports")
def list_reports():
    """报告中心：全部报告（含审阅状态），按时间倒序。"""
    return q("""SELECT r.*, c.name AS company_name, c.ticker
                FROM reports r JOIN companies c ON c.id=r.company_id
                ORDER BY r.created_at DESC, r.id DESC""")

@app.get("/api/reports/{report_id}")
def report_detail(report_id: int):
    """报告详情：元数据 + 结构化分析内容（供界面查看）。"""
    rows = q("""SELECT r.*, c.name AS company_name, c.ticker
                FROM reports r JOIN companies c ON c.id=r.company_id WHERE r.id=?""", (report_id,))
    if not rows:
        raise HTTPException(404, f"报告 {report_id} 不存在")
    rep = rows[0]
    content = None
    rp = rep.get("result_path")
    if rp:
        p = PROJECT_ROOT / rp if not Path(rp).is_absolute() else Path(rp)
        if p.exists():
            try:
                content = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                content = None
    rep["content"] = content
    return rep

@app.get("/api/reports/{report_id}/download")
def report_download(report_id: int):
    """下载 DOCX 报告文件。"""
    rows = q("SELECT file_path FROM reports WHERE id=?", (report_id,))
    if not rows or not rows[0]["file_path"]:
        raise HTTPException(404, "该报告没有可下载的 DOCX 文件")
    fp = rows[0]["file_path"]
    p = PROJECT_ROOT / fp if not Path(fp).is_absolute() else Path(fp)
    if not p.exists():
        raise HTTPException(404, f"报告文件不存在：{fp}")
    return FileResponse(p, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        filename=p.name)

@app.post("/api/reports/{report_id}/approve")
def report_approve(report_id: int):
    """审阅通过 → 回灌数据库（valuations/theses/industry_context/catalysts）。"""
    try:
        return orchestrator.approve_report(report_id)
    except Exception as e:
        raise HTTPException(400, str(e))

# ── 报告导入 ──
@app.post("/api/reports/import")
async def import_report(
    file: "UploadFile",
    ticker: str = "",
    report_type: str = "value_investment",
    title: str = "",
):
    """导入外部报告文件（DOCX/PDF/MD）到报告中心，状态为待审阅。"""
    import shutil as _sh
    if not ticker:
        raise HTTPException(400, "请指定公司代码 ticker")
    conn = get_conn()
    try:
        co = conn.execute("SELECT id, name FROM companies WHERE ticker=?", (ticker,)).fetchone()
        if not co:
            raise HTTPException(404, f"{ticker} 不在跟踪列表中，请先添加")
        cid = co["id"]
        # 保存文件
        ext = Path(file.filename).suffix or ".docx"
        safe_name = f"{ticker}_{report_type}_{__import__('datetime').date.today()}{ext}"
        dest = PROJECT_ROOT / "reports" / safe_name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            content = await file.read()
            f.write(content)
        rel_path = f"reports/{safe_name}"
        # 写入 reports 表
        report_title = title or f"{co['name']}_{report_type}_{__import__('datetime').date.today()}"
        conn.execute("""INSERT INTO reports
            (company_id, report_type, title, file_path, review_status, created_at)
            VALUES (?,?,?,?,?,datetime('now','localtime'))""",
            (cid, report_type, report_title, rel_path, "pending"))
        conn.commit()
        rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        return {"status": "ok", "id": rid, "title": report_title, "file_path": rel_path}
    finally:
        conn.close()


@app.post("/api/reports/{report_id}/discard")
def report_discard(report_id: int):
    """丢弃报告（不回灌）。"""
    return orchestrator.discard_report(report_id)


# ══════════ 产业追踪与传导 ══════════
@app.get("/api/industry-context/{ticker}")
def industry_context(ticker: str):
    """某公司的产业链位置与传导信号（新版：读链条地图）。"""
    from services.industry_tracking import get_company_industry_context, get_company_transmissions
    conn = get_conn()
    co = conn.execute("SELECT id, name FROM companies WHERE ticker=?", (ticker,)).fetchone()
    conn.close()
    if not co:
        raise HTTPException(404, f"{ticker} 不在追踪列表")
    positions = get_company_industry_context(co["id"])
    signals = get_company_transmissions(co["id"], active_only=True)
    if not positions:
        raise HTTPException(404, f"{ticker} 尚无产业链位置数据，请先导入产业报告")
    return {"ticker": ticker, "name": co["name"], "chain_positions": positions, "transmission_signals": signals}


@app.get("/api/industry-context")
def industry_contexts():
    """全部有产业链位置的公司。"""
    from services.industry_tracking import get_company_industry_context
    conn = get_conn()
    companies = conn.execute("SELECT id, ticker, name FROM companies ORDER BY id").fetchall()
    conn.close()
    result = []
    for co in companies:
        positions = get_company_industry_context(co["id"])
        if positions:
            result.append({"ticker": co["ticker"], "name": co["name"], "chain_positions": positions})
    return result


@app.get("/api/industries")
def industries_list():
    """产业列表。"""
    from services.industry_tracking import list_industries
    return list_industries()


@app.get("/api/industries/{industry_id}/map")
def industry_map(industry_id: int):
    """产业链条地图。"""
    from services.industry_tracking import get_industry_map
    try:
        return get_industry_map(industry_id)
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/api/transmission-events")
def transmission_events(status: str = None):
    """扰动事件列表。"""
    from services.industry_tracking import list_events
    return list_events(status=status)


@app.get("/api/transmission-records")
def transmission_records(status: str = None):
    """传导记录列表。"""
    from services.industry_tracking import list_transmissions
    return list_transmissions(status=status)


# ══════════ 财报发布提醒 ══════════
@app.get("/api/auto-trigger/preview")
def auto_trigger_preview():
    """预览：当前到期未提醒的财报催化剂。"""
    return automation.check_earnings_notify(dry_run=True)


@app.post("/api/auto-trigger")
def auto_trigger():
    """手动检查：扫描到期财报催化剂并发送"财报已发布"提醒（不自动分析）。"""
    res = automation.check_earnings_notify()
    return {"status": "ok", "notified": len(res), "results": res}


# ══════════ 周报 ══════════



# ══════════ 群聊模式（新）══════════════════════════
class ChatSendReq(BaseModel):
    message: str
    meeting_id: str = ""
    ticker: str = ""


@app.post("/api/chat/send")
def chat_send(req: ChatSendReq):
    """群聊：用户发一条消息，四个智能体自动从各自专业视角回复。
    首次发送时自动创建会话（可传 ticker 指定讨论的公司）。"""
    if not req.message.strip():
        raise HTTPException(400, "消息不能为空")
    mid = req.meeting_id.strip()
    if not mid:
        mid = meeting.start_chat(ticker=req.ticker.strip(), topic=req.message[:40])
    try:
        new_msgs = meeting.group_respond(mid, req.message.strip())
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"meeting_id": mid, "new_messages": new_msgs}


@app.post("/api/chat/{meeting_id}/close")
def chat_close(meeting_id: str):
    """生成会议决议（待确认状态，不回灌；可多次生成）。反馈 5.7 + 5.8。"""
    meta = meeting.get_meeting_meta(meeting_id)
    if not meta:
        raise HTTPException(404, "meeting not found")
    result = meeting.generate_decision(meeting_id)
    updated = meeting.get_meeting_meta(meeting_id)
    decision = None
    if updated and updated.get("decision"):
        import json as _j
        try:
            decision = _j.loads(updated["decision"])
        except Exception:
            pass
    return {"status": "ok", "meeting_id": meeting_id,
            "summary": result.get("content", ""),
            "decision": decision,
            "decision_status": (updated or {}).get("decision_status")}


@app.post("/api/meeting/{meeting_id}/approve-decision")
def approve_meeting_decision(meeting_id: str):
    """确认回灌会议决议到数据库（反馈 5.8：先看决议再回灌）。"""
    try:
        msg = meeting.approve_decision(meeting_id)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"status": "approved", "meeting_id": meeting_id, "message": msg.get("content", "")}


@app.post("/api/meeting/{meeting_id}/discard-decision")
def discard_meeting_decision(meeting_id: str):
    """丢弃会议决议，不回灌（反馈 5.8）。"""
    try:
        msg = meeting.discard_decision(meeting_id)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"status": "discarded", "meeting_id": meeting_id, "message": msg.get("content", "")}


# ══════════ 智能体群聊会议 ══════════
class MeetingStartReq(BaseModel):
    topic: str
    ticker: str

class MeetingSpeakReq(BaseModel):
    content: str

_meeting_busy = set()   # 正在发言/推进的会议 id


@app.post("/api/meeting/start")
def meeting_start(req: MeetingStartReq):
    mid = meeting.start_meeting(req.topic, req.ticker)
    return {"meeting_id": mid}


@app.get("/api/meetings")
def meetings_list():
    """历史会议列表（最新在前，含决议）。"""
    return meeting.list_meetings()


@app.get("/api/meeting/{mid}")
def meeting_get(mid: str):
    meta = meeting.get_meeting_meta(mid)
    if not meta:
        raise HTTPException(404, "meeting not found")
    msgs = meeting.get_messages(mid)
    next_sp = meeting.get_next_speaker(mid)
    return {**meta, "messages": msgs, "busy": mid in _meeting_busy,
            "next_speaker": next_sp[0] if next_sp else None}


def _run_meeting_op(mid, fn, *args):
    if mid in _meeting_busy:
        return {"status": "busy"}
    def _run():
        _meeting_busy.add(mid)
        try:
            fn(mid, *args)
        except Exception as e:
            print(f"[会议] {mid} 操作失败: {e}")
        finally:
            _meeting_busy.discard(mid)
    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started"}


@app.post("/api/meeting/{mid}/advance")
def meeting_advance(mid: str):
    """推进到下一位发言者（后台）。"""
    return _run_meeting_op(mid, meeting.advance)


@app.post("/api/meeting/{mid}/ceo-speak")
def meeting_ceo_speak(mid: str, req: MeetingSpeakReq):
    """CEO 插话（后台，触发相关智能体回应）。"""
    return _run_meeting_op(mid, meeting.ceo_speak, req.content)


@app.post("/api/meeting/{mid}/close")
def meeting_close(mid: str):
    """结束会议并生成决议（后台）。"""
    return _run_meeting_op(mid, meeting.close_meeting)


# ══════════ 产业深度分析 ══════════
class IndustryReq(BaseModel):
    industry: str   # 产业名，如"半导体"、"AI算力"、"新能源车"


@app.post("/api/industry/import")
async def industry_import_report(file: "UploadFile"):
    """导入产业研究报告（DOCX/PDF/MD）→ LLM 结构化提取 → 入库链条地图。"""
    import tempfile, shutil as _sh
    from services.industry_tracking import import_industry_report as _import

    # 保存上传文件到临时目录
    suffix = Path(file.filename).suffix or ".docx"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    try:
        content = await file.read()
        tmp.write(content)
        tmp.flush()
        tmp.close()

        # 执行导入（LLM 提取 + 入库）
        result = _import(tmp.name, auto_confirm=True)
        if result.get("saved"):
            ext = result.get("extracted", {})
            return {
                "status": "ok",
                "industry_id": result["industry_id"],
                "industry": ext.get("industry", ""),
                "sentiment": ext.get("sentiment", ""),
                "chains": len(ext.get("chains", [])),
                "message": f"已导入「{ext.get('industry','')}」，{len(ext.get('chains',[]))} 条链",
            }
        else:
            return {"status": "extracted", "extracted": result.get("extracted", {}),
                    "message": "提取完成，待确认"}
    except Exception as e:
        raise HTTPException(500, f"导入失败：{str(e)[:200]}")
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@app.post("/api/industry/analyze")
def industry_analyze(req: IndustryReq):
    """触发产业深度分析（后台）。产业研究员遵循 industry-analyst 框架，产出 DOCX 报告 + 回灌。"""
    import uuid as _uuid
    job_id = "ind_" + _uuid.uuid4().hex[:10]
    conn = None
    from database.db import get_conn as _gc
    conn = _gc()
    conn.execute("INSERT INTO analysis_jobs (id,ticker,task_type,status) VALUES (?,?,?,?)",
                 (job_id, req.industry, "industry_analysis", "running"))
    conn.commit()
    conn.close()

    def _run():
        from database.db import get_conn as _gc2
        c = _gc2()
        try:
            res = industry.run_industry_analysis(req.industry)
            c.execute("UPDATE analysis_jobs SET status='done', report_path=?, finished_at=? WHERE id=?",
                      (res["report_path"], __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S"), job_id))
            c.commit()
            print(f"[产业分析] {req.industry} 完成，回灌 {len(res['updated_companies'])} 家公司：{res['updated_companies']}")
        except Exception as e:
            c.execute("UPDATE analysis_jobs SET status='error', error=?, finished_at=? WHERE id=?",
                      (str(e)[:500], __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S"), job_id))
            c.commit()
            print(f"[产业分析] {req.industry} 失败：{e}")
        finally:
            c.close()
    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started", "job_id": job_id, "industry": req.industry}
