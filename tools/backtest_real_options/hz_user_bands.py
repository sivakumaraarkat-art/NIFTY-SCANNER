"""User's premium ranges: 15-20 at 14:30 and 8-10 at 13:00 (or 15:00). 1 lot, no stop, live selling rule."""
import io, contextlib, numpy as np
from dataclasses import replace
with contextlib.redirect_stdout(io.StringIO()): import hz_winrate as W
z, D, E, H, Q = W.z, W.D, W.E, W.H, W.Q; rng = np.random.default_rng(4)
def ent(scan, lo, hi, slip=.01, skip=()):
    z.pick = W.near(lo, hi, (lo + hi) / 2); m = scan - 1; A = []; seen = set(skip); alerts = 0
    for r in z.run(D, E, replace(z.NIFTY_LIVE, scans=(f"{(m+555)//60}:{(m+555)%60:02d}",), sl_frac=1.0, band=(1., 400.), slip=slip)).itertuples():
        alerts += 1
        if (r.day, r.side, r.K) in seen: continue
        if r.filled and int(r.fill_m) < 365: A.append((r.day, r.side, r.K, scan < 345, int(r.fill_m), float(r.fill)))
    return A, alerts
def cover(scan, lo, hi):
    ok = edge = 0; m = scan - 1
    for d in E:
        y = D[d]; s = "CE" if y.c[m] > y.o[0] else "PE"; p = [v[3][m] for (K, t), v in H.book(d).items() if t == s and v[6] <= m]
        ok += any(lo <= x <= hi for x in p); edge += bool(p) and min(p) > hi
    print(f"   data: {len(E)} expiries, an option in {lo}-{hi} on {ok}; saved data stops above the range on {edge}")
def rep(n, A, sl=.01, **k):
    v = np.array([W.sale(t, slip=sl, **k) for t in A]); W.show(n, A, v); g = {}
    for a, x in zip(A, v): g[a[0]] = g.get(a[0], 0) + x
    b = np.array(list(g.values())); y = np.array([d.year for d in g]); w = b[rng.integers(0, len(b), (4000, len(b)))].sum(1); c = np.array([t[5] * Q for t in A])
    print("     " + " ".join(f"{q}:{b[y==q].sum():+,.0f}" for q in range(2022, 2027)), f"| chance<=0 {np.mean(w<=0):.0%} | cost/trade {c.mean():,.0f} | per Rs100 {100*v.sum()/c.sum():+.1f}")
rep("LIVE", W.A)
S = {}
for n, sc, lo, hi in (("14:30, 15-20", 315, 15, 20), ("13:00, 8-10", 225, 8, 10), ("15:00, 8-10", 345, 8, 10)):
    A, al = ent(sc, lo, hi); S[n] = A; rep(n, A); print(f"   alerts {al}, bought {len(A)}"); cover(sc, lo, hi)
key = {t[:3] for t in S["14:30, 15-20"]}
rep("BOTH 14:30 (15-20) + 13:00 (8-10)", S["14:30, 15-20"] + S["13:00, 8-10"])
rep("BOTH 14:30 (15-20) + 15:00 (8-10)", S["14:30, 15-20"] + [t for t in S["15:00, 8-10"] if t[:3] not in key])
print("--- 13:00 with other selling"); A = S["13:00, 8-10"]
for n, k in (("no 15:00 check, sell 15:20", dict(check=0)), ("sell all 14:00", dict(end=285, check=0)), ("sell all 14:30", dict(end=315, check=0)), ("sell all 15:00", dict(end=345, check=0)), ("target 2x", dict(tp=2)), ("target 3x", dict(tp=3))): W.show(n, [t for t in A if t[4] < k.get("end", 365)], [W.sale(t, **k) for t in A if t[4] < k.get("end", 365)])
print("--- nearby ranges / worse prices")
for sc, L in ((315, ((10, 15), (15, 25), (20, 30), (25, 40))), (225, ((5, 8), (10, 15), (15, 25), (25, 40), (40, 65))), (345, ((5, 8), (10, 15), (15, 25), (25, 40)))):
    for lo, hi in L: a, _ = ent(sc, lo, hi); W.show(f"{(sc+555)//60}:{(sc+555)%60:02d}, {lo}-{hi}", a, [W.sale(t) for t in a])
for n, sc, lo, hi in (("14:30, 15-20", 315, 15, 20), ("13:00, 8-10", 225, 8, 10), ("15:00, 8-10", 345, 8, 10)):
    for sl in (.03, .05): a, _ = ent(sc, lo, hi, sl); v = np.array([W.sale(t, slip=sl) for t in a]); print(f"{n} at {sl:.0%} worse prices {v.sum():+,.0f} win {100*(v>0).mean():.0f}%", end=" | ")
