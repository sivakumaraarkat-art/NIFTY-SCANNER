"""Can the live NIFTY Hero-Zero plan (25-Dec-2026) win more often without losing its profit? No stop loss anywhere.
Exits, option choice and entry filters; filters are chosen on Dec-2021..2024 and judged on 2025-26. 1 lot, 1% worse fills, sold 1 min late."""
import sys, numpy as np
from dataclasses import replace
import hz_final_plan as F
z, H, D, E, Q = F.z, F.H, F.D, F.E, F.Q; rng = np.random.default_rng(7)
def near(lo, hi, aim):                 # side = day's direction, liquid option whose price is nearest to aim
    def p(day, m, cfg, sg):
        s = "CE" if day.c[m] > day.o[0] else "PE"
        q = [(abs(v[3][m] - aim), K, v[3][m]) for (K, t), v in H.book(day.d).items() if t == s and v[6] <= m and lo <= v[3][m] <= hi and v[4][m] >= 5e5 and v[5][m] >= 1e5]
        return (s, min(q)[1], min(q)[2]) if q else None
    return p
def entries(picker=None):
    A = []; seen = set()
    for scan in ("14:29", "14:59"):
        z.pick = picker or (lambda d, m, c, s: F.pick20(d, m, c, s) if m >= 344 else F._pick(d, m, c, s))
        band = (12., 55.) if picker is None else (1., 400.)
        for r in z.run(D, E, replace(z.NIFTY_LIVE, scans=(scan,), sl_frac=1.0, band=band)).itertuples():
            k = (r.day, r.side, r.K)
            if k in seen: continue
            seen.add(k)
            if r.filled and int(r.fill_m) < 365: A.append((r.day, r.side, r.K, scan == "14:29", int(r.fill_m), float(r.fill)))
    return A
def sale(t, check=1.0, tp=None, end=365, slip=.01):
    d, s, K, first, fm, b = t; o, h, l, c = H.book(d)[K, s][:4]; e = end
    if check and first and fm < 345 and c[345] < check * b: e = 345
    if tp:                             # a resting sell order at tp x the buy price, from the minute after the fill; 1 tick must trade through
        for m in range(fm + 1, e + 1):
            if h[m] > tp * b: x = max(tp * b, o[m]); return (x - b) * Q - z.charges(b, x, Q, False)
    x = o[e + 1] * (1 - slip); return (x - b) * Q - z.charges(b, x, Q, False)
def st(A, v):
    v = np.asarray(v, float); d = {}
    for a, x in zip(A, v): d[a[0]] = d.get(a[0], 0) + x
    g = np.array(list(d.values())); early = np.array([a[0].year < 2025 for a in A])
    w = lambda q: 100 * (v[q] > 0).mean() if q.any() else 0
    return dict(n=len(v), net=v.sum(), pf=v[v > 0].sum() / max(-v[v <= 0].sum(), 1), win=100 * (v > 0).mean(), day=100 * (g > 0).mean(), a=v[early].sum(), b=v[~early].sum(), wa=w(early), wb=w(~early), aw=v[v > 0].mean(), al=v[v <= 0].mean(), x5=v.sum() - np.sort(g)[-5:].sum(), worst=g.min(), g=g)
def show(n, A, v):
    s = st(A, v); print(f"{n:38} {s['n']:3}t win {s['win']:2.0f}% net {s['net']:+8,.0f} PF {s['pf']:.2f} avg win {s['aw']:+6,.0f} loss {s['al']:+6,.0f} | 21-24 {s['a']:+7,.0f} ({s['wa']:.0f}%) 25-26 {s['b']:+7,.0f} ({s['wb']:.0f}%) | w/o best5 {s['x5']:+7,.0f} worst day {s['worst']:+6,.0f}", flush=True); return s
