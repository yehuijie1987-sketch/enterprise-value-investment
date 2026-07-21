# -*- coding: utf-8 -*-
"""导入首批 5 家公司（ASML 闭环演练那 5 家）到 companies 表。幂等。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn, init_db

# (ticker, 中文名, 英文名, 市场, 货币, 行业, 分组, 跟踪级别, 持仓, 论点摘要)
SEED = [
    # (ticker, 中文名, 英文名, 市场, 交易货币, 报告货币, 行业, 分组, 跟踪级别, 持仓, 论点摘要)
    ("IBM", "国际商业机器", "IBM", "NYSE", "USD", "USD", "企业IT/软件",
     "美股", "coverage", 1, "软件+AI转型兑现中；高估，安全边际偏紧（V3.0：减持/观察）"),
    ("TSM", "台积电", "TSMC", "NYSE(ADR)", "USD", "TWD", "半导体代工",
     "半导体股", "coverage", 1, "AI算力制造中枢；先进制程近乎垄断，毛利率/ROIC历史高位"),
    ("ASML", "阿斯麦", "ASML", "NASDAQ(ADR)", "USD", "EUR", "半导体设备",
     "半导体股", "coverage", 1, "EUV独家垄断，产业链瓶颈；伟大公司但高估~45%（V3.0：减持/观察）"),
    ("NVDA", "英伟达", "NVIDIA", "NASDAQ", "USD", "USD", "半导体设计",
     "七姐妹", "coverage", 1, "AI算力需求高地，ROIC 64%；但供给受制于台积电，增速回落"),
    ("TCEHY", "腾讯", "Tencent", "NYSE(ADR)", "USD", "CNY", "互联网平台",
     "中概股", "coverage", 1, "广告+电商稳健，AI投入变现，回购支撑股东回报"),
]

def main():
    init_db()
    conn = get_conn()
    sql = """INSERT OR IGNORE INTO companies
        (ticker,name,name_en,market,currency,report_currency,sector,group_name,tracking_level,is_holding,thesis_summary)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)"""
    for row in SEED:
        conn.execute(sql, row)
    conn.commit()
    rows = conn.execute(
        "SELECT id,ticker,name,group_name,tracking_level FROM companies ORDER BY id").fetchall()
    print(f"已导入 {len(rows)} 家公司：")
    for r in rows:
        print(f"  [{r['id']}] {r['ticker']:<7}{r['name']:<8}{r['group_name']:<8}{r['tracking_level']}")
    conn.close()

if __name__ == "__main__":
    main()
