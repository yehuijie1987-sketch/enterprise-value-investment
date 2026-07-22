# -*- coding: utf-8 -*-
"""自动化服务：财报季自动触发分析。

每日扫描到期未触发的财报催化剂，自动触发财务趋势分析（V3.1），
闭合"催化剂 → 自动分析 → 报告回灌"的环。
"""
from database.db import get_conn
from services.orchestrator import start_analysis
from services import notifier


def find_due_earnings():
    """找到期未触发的财报催化剂（本地时区）。"""
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("""
        SELECT c.id, c.date, c.event, co.ticker, co.name FROM catalysts c
        JOIN companies co ON co.id=c.company_id
        WHERE c.date<=date('now','localtime') AND c.triggered_job IS NULL
          AND (c.event LIKE '%财报%' OR c.event LIKE '%业绩%' OR c.event LIKE '%季报%' OR c.event LIKE '%年报%')
        ORDER BY c.date""")]
    conn.close()
    return rows


def auto_trigger_earnings(dry_run=False):
    """扫描到期财报催化剂并自动触发财务趋势分析。

    dry_run=True 只返回将触发的列表，不实际触发。
    返回 [{ticker, name, catalyst, job_id}]。
    """
    due = find_due_earnings()
    results = []
    if dry_run:
        return [{"ticker": d["ticker"], "name": d["name"],
                 "catalyst": d["event"][:50], "date": d["date"], "would_trigger": True} for d in due]
    # 按公司去重：一家公司只触发一次分析，标记其所有到期催化剂
    by_ticker = {}
    for d in due:
        by_ticker.setdefault(d["ticker"], []).append(d)
    conn = get_conn()
    for ticker, cats in by_ticker.items():
        try:
            job_id = start_analysis(ticker, "financial_trend")
            for c in cats:  # 标记该公司所有到期催化剂
                conn.execute("UPDATE catalysts SET triggered_job=? WHERE id=?", (job_id, c["id"]))
            conn.commit()
            results.append({"ticker": ticker, "name": cats[0]["name"],
                            "catalysts": len(cats), "job_id": job_id})
            notifier.notify_earnings_triggered(ticker, cats[0]["name"])
        except Exception as e:
            results.append({"ticker": ticker, "name": cats[0]["name"], "error": str(e)[:80]})
    conn.close()
    return results
