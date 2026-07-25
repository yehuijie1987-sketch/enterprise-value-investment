# -*- coding: utf-8 -*-
"""数据拉取服务 v2：从 yfinance 拉取数据，自己重算估值指标，带校验。

v2 关键改进（修复 yfinance 数据质量问题）：
- 不再信任 yfinance 的 bookValue/priceToBook（对 ADR 是坏值，如 ASML PB=1565）。
- PB/ROE/PE 全部用财报原始数据重算：
    ROE = 年度净利 / 股东权益（同币种，最稳）
    PB  = 市值 / (股东权益 × 汇率)（ADR 需把报告币种权益换算到交易币种）
    PE  = 市值 / TTM净利（TTM=最近4季净利之和）
- 尽量不用 t.info（慢且会超时），价格/市值/股本走 fast_info。
- 合理性检查：指标超出合理区间 → NULL（宁缺勿错，错数据会误导智能体）。
- 港股/韩股当天未收盘 NaN 行 dropna。
"""
import json
import datetime
import yfinance as yf

# 财务指标名别名（yfinance 不同版本命名不一）
_REV_KEYS    = ["Total Revenue", "Revenue", "Operating Revenue"]
_GP_KEYS     = ["Gross Profit"]
_OP_KEYS     = ["Operating Income", "EBIT"]
_NI_KEYS     = ["Net Income", "Net Income Common Stockholders"]
_FCF_KEYS    = ["Free Cash Flow"]
_EQUITY_KEYS = ["Stockholders Equity", "Total Stockholder Equity",
                "Common Stock Equity", "Minority Interest"]
_TA_KEYS   = ["Total Assets"]
_TD_KEYS   = ["Total Debt", "Long Term Debt And Capital Lease Obligation"]
_CASH_KEYS = ["Cash And Cash Equivalents", "Cash", "Cash Cash Equivalents And Short Term Investments"]

# 合理性区间（超出 → NULL）
BOUNDS = {
    "pe_ttm": (-300, 300),
    "pb": (-100, 100),          # 抓住 ASML 1565 这类坏值
    "roe": (-200, 200),
    "gross_margin": (-50, 100),
    "operating_margin": (-80, 100),
    "net_margin": (-80, 100),
}


# ── 通用小工具 ──────────────────────────────────────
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

def _pick_latest(df, keys):
    """从财报 DataFrame（index=指标名，列=日期，最新在前）取第一个匹配的最新值。"""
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

def _ttm_net_income(qinc):
    """最近 4 季净利之和（TTM）。不足 4 季返回 None。"""
    if qinc is None or getattr(qinc, "empty", True):
        return None
    for k in _NI_KEYS:
        if k in qinc.index:
            row = qinc.loc[k].dropna()
            if len(row) >= 4:
                return float(row.iloc[:4].sum())
    return None

def _pct(num, den):
    try:
        if num is None or den is None or den == 0:
            return None
        return round(num / den * 100, 2)
    except (TypeError, ZeroDivisionError):
        return None


# ── 汇率（带缓存，避免批量拉取时重复请求）──────────────
_FX_CACHE = {}

def get_fx(from_ccy: str, to_ccy: str):
    """取汇率（如 EUR→USD）。同币种返回 1.0，失败返回 None。结果缓存。"""
    if not from_ccy or not to_ccy or from_ccy == to_ccy:
        return 1.0
    key = (from_ccy, to_ccy)
    if key in _FX_CACHE:
        return _FX_CACHE[key]
    rate = None
    try:
        h = yf.Ticker(f"{from_ccy}{to_ccy}=X").history(period="5d")
        if h is not None and not h.empty:
            close = h["Close"].dropna()
            if not close.empty:
                rate = float(close.iloc[-1])
    except Exception:
        pass
    _FX_CACHE[key] = rate
    return rate


# ── 价格 ────────────────────────────────────────────
def fetch_price_history(ticker: str, period: str = "1y"):
    """价格历史，带 download 回退，dropna 掉未收盘当天行。"""
    hist = None
    try:
        hist = yf.Ticker(ticker).history(period=period)
    except Exception:
        hist = None
    if hist is None or hist.empty:
        try:
            hist = yf.download(ticker, period=period, auto_adjust=False, progress=False)
        except Exception:
            return None
    if hist is None or hist.empty:
        return None
    if hasattr(hist.columns, "nlevels") and hist.columns.nlevels > 1:
        hist.columns = hist.columns.get_level_values(0)
    hist = hist.dropna(subset=["Close"])
    return hist if not hist.empty else None


