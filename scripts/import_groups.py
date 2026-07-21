# -*- coding: utf-8 -*-
"""批量导入公司分组清单（~42 家，10 个主题分组）。幂等（INSERT OR IGNORE）。

映射：中文名 → (ticker, 英文名, 市场, 交易币种, 报告币种, 分组)
报告币种说明：中概股多报 CNY，台积电报 TWD，阿斯麦报 EUR，美股报 USD。
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn, init_db

# (中文名, ticker, 英文名, 市场, 交易币种, 报告币种, 分组)
COMPANIES = [
    # ── 中概互联网 ──
    ("阿里巴巴", "BABA", "Alibaba", "NYSE(ADR)", "USD", "CNY", "中概互联网"),
    ("百度", "BIDU", "Baidu", "NASDAQ(ADR)", "USD", "CNY", "中概互联网"),
    ("腾讯", "TCEHY", "Tencent", "OTC(ADR)", "USD", "CNY", "中概互联网"),
    ("美团", "3690.HK", "Meituan", "HKEX", "HKD", "CNY", "中概互联网"),
    ("快手", "1024.HK", "Kuaishou", "HKEX", "HKD", "CNY", "中概互联网"),
    ("哔哩哔哩", "BILI", "Bilibili", "NASDAQ(ADR)", "USD", "CNY", "中概互联网"),
    # ── 中概硬科技 ──
    ("小米", "1810.HK", "Xiaomi", "HKEX", "HKD", "CNY", "中概硬科技"),
    ("小鹏汽车", "XPEV", "XPeng", "NYSE(ADR)", "USD", "CNY", "中概硬科技"),
    ("比亚迪", "1211.HK", "BYD", "HKEX", "HKD", "CNY", "中概硬科技"),
    ("中芯国际", "0981.HK", "SMIC", "HKEX", "HKD", "USD", "中概硬科技"),
    # ── 加密货币 ──
    ("Circle", "CRCL", "Circle", "NYSE", "USD", "USD", "加密货币"),
    ("Coinbase", "COIN", "Coinbase", "NASDAQ", "USD", "USD", "加密货币"),
    ("Robinhood", "HOOD", "Robinhood", "NASDAQ", "USD", "USD", "加密货币"),
    # ── 电动车/机器人/航天 ──
    ("特斯拉", "TSLA", "Tesla", "NASDAQ", "USD", "USD", "电动车机器人"),
    ("小马智行", "PONY", "PonyAI", "NASDAQ(ADR)", "USD", "CNY", "电动车机器人"),
    ("文远知行", "WRD", "WeRide", "NASDAQ(ADR)", "USD", "CNY", "电动车机器人"),
    ("优必选", "9880.HK", "UBTECH", "HKEX", "HKD", "CNY", "电动车机器人"),
    ("火箭实验室", "RKLB", "RocketLab", "NASDAQ", "USD", "USD", "电动车机器人"),
    # ── 半导体 ──
    ("英伟达", "NVDA", "NVIDIA", "NASDAQ", "USD", "USD", "半导体"),
    ("AMD", "AMD", "AMD", "NASDAQ", "USD", "USD", "半导体"),
    ("博通", "AVGO", "Broadcom", "NASDAQ", "USD", "USD", "半导体"),
    ("台积电", "TSM", "TSMC", "NYSE(ADR)", "USD", "TWD", "半导体"),
    ("美光", "MU", "Micron", "NASDAQ", "USD", "USD", "半导体"),
    ("Arm", "ARM", "Arm", "NASDAQ(ADR)", "USD", "USD", "半导体"),
    ("英特尔", "INTC", "Intel", "NASDAQ", "USD", "USD", "半导体"),
    ("阿斯麦", "ASML", "ASML", "NASDAQ(ADR)", "USD", "EUR", "半导体"),
    ("SK海力士", "000660.KS", "SK Hynix", "KRX", "KRW", "KRW", "半导体"),
    # ── AI算力/云 ──
    ("甲骨文", "ORCL", "Oracle", "NYSE", "USD", "USD", "AI算力云"),
    ("Nebius", "NBIS", "Nebius", "NASDAQ", "USD", "USD", "AI算力云"),
    ("CoreWeave", "CRWV", "CoreWeave", "NASDAQ", "USD", "USD", "AI算力云"),
    ("IBM", "IBM", "IBM", "NYSE", "USD", "USD", "AI算力云"),
    # ── 量子计算 ──
    ("D-Wave", "QBTS", "D-Wave", "NYSE", "USD", "USD", "量子计算"),
    ("IonQ", "IONQ", "IonQ", "NYSE", "USD", "USD", "量子计算"),
    ("Rigetti", "RGTI", "Rigetti", "NASDAQ", "USD", "USD", "量子计算"),
    # ── 美股七姐妹 ──
    ("Meta", "META", "Meta", "NASDAQ", "USD", "USD", "七姐妹"),
    ("亚马逊", "AMZN", "Amazon", "NASDAQ", "USD", "USD", "七姐妹"),
    ("微软", "MSFT", "Microsoft", "NASDAQ", "USD", "USD", "七姐妹"),
    ("苹果", "AAPL", "Apple", "NASDAQ", "USD", "USD", "七姐妹"),
    ("谷歌", "GOOGL", "Alphabet", "NASDAQ", "USD", "USD", "七姐妹"),
    # ── 软件股 ──
    ("Palantir", "PLTR", "Palantir", "NASDAQ", "USD", "USD", "软件股"),
    ("Shopify", "SHOP", "Shopify", "NYSE", "USD", "USD", "软件股"),
    ("Salesforce", "CRM", "Salesforce", "NYSE", "USD", "USD", "软件股"),
    ("ServiceNow", "NOW", "ServiceNow", "NYSE", "USD", "USD", "软件股"),
    ("Snowflake", "SNOW", "Snowflake", "NYSE", "USD", "USD", "软件股"),
    ("AppLovin", "APP", "AppLovin", "NASDAQ", "USD", "USD", "软件股"),
    ("Figma", "FIG", "Figma", "NYSE", "USD", "USD", "软件股"),
    # ── AI医疗 ──
    ("Tempus AI", "TEM", "TempusAI", "NASDAQ", "USD", "USD", "AI医疗"),
    ("Recursion", "RXRX", "Recursion", "NASDAQ", "USD", "USD", "AI医疗"),
]


def main():
    init_db()
    conn = get_conn()
    sql = """INSERT OR IGNORE INTO companies
        (name,ticker,name_en,market,currency,report_currency,group_name,tracking_level,is_holding)
        VALUES (?,?,?,?,?,?,?,?,0)"""
    added = 0
    for cn, tk, en, mkt, tccy, rccy, grp in COMPANIES:
        cur = conn.execute(sql, (cn, tk, en, mkt, tccy, rccy, grp, "watch"))
        added += cur.rowcount
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    print(f"本次新增 {added} 家（已存在的跳过），数据库共 {total} 家公司\n")
    # 按分组统计
    for r in conn.execute("""SELECT group_name, COUNT(*) n FROM companies
                             GROUP BY group_name ORDER BY n DESC"""):
        print(f"  {r['group_name']:<12}{r['n']} 家")
    conn.close()


if __name__ == "__main__":
    main()
