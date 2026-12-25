"""NIFTY Hero-Zero: how to sell. Same 365 real-price buys for every exit rule; chosen on 2021-24, judged on 2025-26. No stop loss unless named."""
import numpy as np, pandas as pd, fy, hz_real as H
from datetime import date
z = H.z; D = H.index_days(); SL = .01; Q = 130
T = pd.read_csv(fy.OUT / "trades_hz_nifty_real.csv"); T = T[T.filled.astype(str) == "True"].reset_index(drop=True)
P = []
for r in T.itertuples():
    d = date.fromisoformat(r.day); o, h, l, c = (np.nan_to_num(np.asarray(x, float)) for x in H.book(d)[r.K, r.side][:4]); dy = D[d]
    P.append((int(r.fill_m), float(r.fill), o, h, l, c, dy.c, 1 if r.side == "CE" else -1))
M = lambda s: int(s[:2]) * 60 + int(s[3:]) - 555
def settle(i): r = T.iloc[i]; return z.settlement(P[i][6], r.K, r.side)
def fixed(t):
    def f(i): fm, b, o, h, l, c = P[i][:6]; m = max(M(t), fm + 1); return [(1, c[m] if m < 375 else c[374], m)]
    return f
def trail(start, back, t="15:20", lag=1, part=0., pt=2.):
    """after the price has been start x the buy, sell once it falls `back` from its high; optional part sold at pt x; rest at t"""
    def f(i):
        fm, b, o, h, l, c = P[i][:6]; e = max(M(t), fm + 1); pk = b; left = 1.; out = []
        for m in range(fm + lag, e + 1):
            if start and pk >= start * b and l[m] <= pk * (1 - back): out.append((left, min(o[m], pk * (1 - back)), m)); return out
            if part and left == 1. and h[m] >= pt * b: out.append((part, max(o[m], pt * b), m)); left = 1 - part
            pk = max(pk, h[m])
        return out + [(left, c[min(e, 374)], e)]
    return f
def fade(n, t="15:20", need=0.):
    """sell when NIFTY has moved against the trade over the last n minutes (checked each minute, only once price >= need x buy)"""
    def f(i):
        fm, b, o, h, l, c, ix, s = P[i]; e = max(M(t), fm + 1)
        for m in range(fm + n, e):
            if c[m] >= need * b and (ix[m] - ix[m - n]) * s < 0: return [(1, o[m + 1], m + 1)]
        return [(1, c[min(e, 374)], e)]
    return f
def recut(t1, x, t="15:20"):
    """at t1 sell if the option is below x times the buy, otherwise hold to t"""
    def f(i):
        fm, b, o, h, l, c = P[i][:6]; a = max(M(t1), fm + 1); return [(1, c[a], a)] if c[a] < x * b else [(1, c[max(M(t), fm + 1)], M(t))]
    return f
R = {"live: 2x or expiry": None}
for m in range(300 + 45, 374): R[f"sell {(m+555)//60}:{(m+555)%60:02d}"] = fixed(f"{(m+555)//60}:{(m+555)%60:02d}")
for s in (0, 1, 1.3, 1.5, 2, 3):
    for b in (.2, .3, .4, .5, .6):
        for t in ("15:20", "15:28"):
            if s: R[f"trail from {s}x, {b:.0%} off peak, else {t}"] = trail(s, b, t)
for p in (.5,):
    for x in (1.5, 2, 3, 4): R[f"half at {x}x, rest 15:20"] = trail(0, 0, part=p, pt=x); R[f"half at {x}x, rest trail 40%/15:20"] = trail(x, .4, part=p, pt=x)
for n in (3, 5, 10, 15):
    for q in (0, 1, 1.5, 2): R[f"NIFTY fades {n}m, price>={q}x"] = fade(n, need=q)
for t in ("15:00", "15:05", "15:10"):
    for x in (.3, .5, .8, 1): R[f"{t} drop if <{x}x, else 15:20"] = recut(t, x)