# ── 快速行情（fast_info，快且稳）─────────────────────
def fetch_fast(ticker: str) -> dict:
    out = {"price": None, "market_cap": None, "currency": None, "shares": None}
    try:
        fi = yf.Ticker(ticker).fast_info
        out["price"]      = _f(getattr(fi, "last_price", None))
        out["market_cap"] = _f(getattr(fi, "market_cap", None))
        out["currency"]   = getattr(fi, "currency", None)
        out["shares"]     = _f(getattr(fi, "shares", None))
    except Exception:
        pass
    return out


# ── 财务原始数据 ────────────────────────────────────
def fetch_financials(ticker: str) -> dict:
    """提取营收/利润率/净利(TTM+年度)/股东权益/FCF。"""
    t = yf.Ticker(ticker)
    inc_a  = getattr(t, "income_stmt", None)            # 年度利润表
    qinc   = getattr(t, "quarterly_income_stmt", None)  # 季度利润表
    bs     = getattr(t, "balance_sheet", None)          # 年度资产负债表
    cf     = getattr(t, "quarterly_cashflow", None)     # 季度现金流

    revenue, rev_date = _pick_latest(qinc, _REV_KEYS)
    gp, _   = _pick_latest(qinc, _GP_KEYS)
    op, _   = _pick_latest(qinc, _OP_KEYS)
    ni_q, _ = _pick_latest(qinc, _NI_KEYS)
    fcf, _  = _pick_latest(cf, _FCF_KEYS)

    ni_annual, _ = _pick_latest(inc_a, _NI_KEYS)        # 年度净利（算 ROE）
    equity, _    = _pick_latest(bs, _EQUITY_KEYS)       # 最新股东权益
    ni_ttm = _ttm_net_income(qinc)                      # TTM 净利（算 PE）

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
        "net_margin": _pct(ni_q, revenue),
        "fcf": fcf,
        "_ni_annual": ni_annual,
        "_ni_ttm": ni_ttm,
        "_equity": equity,
    }


# ── 季度财务历史（多季，供回填/刷新复用）────────────────
def _val_at(df, keys, date):
    """取财报 DataFrame 中指定日期列的第一个匹配指标值。"""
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


def fetch_quarterly_history(ticker: str):
    """返回该公司的季度财务记录列表（跳过空营收季），每条含 period/revenue/利润率/roe 等。"""
    t = yf.Ticker(ticker)
    inc = getattr(t, "quarterly_income_stmt", None)
    cf  = getattr(t, "quarterly_cashflow", None)
    bs  = getattr(t, "quarterly_balance_sheet", None)
    if inc is None or getattr(inc, "empty", True):
        return []
    records = []
    for date in inc.columns:
        rev = _val_at(inc, _REV_KEYS, date)
        if rev is None:                 # 最老一季常残缺，跳过
            continue
        gp = _val_at(inc, _GP_KEYS, date)
        op = _val_at(inc, _OP_KEYS, date)
        ni = _val_at(inc, _NI_KEYS, date)
        fcf = _val_at(cf, _FCF_KEYS, date)
        ta  = _val_at(bs, _TA_KEYS, date)
        td  = _val_at(bs, _TD_KEYS, date)
        cash= _val_at(bs, _CASH_KEYS, date)
        eq  = _val_at(bs, _EQUITY_KEYS, date)
        roe = round(ni * 4 / eq * 100, 2) if (ni is not None and eq) else None
        records.append({
            "period": f"{date.year}Q{(date.month - 1) // 3 + 1}",
            "revenue": rev, "gross_profit": gp, "operating_income": op,
            "net_income": ni, "fcf": fcf, "total_assets": ta,
            "total_debt": td, "cash": cash,
            "gross_margin": _pct(gp, rev), "operating_margin": _pct(op, rev),
            "net_margin": _pct(ni, rev), "roe": roe, "roic": None,
            "report_date": date.strftime("%Y-%m-%d"),
        })
    return records


