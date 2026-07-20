# -*- coding: utf-8 -*-
"""验证统一事实表：数据一致性、可查询性，并演示"喂给智能体"的数据快照。"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn

conn = get_conn()

print("="*72)
print("① 统一事实表 current_facts 全量（所有智能体读这一份）")
print("="*72)
rows = conn.execute("""
    SELECT c.ticker, c.name, f.price, f.currency, f.price_date, f.pe_ttm, f.pb,
           f.gross_margin, f.net_margin, f.roe, f.latest_quarter, f.market_cap, f.snapshot_at
    FROM current_facts f JOIN companies c ON c.id=f.company_id ORDER BY c.id
""").fetchall()
hdr = f"{'代码':<7}{'现价':>10}{'PE':>8}{'PB':>7}{'毛利率':>8}{'净利率':>8}{'ROE':>7}{'季度':>9}"
print(hdr); print("-"*72)
for r in rows:
    mc = f"{r['market_cap']/1e9:.0f}B" if r['market_cap'] else "—"
    print(f"{r['ticker']:<7}{r['price']:>10.2f}{r['pe_ttm']:>8.1f}"
          f"{(r['pb'] or 0):>7.1f}{(r['gross_margin'] or 0):>7.1f}%"
          f"{(r['net_margin'] or 0):>7.1f}%{(r['roe'] or 0):>6.1f}%{r['latest_quarter']:>9}")

print("\n" + "="*72)
print("② 数据一致性检查（关键！演练暴露的 #1 问题）")
print("="*72)
snaps = {r['snapshot_at'] for r in rows}
prices = {r['price_date'] for r in rows}
print(f"  快照时间戳 snapshot_at：{snaps}")
print(f"  价格日期 price_date  ：{prices}")
print(f"  → 结论：{'✅ 全部同一快照，智能体读到的数据一致' if len(snaps)==1 else '⚠️ 快照不一致'}")

print("\n" + "="*72)
print("③ 历史数据入库情况")
print("="*72)
for r in conn.execute("""
    SELECT c.ticker, COUNT(p.date) n, MIN(p.date) mn, MAX(p.date) mx
    FROM companies c LEFT JOIN price_history p ON p.company_id=c.id GROUP BY c.id ORDER BY c.id
"""):
    print(f"  {r['ticker']:<7}{r['n']:>4} 条日线  ({r['mn']} ~ {r['mx']})")

print("\n" + "="*72)
print("④ 演示：喂给智能体的数据快照（ASML）")
print("="*72)
asml = conn.execute("""
    SELECT c.name, f.* FROM current_facts f JOIN companies c ON c.id=f.company_id
    WHERE c.ticker='ASML'
""").fetchone()
snapshot = {
    "公司": asml["name"],
    "数据截至": asml["snapshot_at"],
    "价格": f"{asml['price']} {asml['currency']} ({asml['price_date']})",
    "市值": f"{asml['market_cap']/1e9:.1f}B {asml['currency']}" if asml['market_cap'] else None,
    "PE_TTM": round(asml["pe_ttm"],1) if asml["pe_ttm"] else None,
    "PB": round(asml["pb"],2) if asml["pb"] else None,
    "毛利率": f"{asml['gross_margin']}%" if asml["gross_margin"] else None,
    "净利率": f"{asml['net_margin']}%" if asml["net_margin"] else None,
    "最新季度": asml["latest_quarter"],
}
print(json.dumps(snapshot, ensure_ascii=False, indent=2))
print("\n  ↑ 智能体（V3.0/V3.1/风控）分析时统一读这份快照 → 不会再出现价格锚打架")
conn.close()