early = (T.day < "2025").values; res = {}
def pnl(name):
    if name.startswith("live"): return T.pnl.values
    v = []
    for i, (fm, b, *_ ) in enumerate(P):
        x = sum(w * p * (1 - SL) for w, p, _ in R[name](i)); v.append((x - b) * Q - z.charges(b, x, Q, False))
    return np.array(v)
for k in R: res[k] = pnl(k)
pf = lambda v: v[v > 0].sum() / max(-v[v <= 0].sum(), 1); rng = np.random.default_rng(2)
def line(k): v = res[k]; print(f"{k:42} all {v.sum():+9,.0f} PF {pf(v):.2f} win {100*(v>0).mean():2.0f}% | 21-24 {v[early].sum():+8,.0f} | 25-26 {v[~early].sum():+8,.0f} | without best 5 {v.sum()-np.sort(v)[-5:].sum():+8,.0f}")
if __name__ == "__main__":
    print(len(R), "exit rules,", len(T), "buys\n--- best 12 chosen on 2021-24"); o = sorted(R, key=lambda k: -res[k][early].sum())
    for k in o[:12]: line(k)
    print("--- reference"); [line(k) for k in ("live: 2x or expiry", "sell 15:00", "sell 15:05", "sell 15:10", "sell 15:15", "sell 15:20", "sell 15:25", "sell 15:28", "half at 2x, rest 15:20", "trail from 1.5x, 30% off peak, else 15:20")]
    fam = {"fixed time": "sell 1", "trailing": "trail", "half": "half", "NIFTY fades": "NIFTY", "drop losers": "15:"}
    print("--- family medians (21-24, 25-26), share profitable in both")
    for n, s in fam.items(): ks = [k for k in R if k.startswith(s)]; print(f"{n:12} {len(ks):3d} rules", *(f"{np.median([res[k][e].sum() for k in ks]):+,.0f}" for e in (early, ~early)), f"both {np.mean([res[k][early].sum()>0 and res[k][~early].sum()>0 for k in ks]):.0%}")
    print("rank correlation first vs later", round(pd.Series([res[k][early].sum() for k in R]).rank().corr(pd.Series([res[k][~early].sum() for k in R]).rank()), 2))
    days = pd.factorize(T.day)[0]; n = days.max() + 1; base = np.bincount(days, res["sell 15:20"], n); W = rng.integers(0, n, (4000, n))
    for k in ["sell 15:20", "sell 15:25", "sell 15:00"] + o[:3]:
        v = np.bincount(days, res[k], n); b = v[W].sum(1); dd = (v - base)[W].sum(1); print(f"{k:42} luck range {np.percentile(b,2.5):+,.0f}..{np.percentile(b,97.5):+,.0f}, chance<=0 {np.mean(b<=0):.0%} | vs 15:20 {np.percentile(dd,2.5):+,.0f}..{np.percentile(dd,97.5):+,.0f}")
    print("--- scans separately, 15:00 / 15:10 / 15:20 / 15:28"); 
    for nme, q in (("14:30", (T.scan < 330).values), ("14:55", (T.scan >= 330).values)): print(nme, [round(res[f"sell {t}"][q].sum()) for t in ("15:00", "15:10", "15:20", "15:28")])
    print("--- peak minute by year (share before 15:00 / 15:00-15:14 / 15:15+), capture at 15:20 vs perfect peak")
    pk = np.array([p[0] + 1 + int(np.argmax(p[3][p[0] + 1:375])) for p in P]); px = np.array([p[3][m] / p[1] for p, m in zip(P, pk)]); c20 = np.array([p[5][365] / p[1] for p in P])
    for y in sorted(T.day.str[:4].unique()): q = (T.day.str[:4] == y).values; print(y, q.sum(), f"{(pk[q]<345).mean():.0%} / {((pk[q]>=345)&(pk[q]<360)).mean():.0%} / {(pk[q]>=360).mean():.0%} | mean peak {px[q].mean():.2f}x, at 15:20 {c20[q].mean():.2f}x")
    b = np.argsort(c20)[-10:]; print("ten biggest at 15:20:", [(T.day[i], f"{c20[i]:.1f}x", f"peak {px[i]:.1f}x at {(pk[i]+555)//60}:{(pk[i]+555)%60:02d}") for i in b[::-1]])