# ── 重算估值指标（核心修复）─────────────────────────
def compute_indicators(fast: dict, fin: dict, report_ccy: str) -> dict:
    """用财报原始数据重算 ROE/PB/PE，绕开 yfinance 坏字段。"""
    mcap   = fast.get("market_cap")
    equity = fin.get("_equity")
    ni_ann = fin.get("_ni_annual")
    ni_ttm = fin.get("_ni_ttm")
    trade_ccy = fast.get("currency")

    # ROE = 年度净利 / 股东权益（同报告币种，无需汇率，最稳）
    roe = _pct(ni_ann, equity)

    # PB = 市值 / (股东权益 × 汇率)，把报告币种权益换算到交易币种
    pb = None
    fx = get_fx(report_ccy, trade_ccy) if (report_ccy and trade_ccy) else None
    if mcap and equity and fx:
        pb = round(mcap / (equity * fx), 2)

    # PE = 市值 / (净利 × 汇率)，优先 TTM 净利；TTM 缺失（如部分 ADR 季度数据不全）时用年度净利兜底
    pe = None
    ni_for_pe = ni_ttm if ni_ttm else ni_ann
    if mcap and ni_for_pe and ni_for_pe != 0 and fx:
        pe = round(mcap / (ni_for_pe * fx), 2)

    return {"roe": roe, "pb": pb, "pe_ttm": pe, "_fx": fx}


# ── 合理性检查（宁缺勿错）──────────────────────────
def sanitize(facts: dict) -> dict:
    for key, (lo, hi) in BOUNDS.items():
        v = facts.get(key)
        if v is not None and not (lo <= v <= hi):
            facts[key] = None      # 超界 → NULL
    return facts


# ── 组装统一事实 ────────────────────────────────────
def build_current_facts(ticker: str, report_currency: str = "USD") -> dict:
    hist = fetch_price_history(ticker)
    fast = fetch_fast(ticker)
    fin  = fetch_financials(ticker)
    ind  = compute_indicators(fast, fin, report_currency)

    facts = {
        "price":      round(fast["price"], 2) if fast.get("price") else None,
        "price_date": hist.index[-1].strftime("%Y-%m-%d") if (hist is not None and not hist.empty) else None,
        "currency":   fast.get("currency"),
        "market_cap": fast.get("market_cap"),
        "pe_ttm":     ind.get("pe_ttm"),
        "pb":         ind.get("pb"),
        "ps_ttm":     None,
        "ev_ebitda":  None,
        "dividend_yield": None,
        "latest_quarter": fin.get("latest_quarter"),
        "revenue":    fin.get("revenue"),
        "revenue_yoy": None,
        "gross_margin": fin.get("gross_margin"),
        "operating_margin": fin.get("operating_margin"),
        "net_margin": fin.get("net_margin"),
        "fcf":        fin.get("fcf"),
        "roe":        ind.get("roe"),
        "roic":       None,
    }
    facts = sanitize(facts)

    # 原始备份（json 安全：日期键转字符串）
    price_tail = {}
    if hist is not None and not hist.empty:
        price_tail = {ts.strftime("%Y-%m-%d"): round(float(v), 2)
                      for ts, v in hist["Close"].tail(5).items()}
    raw = {"price_tail": price_tail,
           "recomputed": {"pe": ind.get("pe_ttm"), "pb": ind.get("pb"),
                          "roe": ind.get("roe"), "fx": ind.get("_fx"),
                          "equity": fin.get("_equity"), "ni_ttm": fin.get("_ni_ttm")}}
    facts["raw_json"] = json.dumps(raw, ensure_ascii=False, default=str)
    facts["_hist"] = hist
    return facts


# ── 入库 ────────────────────────────────────────────
_FACT_COLS = ["company_id", "price", "price_date", "currency", "market_cap",
              "pe_ttm", "pb", "ps_ttm", "ev_ebitda", "dividend_yield",
              "latest_quarter", "revenue", "revenue_yoy", "gross_margin",
              "operating_margin", "net_margin", "fcf", "roe", "roic",
              "snapshot_at", "source", "raw_json"]


def store_facts(conn, company_id: int, facts: dict) -> None:
    hist = facts.pop("_hist", None)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = []
    for c in _FACT_COLS:
        if c == "company_id":
            row.append(company_id)
        elif c == "snapshot_at":
            row.append(now)
        elif c == "source":
            row.append("yfinance-v2")
        else:
            row.append(facts.get(c))
    ph = ",".join("?" for _ in _FACT_COLS)
    upd = ",".join(f"{c}=excluded.{c}" for c in _FACT_COLS if c != "company_id")
    conn.execute(
        f"INSERT INTO current_facts ({','.join(_FACT_COLS)}) VALUES ({ph}) "
        f"ON CONFLICT(company_id) DO UPDATE SET {upd}", row)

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
         f"v2 price={facts.get('price')} PE={facts.get('pe_ttm')} PB={facts.get('pb')} ROE={facts.get('roe')}"))
    conn.commit()
