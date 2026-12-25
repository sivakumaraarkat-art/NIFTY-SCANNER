"""Live intraday stock-option rules on REAL option prices: python intra_real.py  (after intra_download.py)
Entry = first real trade in the minute after the signal (waits up to 3 minutes); stop is checked before target in the same minute."""
import sys, pickle
from pathlib import Path
import numpy as np, pandas as pd
import fy, btst_download as B
sys.path.insert(0, "../backtest_intraday_1y")
from sim_intraday import charges
PK = fy.OUT / "intra_picks.pkl"

def load(refresh=False):
    if PK.exists() and not refresh: return pickle.load(open(PK, "rb"))
    df = pd.read_csv(fy.OUT / "intra_trades.csv").dropna(subset=["ltp"]); ex = B.expiry_list("NSE:RELIANCE-EQ", False); out, why = [], {}
    for r in df.itertuples(index=False):
        x = B.resolve(r, ex, False, 1)
        if isinstance(x, str): why[x] = why.get(x, 0) + 1; continue
        b = fy.bars(x[0], r.day, r.day, False)
        if not b: why["no candles"] = why.get("no candles", 0) + 1; continue
        a = np.array([[(v[0] + 19800) % 86400 // 60 - 555, *v[1:5], v[6] if len(v) > 6 else 0, v[5]] for v in b], float)
        out.append(dict(r._asdict(), con=x[0], K=x[1], spot=x[2], exp=x[3], bars=a, rdte=(pd.Timestamp(x[3]) - pd.Timestamp(r.day)).days))
    print("kept", len(out), "of", len(df), why); pickle.dump(out, open(PK, "wb")); return out

def trade(p, stop=1.0, tgt=1.0, tstop=90, gain=3.0, slip=.005, delay=1, flat=370, be=0, tpct=None, spct=None, rs=5000):
    """net rupees for one pick, or None if it could not be bought; every trade risks about the same rupees (rs), as the live sizing does"""
    a = p["bars"]; i = np.searchsorted(a[:, 0], p["m"] + delay)
    if i >= len(a) or a[i, 0] > p["m"] + delay + 3 or a[i, 1] < 3.5: return None
    e = a[i, 1]; r = (p["entry"] - p["sl"]) / p["entry"]; s = spct or min(r * stop, .95); t = tpct or max(r * 2.35, .24) * tgt
    sl, tg = e * (1 - s), e * (1 + t); q = rs / (e * s); done = tstop <= 0; out = None
    for k in range(i, len(a)):
        m, o, h, l, c = a[k, :5]
        if m > flat: break
        if k > i and o <= sl: out = o, "SL"; break
        if l <= sl: out = sl, "SL" if sl < e else "BE"; break
        if h >= tg: out = tg, "T2"; break
        if be and h >= e * (1 + be): sl = max(sl, e)
        if not done and m >= p["m"] + tstop + 1:
            done = True
            if (c / e - 1) * 100 < gain: out = c, "TIME"; break
        last = c
    if out is None: out = last, "EOD"
    b, x = e * (1 + slip), out[0] * (1 - slip)
    return (x - b) * q - charges(b, x, q), out[1], (out[0] / e - 1) * 100, m, e

def stat(n, rows):
    v = np.array([r[1] for r in rows]); d = np.array([r[0] for r in rows])
    if len(v) == 0: return print(n, "none")
    y = {k: round(v[(d >= f"{k}-12-01") & (d < f"{k+1}-12-01")].sum() / 1000) for k in range(2021, 2026)}
    y[2025] = round(v[d >= "2025-12-01"].sum() / 1000); w, l = v[v > 0].sum(), -v[v < 0].sum(); eq = pd.Series(v).groupby(d).sum().cumsum()
    g = pd.Series(v).groupby(d).sum().values; bs = np.random.default_rng(1).choice(g, (2000, len(g))).sum(1)
    print(f"{n:42} n {len(v):5} win {np.mean(v>0)*100:4.1f}% net {v.sum()/1000:+8.1f}k avg {v.mean():+6.0f} PF {w/l:.2f} DD {(eq-eq.cummax()).min()/1000:7.0f}k yrs {list(y.values())} P(<=0) {np.mean(bs<=0)*100:.0f}%", flush=True)

def run(P, f=lambda p: True, **k):
    return [(p["day"], z[0], z[1], p) for p in P if f(p) for z in [trade(p, **k)] if z]
if __name__ == "__main__":
    P = load("--refresh" in sys.argv)
    base = run(P); stat("LIVE rules, 0.5% per fill", base)
    print("exits", pd.Series([r[2] for r in base]).value_counts(normalize=True).round(3).to_dict())
    m = np.array([(p["net"], z[0]) for p in P for z in [trade(p)] if z]); print("model vs real corr", round(np.corrcoef(m.T)[0, 1], 2), "same sign", round(np.mean((m[:, 0] > 0) == (m[:, 1] > 0)), 2))
    for s in (0, .0025, .0075, .01): stat(f"  cost {s*100}% per fill", run(P, slip=s))
    print("-- by group (live rules, 0.5%)")
    for n, f in (("CE", lambda p: p["side"] == "CE"), ("PE", lambda p: p["side"] == "PE"), *((f"{a}-{b} days to expiry", lambda p, a=a, b=b: a <= p["rdte"] <= b) for a, b in ((1, 3), (4, 7), (8, 14), (15, 21), (22, 40))),
                 *((f"scan {(555+m)//60}:{(555+m)%60:02d}", lambda p, m=m: p["m"] == m) for m in (65, 95, 125, 155, 185, 215)),
                 *((f"stock move {a}-{b}%", lambda p, a=a, b=b: a <= abs(p["pct"]) < b) for a, b in ((3, 4), (4, 5), (5, 7), (7, 99))),
                 ("with NIFTY trend", lambda p: (p["regime"], p["side"]) in (("BULLISH", "CE"), ("BEARISH", "PE"))), ("NIFTY flat", lambda p: p["regime"] == "NEUTRAL"), ("against NIFTY", lambda p: (p["regime"], p["side"]) in (("BULLISH", "PE"), ("BEARISH", "CE")))): stat(n, [r for r in base if f(r[3])])
    print("-- other exits, all trades")
    for n, k in (("stop x1.5", dict(stop=1.5)), ("stop x2", dict(stop=2)), ("stop x3", dict(stop=3)), ("stop x2, same target", dict(stop=2, tgt=1.0)), ("no time stop", dict(tstop=0)), ("time stop 45m", dict(tstop=45)), ("target x0.6 (about T1)", dict(tgt=.58)), ("target x1.5", dict(tgt=1.5)), ("target x3", dict(tgt=3)), ("stop x2 target x2 no time stop", dict(stop=2, tgt=2, tstop=0)), ("breakeven at +15%", dict(be=.15)), ("hold to 15:25, stop 50%", dict(spct=.5, tpct=9, tstop=0)), ("buy 2 min later", dict(delay=3)), ("buy 5 min later", dict(delay=6))): stat(n, run(P, **k))
