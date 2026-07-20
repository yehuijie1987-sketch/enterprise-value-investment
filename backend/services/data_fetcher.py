# -*- coding: utf-8 -*-
"""数据拉取服务：从 yfinance 拉取股价/估值/财务数据，组装统一事实并入库。

核心设计：
- 所有数据带 snapshot_at 时间戳，写入 current_facts（统一事实表）。
- 港股/韩股当天未收盘的 NaN 行会被 dropna 掉，取最后有效收盘。
- 价格拉取带 yf.download 回退，应对 history() 偶发失败。
- 财务数据尽力提取，缺失项为 None（不编造）。
"""
import json
import datetime
import yfinance as yf

# yfinance 财务指标名 → 我们的字段（带常见别名回退）
_REV_KEYS    = ["Total Revenue", "Revenue", "Operating Revenue"]
_GP_KEYS     = ["Gross Profit"]
_OP_KEYS     = ["Operating Income", "EBIT"]
_NI_KEYS     = ["Net Income", "Net Income Common Stockholders"]
_FCF_KEYS    = ["Free Cash Flow"]
_EQUITY_KEYS = ["Stockholders Equity", "Total Stockholder Equity",
                "Stockholders Equity And Minority Interest"]


def _pick(df, keys):
    """从 yfinance 财务 DataFrame（index=指标名）安全取第一个匹配行的最新值。"""
    if df is None or getattr(df, "empty", True):
        return None, None
    for k in keys:
        if k in df.index:
            row = df.loc[k].dropna()
            if not row.empty:
                try:
                    return float(row.iloc[0]), row.index[0]
                except (TypeError, ValueError):
                    return None, None
    return None, None


def _pct(num, den):
    try:
        if num is None or den is None or den == 0:
            return None
        return round(num / den * 100, 2)
    except (TypeError, ZeroDivisionError):
        return None


def _f(v):
    try:
        return float(v) if v == v else None      # NaN != NaN
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        return int(v) if v == v else None
    except (TypeError, ValueError):
        return None


def fetch_price_history(ticker: str, period: str = "1y"):
    """拉取价格历史，带 download 回退，dropna 掉未收盘的当天行。"""
    hist = None
    try:
        hist = yf.Ticker(ticker).history(period=period)
    except Exception:
        hist = None
    if hist is None or hist.empty:
        try:  # 回退：yf.download 有时更稳
            hist = yf.download(ticker, period=period, auto_adjust=False, progress=False)
        except Exception:
            return None
    if hist is None or hist.empty:
        return None
    # download 单标的也可能返回多级列，扁平化
    if hasattr(hist.columns, "nlevels") and hist.columns.nlevels > 1:
        hist.columns = hist.columns.get_level_values(0)
    hist = hist.dropna(subset=["Close"])         # 关键修复：去掉当天未收盘 NaN
    return hist if not hist.empty else None


def fetch_valuation(ticker: str) -> dict:
    """拉取估值指标（市值/PE/PB 等）。优先 fast_info，缺失项用 info 补。"""
    t = yf.Ticker(ticker)
    out = {"market_cap": None, "pe_ttm": None, "pb": None,
           "dividend_yield": None, "currency": None}
    try:
        fi = t.fast_info
        out["market_cap"] = _f(fi.market_cap) if hasattr(fi, "market_cap") else None
        out["currency"]   = getattr(fi, "currency", None)
    except Exception:
        pass
    try:
        info = t.info
        out["pe_ttm"]         = _f(info.get("trailingPE"))
        out["pb"]             = _f(info.get("priceToBook"))
        dy = _f(info.get("dividendYield"))
        out["dividend_yield"] = round(dy * 100, 2) if dy else None
        out["market_cap"]     = out["market_cap"] or _f(info.get("marketCap"))
        out["currency"]       = out["currency"] or info.get("currency")
    except Exception:
        pass
    return out


