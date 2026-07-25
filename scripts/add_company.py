# -*- coding: utf-8 -*-
"""一键添加新公司到跟踪列表。

用法：
  .venv/bin/python scripts/add_company.py TSM 台积电 --group 半导体 --level coverage
  .venv/bin/python scripts/add_company.py META            # 自动从 yfinance 拉信息
  .venv/bin/python scripts/add_company.py 0700.HK 腾讯    # 港股
"""
import sys, argparse
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn, init_db


def fetch_info(ticker: str) -> dict:
    """从 yfinance 自动获取公司基本信息。"""
    try:
        import yfinance as yf
        t = yf.Ticker(ticker)
        info = t.info or {}
        return {
            "name_en": info.get("shortName") or info.get("longName") or ticker,
            "market": info.get("exchange", ""),
            "currency": info.get("currency", "USD"),
            "sector": info.get("sector", ""),
        }
    except Exception:
        return {"name_en": ticker, "market": "", "currency": "USD", "sector": ""}


def main():
    parser = argparse.ArgumentParser(description="添加一家公司到跟踪列表")
    parser.add_argument("ticker", help="股票代码，如 NVDA / 0700.HK / TSM")
    parser.add_argument("name", nargs="?", help="中文名（可选，不填则用英文名）")
    parser.add_argument("--group", default="自选", help="分组名（默认：自选）")
    parser.add_argument("--level", default="watch",
                        choices=["watch", "coverage", "holding", "exited"],
                        help="跟踪级别（默认 watch）")
    parser.add_argument("--holding", action="store_true", help="标记为持仓")
    parser.add_argument("--thesis", default="", help="投资论点摘要")
    args = parser.parse_args()

    init_db()
    conn = get_conn()

    # 检查是否已存在
    existing = conn.execute("SELECT id FROM companies WHERE ticker=?", (args.ticker,)).fetchone()
    if existing:
        print(f"⚠️  {args.ticker} 已在列表中 (id={existing['id']})，跳过。")
        conn.close()
        return

    # 自动拉取信息
    print(f"正在获取 {args.ticker} 的信息...")
    info = fetch_info(args.ticker)

    name = args.name or info["name_en"]
    # 报告货币默认同交易货币
    report_ccy = info["currency"]

    conn.execute("""
        INSERT INTO companies (ticker, name, name_en, market, currency, report_currency,
                               sector, group_name, tracking_level, is_holding, thesis_summary)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
    """, (args.ticker, name, info["name_en"], info["market"], info["currency"],
          report_ccy, info["sector"], args.group, args.level, int(args.holding), args.thesis))
    conn.commit()

    cid = conn.execute("SELECT id FROM companies WHERE ticker=?", (args.ticker,)).fetchone()["id"]
    print(f"✅ 已添加: [{cid}] {args.ticker} {name}  [{args.group}] {args.level}")

    # 拉取初始数据
    print("正在拉取市场数据...")
    try:
        from services.data_fetcher import build_current_facts, store_facts
        facts = build_current_facts(args.ticker, report_ccy)
        store_facts(conn, cid, facts)
        p = facts.get("price")
        pe = facts.get("pe_ttm")
        print(f"   价格: {p} {facts.get('currency','')}  PE: {pe}  季度: {facts.get('latest_quarter')}")
    except Exception as e:
        print(f"   ⚠️ 数据拉取失败（可稍后运行 refresh_all.py）: {e}")

    conn.close()
    print("\n完成。运行以下命令可回填财务历史：")
    print(f"  .venv/bin/python scripts/backfill_financials.py")


if __name__ == "__main__":
    main()
