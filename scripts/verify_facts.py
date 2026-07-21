# -*- coding: utf-8 -*-
"""验证统一事实表 v2：重点确认 PE/PB/ROE 重算后全部合理（数据质量校验层的验收）。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn

# 合理区间（与 data_fetcher.BOUNDS 一致）
BOUNDS = {"pe_ttm": (0, 100), "pb": (0, 80), "roe": (-50, 150),
          "gross_margin": (0, 100), "net_margin": (-50, 100)}

conn = get_conn()
rows = conn.execute("""
    SELECT c.ticker, c.name, c.report_currency, f.price, f.currency, f.price_date,
           f.pe_ttm, f.pb, f.roe, f.gross_margin, f.net_margin, f.market_cap, f.latest_quarter
    FROM current_facts f JOIN companies c ON c.id=f.company_id ORDER BY c.id
""").fetchall()

print("="*78)
print("统一事实表 v2 · 重算后指标验收")
print("="*78)
print(f"{'代码':<7}{'现价':>9}{'PE':>8}{'PB':>8}{'ROE%':>8}{'毛利%':>8}{'净利%':>8}{'季度':>9}")
print("-"*78)
problems = []
for r in rows:
    print(f"{r['ticker']:<7}{r['price']:>9.2f}"
          f"{(r['pe_ttm'] if r['pe_ttm'] is not None else float('nan')):>8.1f}"
          f"{(r['pb'] if r['pb'] is not None else float('nan')):>8.1f}"
          f"{(r['roe'] if r['roe'] is not None else float('nan')):>8.1f}"
          f"{(r['gross_margin'] or 0):>8.1f}{(r['net_margin'] or 0):>8.1f}"
          f"{r['latest_quarter']:>9}")
    # 合理性检查
    for key, (lo, hi) in BOUNDS.items():
        v = r[key]
        if v is not None and not (lo <= v <= hi):
            problems.append(f"{r['ticker']} {key}={v} 超出 [{lo},{hi}]")

print("-"*78)
print("\n【合理性检查】")
if problems:
    for p in problems:
        print(f"  ⚠️ {p}")
else:
    print("  ✅ 所有非空指标均在合理区间（无 ASML PB=1565 这类坏值）")

print("\n【数据一致性】")
price_dates = {r['price_date'] for r in rows}
print(f"  价格日期：{price_dates}  →  {'✅ 全部同一交易日' if len(price_dates)==1 else '⚠️ 不一致'}")
nulls = [(r['ticker'], r['pe_ttm'] is None, r['pb'] is None, r['roe'] is None) for r in rows]
print(f"  空值情况（宁缺勿错）：")
for r in rows:
    miss = [k for k in ['pe_ttm','pb','roe'] if r[k] is None]
    print(f"    {r['ticker']:<7}{'缺失: '+','.join(miss) if miss else '✓ PE/PB/ROE 齐全'}")

print("\n【历史数据】")
for r in conn.execute("""SELECT c.ticker, COUNT(p.date) n FROM companies c
    LEFT JOIN price_history p ON p.company_id=c.id GROUP BY c.id ORDER BY c.id"""):
    print(f"  {r['ticker']:<7}{r['n']:>4} 条日线")
conn.close()