def fetch_financials(ticker: str) -> dict:
    """拉取最新季度财务，返回字段字典 + 最新季度标签。"""
    t = yf.Ticker(ticker)
    inc = getattr(t, "quarterly_income_stmt", None)
    bs  = getattr(t, "quarterly_balance_sheet", None)
    cf  = getattr(t, "quarterly_cashflow", None)

    revenue, rev_date = _pick(inc, _REV_KEYS)
    gp, _   = _pick(inc, _GP_KEYS)
    op, _   = _pick(inc, _OP_KEYS)
    ni, _   = _pick(inc, _NI_KEYS)
    fcf, _  = _pick(cf, _FCF_KEYS)
    equity, _ = _pick(bs, _EQUITY_KEYS)

    latest_quarter = None
    if rev_date is not None:
        try:
            latest_quarter = f"{rev_date.year}Q{(rev_date.month - 1) // 3 + 1}"
        except Exception:
            latest_quarter = str(rev_date)[:7]

    return {
        "latest_quarter": latest_quarter,
        "revenue": revenue,
        "gross_margin": _pct(gp, revenue),
        "operating_margin": _pct(op, revenue),
        "net_margin": _pct(ni, revenue),
        "fcf": fcf,
        "roe": _pct(ni, equity),
        "roic": None,   # 需更复杂的投入资本计算，Phase 1 暂略
    }


def build_current_facts(ticker: str) -> dict:
    """汇总一家公司的统一事实（价格 + 估值 + 财务）。"""
    hist = fetch_price_history(ticker)
    val  = fetch_valuation(ticker)
    fin  = fetch_financials(ticker)

    facts = {**val, **fin}
    if hist is not None and not hist.empty:
        last = hist.iloc[-1]
        facts["price"]      = round(float(last["Close"]), 2)
        facts["price_date"] = hist.index[-1].strftime("%Y-%m-%d")
    else:
        facts["price"], facts["price_date"] = None, None

    # 原始备份：价格尾部用字符串日期键（json 安全），便于追溯
    price_tail = {}
    if hist is not None and not hist.empty:
        price_tail = {ts.strftime("%Y-%m-%d"): round(float(v), 2)
                      for ts, v in hist["Close"].tail(5).items()}
    raw = {"price_tail": price_tail, "valuation": val}
    facts["raw_json"] = json.dumps(raw, ensure_ascii=False, default=str)
    facts["_hist"] = hist     # 内部传递用，不入 current_facts 列
    return facts


# current_facts 的列（与 schema 对应）
_FACT_COLS = ["company_id", "price", "price_date", "currency", "market_cap",
              "pe_ttm", "pb", "ps_ttm", "ev_ebitda", "dividend_yield",
              "latest_quarter", "revenue", "revenue_yoy", "gross_margin",
              "operating_margin", "net_margin", "fcf", "roe", "roic",
              "snapshot_at", "source", "raw_json"]


def store_facts(conn, company_id: int, facts: dict) -> None:
    """把统一事实写入 current_facts + price_history，并记 fetch_log。"""
    hist = facts.pop("_hist", None)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    row = []
    for c in _FACT_COLS:
        if c == "company_id":
            row.append(company_id)
        elif c == "snapshot_at":
            row.append(now)
        elif c == "source":
            row.append("yfinance")
        else:
            row.append(facts.get(c))

    placeholders = ",".join("?" for _ in _FACT_COLS)
    update = ",".join(f"{c}=excluded.{c}" for c in _FACT_COLS if c != "company_id")
    conn.execute(
        f"INSERT INTO current_facts ({','.join(_FACT_COLS)}) VALUES ({placeholders}) "
        f"ON CONFLICT(company_id) DO UPDATE SET {update}", row)

    # 写 price_history
    if hist is not None and not hist.empty:
        for ts, r in hist.iterrows():
            conn.execute(
                "INSERT OR REPLACE INTO price_history "
                "(company_id,date,open,high,low,close,volume) VALUES (?,?,?,?,?,?,?)",
                (company_id, ts.strftime("%Y-%m-%d"),
                 _f(r.get("Open")), _f(r.get("High")), _f(r.get("Low")),
                 _f(r.get("Close")), _i(r.get("Volume"))))

    conn.execute(
        "INSERT INTO fetch_log (company_id,data_type,status,message) VALUES (?,?,?,?)",
        (company_id, "full", "success",
         f"price={facts.get('price')} {facts.get('currency')} @ {facts.get('price_date')}"))
    conn.commit()
