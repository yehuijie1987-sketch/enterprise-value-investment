# -*- coding: utf-8 -*-
"""刷新服务：刷新全部（或指定）公司的统一事实 + 季度历史。
供定时任务（每日自动）和手动触发（API/CLI）复用。"""
import time
from database.db import get_conn
from services import data_fetcher as df


def refresh_company(conn, company_id, ticker, report_ccy):
    """刷新单家公司：统一事实 + 季度历史。返回 (ok, msg)。"""
    facts = df.build_current_facts(ticker, report_ccy or "USD")
    df.store_facts(conn, company_id, facts)
    records = df.fetch_quarterly_history(ticker)
    for r in records:
        conn.execute("""INSERT OR REPLACE INTO financial_history
            (company_id,period,revenue,gross_profit,operating_income,net_income,fcf,
             total_assets,total_debt,cash,gross_margin,operating_margin,net_margin,roe,roic,report_date)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (company_id, r["period"], r["revenue"], r["gross_profit"], r["operating_income"],
             r["net_income"], r["fcf"], r["total_assets"], r["total_debt"], r["cash"],
             r["gross_margin"], r["operating_margin"], r["net_margin"], r["roe"], r["roic"],
             r["report_date"]))
    conn.commit()
    return True, f"price={facts.get('price')} {facts.get('currency')} 季度{len(records)}"


def refresh_all(delay=0.3, progress=None):
    """刷新全部公司。返回 (成功数, 失败数, 结果列表)。"""
    conn = get_conn()
    companies = conn.execute(
        "SELECT id,ticker,name,report_currency FROM companies ORDER BY id").fetchall()
    ok = fail = 0
    results = []
    for c in companies:
        try:
            _, msg = refresh_company(conn, c["id"], c["ticker"], c["report_currency"])
            ok += 1
            results.append({"ticker": c["ticker"], "name": c["name"], "status": "ok", "msg": msg})
            if progress:
                progress(c["ticker"], True, msg)
        except Exception as e:
            fail += 1
            results.append({"ticker": c["ticker"], "name": c["name"], "status": "error", "msg": str(e)[:120]})
            if progress:
                progress(c["ticker"], False, str(e)[:120])
        time.sleep(delay)
    conn.close()
    return ok, fail, results
