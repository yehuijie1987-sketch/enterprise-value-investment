# -*- coding: utf-8 -*-
"""验证 yfinance 能否拉取目标 ticker（含港股/韩股/中概ADR 等易出错品种）"""
import yfinance as yf

# (ticker, 名称, 类型)
TICKERS = [
    ("IBM",     "IBM",        "美股"),
    ("TSM",     "台积电ADR",   "中概/台ADR"),
    ("ASML",    "阿斯麦ADR",   "美股ADR"),
    ("NVDA",    "英伟达",      "美股"),
    ("TCEHY",   "腾讯ADR",     "中概ADR"),
    ("BABA",    "阿里ADR",     "中概ADR"),
    ("PDD",     "拼多多ADR",   "中概ADR"),
    ("0700.HK", "腾讯港股",    "港股"),
    ("1810.HK", "小米港股",    "港股"),
    ("000660.KS","SK海力士",   "韩股"),
]

print(f"{'代码':<12}{'名称':<10}{'类型':<10}{'最新收盘':>12}{'日期':>12}  状态")
print("-"*70)
ok, fail = 0, 0
for sym, name, kind in TICKERS:
    try:
        t = yf.Ticker(sym)
        hist = t.history(period="5d")
        if hist.empty:
            print(f"{sym:<12}{name:<10}{kind:<10}{'—':>12}{'—':>12}  ✗ 无数据")
            fail += 1
            continue
        last = hist.iloc[-1]
        price = last["Close"]
        date = hist.index[-1].strftime("%Y-%m-%d")
        cur = ""
        try:
            cur = (t.fast_info.get("currency") if hasattr(t.fast_info,"get") else t.fast_info.currency) or ""
        except Exception:
            pass
        print(f"{sym:<12}{name:<10}{kind:<10}{price:>12.2f}{date:>12}  ✓ {cur}")
        ok += 1
    except Exception as e:
        print(f"{sym:<12}{name:<10}{kind:<10}{'—':>12}{'—':>12}  ✗ {str(e)[:30]}")
        fail += 1

print("-"*70)
print(f"成功 {ok} / 失败 {fail}")
