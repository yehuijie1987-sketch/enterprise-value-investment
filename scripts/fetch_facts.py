# -*- coding: utf-8 -*-
"""为所有公司拉取最新数据，写入统一事实表 current_facts。"""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn, init_db
from services.data_fetcher import build_current_facts, store_facts

def main():
    init_db()
    conn = get_conn()
    companies = conn.execute("SELECT id,ticker,name,report_currency FROM companies ORDER BY id").fetchall()
    print(f"开始拉取 {len(companies)} 家公司的数据...\n")
    ok, fail = 0, 0
    for c in companies:
        try:
            facts = build_current_facts(c["ticker"], c["report_currency"] or "USD")
            store_facts(conn, c["id"], facts)
            p = facts.get("price"); cur = facts.get("currency") or ""
            pe = facts.get("pe_ttm"); gm = facts.get("gross_margin")
            q = facts.get("latest_quarter")
            print(f"  ✓ {c['ticker']:<7}{c['name']:<8}"
                  f"价格 {p} {cur}  PE {pe}  毛利率 {gm}%  季度 {q}  @ {facts.get('price_date')}")
            ok += 1
            time.sleep(0.3)   # 防限流
        except Exception as e:
            print(f"  ✗ {c['ticker']:<7}{c['name']:<8}失败：{str(e)[:50]}")
            conn.execute("INSERT INTO fetch_log (company_id,data_type,status,message) VALUES (?,?,?,?)",
                         (c["id"], "full", "error", str(e)[:200]))
            conn.commit()
            fail += 1
    print(f"\n完成：成功 {ok} / 失败 {fail}")
    conn.close()

if __name__ == "__main__":
    main()
