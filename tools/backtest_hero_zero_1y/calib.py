import glob, math, sys
import pandas as pd, numpy as np
sys.path.insert(0, "../backtest_intraday_1y")
from sim_intraday import bs
D = "D:/NiftyScanner/backtest_data_local/intraday_1y/minute/"
def load(s):
    df = pd.concat([pd.read_csv(p) for p in glob.glob(D + s + "_*.csv.gz")]); df["date"] = pd.to_datetime(df["date"]); return df.set_index("date").sort_index()
vix = load("INDIA_VIX"); idx = {"NIFTY": load("NIFTY_50"), "SENSEX": load("SENSEX")}
def iv(price, S, K, mins, opt):
    lo, hi = 0.01, 5.0
    for _ in range(80):
        m = (lo + hi) / 2
        if bs(S, K, mins / 1440.0, m, opt) > price: hi = m
        else: lo = m
    return m
pts = [("NIFTY","2026-12-15 14:30",25943.55,25950,"PE",20.4),("NIFTY","2026-12-15 14:55",25927.5,25950,"PE",24.75),
       ("SENSEX","2026-12-17 14:00",83428.64,83700,"CE",10.55),("SENSEX","2026-12-17 14:30",83622.62,83800,"CE",12.05),
       ("SENSEX","2026-12-17 14:57",83503.29,83600,"CE",12.8)]
for sym, ts, S, K, o, p in pts:
    t = pd.Timestamp(ts); mins = (pd.Timestamp(ts[:10] + " 15:30") - t).total_seconds() / 60
    v = vix.loc[t, "close"]; s = idx[sym].loc[t, "close"]
    i = iv(p, S, K, mins, o)
    print(f"{sym} {ts} spot {S} (candle {s}) K {K}{o} ltp {p} mins {mins:.0f} IV(cal) {i*100:.1f}% VIX {v:.2f} ratio {i*100/v:.2f}")
# NIFTY 15-Dec path after 14:55
d = idx["NIFTY"].loc["2026-12-15 14:50":"2026-12-15 15:29"]
print(d[["high","low","close"]].describe().loc[["min","max"]]); print("close 15:29", d.close.iloc[-1])
d = idx["SENSEX"].loc["2026-12-17 14:25":"2026-12-17 15:29"]; print("SENSEX 17 Dec hi/lo", d.high.max(), d.low.min(), "close", d.close.iloc[-1])