A = entries(); base = np.array([sale(t) for t in A]); show("LIVE PLAN", A, base)
print("--- profit target (rest as live)")
for tp in (1.15, 1.25, 1.35, 1.5, 1.75, 2, 2.5, 3, 4, 5): show(f"sell all at {tp}x", A, [sale(t, tp=tp) for t in A])
print("--- 15:00 check level / final time")
for c in (0, .5, .8, .9, 1.1, 1.25): show(f"15:00: sell if below {c}x buy", A, [sale(t, check=c) for t in A])
for e in (350, 355, 360, 370): show(f"final sale 15:{e-345:02d}", A, [sale(t, end=e) for t in A])
print("--- option choice: day's direction, price nearest to")
for lo, hi, aim in ((5, 15, 10), (10, 30, 18), (12, 55, 25), (20, 60, 35), (30, 80, 50), (45, 120, 75), (70, 170, 110)):
    B = entries(near(lo, hi, aim)); show(f"aim Rs{aim} ({lo}-{hi})", B, [sale(t) for t in B])
print("--- entry filters")
def feats(t):
    d, s, K, first, fm, b = t; y = D[d]; m = 344 if not first else 314; c, o = y.c, y.o; g = 1 if s == "CE" else -1; p = c[m] / 100; bk = H.book(d)[K, s]
    r = {"day move %": g * (c[m] - o[0]) / p, "last 15m %": g * (c[m] - c[m - 15]) / p, "last 30m %": g * (c[m] - c[m - 30]) / p, "last 60m %": g * (c[m] - c[m - 60]) / p,
         "distance %": g * (K - c[m]) / p, "premium": bk[3][m], "option 15m x": bk[3][m] / max(bk[3][m - 15], .05), "day range %": (y.h[:m + 1].max() - y.l[:m + 1].min()) / p,
         "60m range %": (y.h[m - 60:m + 1].max() - y.l[m - 60:m + 1].min()) / p, "wait minutes": fm - m}
    hi, lo = y.h[:m + 1].max(), y.l[:m + 1].min(); r["place in day range"] = (c[m] - lo) / max(hi - lo, 1) if g > 0 else (hi - c[m]) / max(hi - lo, 1)
    v = getattr(y, "vix", None)
    if v is not None: r["VIX"] = float(np.ravel(v)[min(m, np.size(v) - 1)])
    return r
X = [feats(t) for t in A]; early = np.array([t[0].year < 2025 for t in A]); R = []
for k in X[0]:
    x = np.array([q[k] for q in X], float)
    for q in (20, 33, 50, 67, 80):
        c = np.nanpercentile(x[early], q)
        for op, M in ((">=", x >= c), ("<=", x <= c)):
            if (M & early).sum() < 50 or (M & ~early).sum() < 30: continue
            R.append((f"{k} {op} {c:.2f}", M))
S = [(n, st([a for a, k in zip(A, M) if k], base[M]), M) for n, M in R]; L = st(A, base)
print(len(S), "filters. Best 10 by PF on 2021-24 (then what happened in 2025-26):")
pf = lambda v: v[v > 0].sum() / max(-v[v <= 0].sum(), 1)
for n, s, M in sorted(S, key=lambda q: -pf(base[q[2] & early]))[:10]: show(n, [a for a, k in zip(A, M) if k], base[M])
print("Best 6 by win rate on 2021-24:")
for n, s, M in sorted(S, key=lambda q: -q[1]["wa"])[:6]: show(n, [a for a, k in zip(A, M) if k], base[M])
ea = np.array([pf(base[M & early]) for _, _, M in S]); la = np.array([pf(base[M & ~early]) for _, _, M in S]); rk = lambda v: np.argsort(np.argsort(v))
wa = np.array([s["wa"] for _, s, _ in S]); wb = np.array([s["wb"] for _, s, _ in S])
print(f"does a good filter stay good? rank correlation PF {np.corrcoef(rk(ea), rk(la))[0,1]:+.2f}, win rate {np.corrcoef(rk(wa), rk(wb))[0,1]:+.2f}")
print("more profit AND higher win% than live in both periods:", [n for n, s, M in S if s["a"] > L["a"] and s["b"] > L["b"] and s["wa"] > L["wa"] and s["wb"] > L["wb"]])
