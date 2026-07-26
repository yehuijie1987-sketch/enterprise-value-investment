# -*- coding: utf-8 -*-
"""自动化服务：财报发布提醒（不自动分析，CEO 拍板后手动触发）。

每日扫描到期未提醒的财报催化剂，发送 macOS 通知"财报已发布"，
CEO 看到通知后自行决定是否在指令中心触发分析。
"""
from database.db import get_conn
from services import notifier


def find_due_earnings():
    """找到期未提醒的财报催化剂（本地时区）。"""
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("""
        SELECT c.id, c.date, c.event, co.ticker, co.name FROM catalysts c
        JOIN companies co ON co.id=c.company_id
        WHERE c.date<=date('now','localtime') AND c.triggered_job IS NULL
          AND (c.event LIKE '%财报%' OR c.event LIKE '%业绩%' OR c.event LIKE '%季报%' OR c.event LIKE '%年报%')
        ORDER BY c.date""")]
    conn.close()
    return rows


def check_earnings_notify(dry_run=False):
    """扫描到期财报催化剂，发送"财报已发布"提醒（不自动触发分析）。

    dry_run=True 只返回将提醒的列表，不实际通知。
    返回 [{ticker, name, catalyst, date}]。
    """
    due = find_due_earnings()
    if dry_run:
        return [{"ticker": d["ticker"], "name": d["name"],
                 "catalyst": d["event"][:50], "date": d["date"], "would_notify": True} for d in due]
    # 按公司去重
    by_ticker = {}
    for d in due:
        by_ticker.setdefault(d["ticker"], []).append(d)
    conn = get_conn()
    results = []
    for ticker, cats in by_ticker.items():
        # 标记为已提醒（triggered_job='notified'），不再重复通知
        for c in cats:
            conn.execute("UPDATE catalysts SET triggered_job='notified' WHERE id=?", (c["id"],))
        conn.commit()
        results.append({"ticker": ticker, "name": cats[0]["name"], "catalysts": len(cats)})
        notifier.notify_earnings_released(ticker, cats[0]["name"])
    conn.close()
    return results


# 兼容旧接口名
def auto_trigger_earnings(dry_run=False):
    """兼容旧调用：现在只提醒不触发。"""
    return check_earnings_notify(dry_run=dry_run)
