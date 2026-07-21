# -*- coding: utf-8 -*-
"""回填多季度财务历史到 financial_history 表（看板八季趋势的数据源）。

说明：yfinance 季度数据约 5-6 季（免费源限制），先回填可用的，
     完整 8 季将来从财报 PDF 补。财务值均为报告币种（同公司跨季一致，可画趋势）。
"""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn
import yfinance as yf

_REV  = ["Total Revenue", "Revenue", "Operating Revenue"]
_GP   = ["Gross Profit"]
_OP   = ["Operating Income", "EBIT"]
_NI   = ["Net Income", "Net Income Common Stockholders",
         "Net Income From Continuing Operation Net Minority Interest"]
_FCF  = ["Free Cash Flow"]
_TA   = ["Total Assets"]
_TD   = ["Total Debt", "Long Term Debt And Capital Lease Obligation"]
_CASH = ["Cash And Cash Equivalents", "Cash", "Cash Cash Equivalents And Short Term Investments"]
_EQ   = ["Stockholders Equity", "Total Stockholder Equity", "Common Stock Equity"]


def _val(df, keys, date):
    if df is None or getattr(df, "empty", True):
        return None
    for k in keys:
        if k in df.index and date in df.columns:
            v = df.loc[k, date]
            try:
                return float(v) if v == v else None
            except (TypeError, ValueError):
                return None
    return None


def _pct(n, d):
    try:
        return round(n / d * 100, 2) if (n is not None and d) else None
    except (TypeError, ZeroDivisionError):
        return None


def quarter_label(date):
    return f"{date.year}Q{(date.month - 1) // 3 + 1}"


def backfill_company(conn, company_id, ticker):
    t = yf.Ticker(ticker)
    inc = getattr(t, "quarterly_income_stmt", None)
    cf  = getattr(t, "quarterly_cashflow", None)
    bs  = getattr(t, "quarterly_balance_sheet", None)
    if inc is None or inc.empty:
        return 0
    n = 0
    for date in inc.columns:           # 每个季度（最新在前）
        rev = _val(inc, _REV, date)
        if rev is None:            # 最老一季常是残数据，跳过（宁缺勿错）
            continue
        gp  = _val(inc, _GP, date)
        op  = _val(inc, _OP, date)
        ni  = _val(inc, _NI, date)
        fcf = _val(cf, _FCF, date)
        ta  = _val(bs, _TA, date)
        td  = _val(bs, _TD, date)
        cash= _val(bs, _CASH, date)
        eq  = _val(bs, _EQ, date)
        # 年化 ROE ≈ 季度净利×4 / 权益
        roe = _pct(ni * 4, eq) if ni is not None else None
        conn.execute("""
            INSERT OR REPLACE INTO financial_history
            (company_id,period,revenue,gross_profit,operating_income,net_income,fcf,
             total_assets,total_debt,cash,gross_margin,operating_margin,net_margin,roe,roic,report_date)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (company_id, quarter_label(date), rev, gp, op, ni, fcf, ta, td, cash,
             _pct(gp, rev), _pct(op, rev), _pct(ni, rev), roe, None,
             date.strftime("%Y-%m-%d")))
        n += 1
    conn.commit()
    return n


def main():
    conn = get_conn()
    companies = conn.execute("SELECT id,ticker,name FROM companies ORDER BY id").fetchall()
    print("回填多季度财务历史...\n")
    for c in companies:
        try:
            n = backfill_company(conn, c["id"], c["ticker"])
            # 显示回填的季度
            qs = [r["period"] for r in conn.execute(
                "SELECT period FROM financial_history WHERE company_id=? ORDER BY period", (c["id"],))]
            print(f"  ✓ {c['ticker']:<7}{c['name']:<8}{n} 季  {qs}")
        except Exception as e:
            print(f"  ✗ {c['ticker']:<7}失败：{str(e)[:50]}")
        time.sleep(0.3)
    conn.close()


if __name__ == "__main__":
    main()
