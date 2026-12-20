"""Replay crude_master_analyzer's bias rule on CRUDEOIL27JANFUT minute candles (Oct-Dec 2026).

Same scoring as the live script except PCR (Kite keeps no option OI history): VWAP 25, EMA9>21 20,
price>EMA50 15, RSI>=55/<=45 15, price vs day open 10. Measures whether the signal side was right
60 minutes later and at the session close, and the average signed future move in points.
"""
import sys
import numpy as np
import pandas as pd

df = pd.read_csv(sys.argv[1] if len(sys.argv) > 1 else "D:/NiftyScanner/backtest_data_local/crude_minute/CRUDEOIL27JANFUT.csv.gz",
                 parse_dates=["date"]).sort_values("date")
df = df[df.date >= "2026-10-01"].set_index("date")
b15 = df.resample("15min", label="right", closed="right").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
b15["ema9"] = b15.close.ewm(span=9, adjust=False).mean()
b15["ema21"] = b15.close.ewm(span=21, adjust=False).mean()
b15["ema50"] = b15.close.ewm(span=50, adjust=False).mean()
d = b15.close.diff()
rs = d.where(d > 0, 0).rolling(14).mean() / (-d.where(d < 0, 0)).rolling(14).mean().replace(0, np.nan)
b15["rsi"] = (100 - 100 / (1 + rs)).fillna(50)

SCANS = ["10:00", "17:30", "19:30", "21:00", "22:30"]
rows = []
for day, g in df.groupby(df.index.date):
    if len(g) < 300:
        continue
    vol = g.volume.clip(lower=0)
    tp = (g.high + g.low + g.close) / 3
    cvwap = (tp * vol).cumsum() / vol.cumsum().replace(0, np.nan)
    day_open = g.open.iloc[0]
    close = g.close.iloc[-1]
    for s in SCANS:
        t = pd.Timestamp(f"{day} {s}")
        upto = g[g.index < t]
        if len(upto) < 30:
            continue
        ltp = upto.close.iloc[-1]
        vwap = cvwap[upto.index[-1]]
        last = b15[b15.index <= t]
        if last.empty:
            continue
        L = last.iloc[-1]
        bull = bear = 0
        if ltp > vwap: bull += 25
        else: bear += 25
        if L.ema9 > L.ema21: bull += 20
        else: bear += 20
        if ltp > L.ema50: bull += 15
        else: bear += 15
        if L.rsi >= 55: bull += 15
        elif L.rsi <= 45: bear += 15
        if ltp >= day_open: bull += 10
        else: bear += 10
        if bull == bear:
            continue
        side = 1 if bull > bear else -1
        after = g[g.index <= t + pd.Timedelta(minutes=60)]
        p60 = after.close.iloc[-1]
        rows.append(dict(day=day, scan=s, side=side, gap=abs(bull - bear), m60=(p60 - ltp) * side, mclose=(close - ltp) * side))
r = pd.DataFrame(rows)
def show(x, label):
    print(f"{label:34} n={len(x):4} | right 60m {(x.m60 > 0).mean()*100:5.1f}%  avg {x.m60.mean():+6.1f} pts | right at close {(x.mclose > 0).mean()*100:5.1f}%  avg {x.mclose.mean():+6.1f} pts")
print(f"Days {r.day.nunique()} ({r.day.min()} .. {r.day.max()})")
show(r, "ALL signals")
for s in SCANS:
    show(r[r.scan == s], f"  scan {s}")
for g_ in (30, 50, 70):
    show(r[r.gap >= g_], f"  bull-bear gap >= {g_}")
show(r[r.side == 1], "  BULLISH only"); show(r[r.side == -1], "  BEARISH only")
r["mon"] = pd.to_datetime(r.day).dt.to_period("M")
for mo, x in r.groupby("mon"):
    show(x, f"  month {mo}")

print("\nBy scan time and month (right at close %, avg pts to close, n):")
piv = r.groupby(["scan", "mon"]).apply(lambda x: f"{(x.mclose > 0).mean()*100:4.0f}% {x.mclose.mean():+6.1f} n{len(x)}", include_groups=False).unstack()
print(piv.to_string())
