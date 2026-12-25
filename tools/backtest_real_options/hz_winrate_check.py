"""Stress test of the one lead from hz_winrate.py: aim at a dearer premium (about Rs50) instead of Rs25/20."""
import io, contextlib, numpy as np
from dataclasses import replace
with contextlib.redirect_stdout(io.StringIO()): import hz_winrate as W
z, D, E, H, Q = W.z, W.D, W.E, W.H, W.Q; rng = np.random.default_rng(3)
def ent(aim, lo, hi, slip=.01, sh=0):
    A = []; seen = set()
    for scan, f in ((314 + sh, True), (344 + sh, False)):
        z.pick = W.near(lo, hi, aim); lab = f"{(scan+555)//60}:{(scan+555)%60:02d}"
        for r in z.run(D, E, replace(z.NIFTY_LIVE, scans=(lab,), sl_frac=1.0, band=(1., 400.), slip=slip)).itertuples():
            k = (r.day, r.side, r.K)
            if k in seen: continue
            seen.add(k)
            if r.filled and int(r.fill_m) < 365: A.append((r.day, r.side, r.K, f, int(r.fill_m), float(r.fill)))
    return A
def byday(A, v): 
    d = {x: 0. for x in E}
    for a, x in zip(A, v): d[a[0]] += x
    return np.array([d[x] for x in E])
P = {"live Rs25/20": W.A, "aim 40 (25-65)": ent(40, 25, 65), "aim 50 (30-80)": ent(50, 30, 80), "aim 60 (35-95)": ent(60, 35, 95), "aim 75 (45-120)": ent(75, 45, 120)}
G = {}
for n, A in P.items():
    v = np.array([W.sale(t) for t in A]); s = W.show(n, A, v); g = G[n] = byday(A, v); y = np.array([d.year for d in E]); c = np.array([t[5] * Q for t in A])
    w = g[rng.integers(0, len(g), (4000, len(g)))].sum(1); cs = np.cumsum(g); run = m = 0
    for x in v: run = run + 1 if x <= 0 else 0; m = max(m, run)
    f1 = np.array([t[3] for t in A]); mid = lambda t: abs(t[2] - D[t[0]].c[314 if t[3] else 344])
    print(f"     years " + " ".join(f"{k}:{g[y==k].sum():+,.0f}" for k in range(2022, 2027)), f"| 14:30 {v[f1].sum():+,.0f} 15:00 {v[~f1].sum():+,.0f} | chance<=0 {np.mean(w<=0):.0%} | deepest drop {(cs-np.maximum.accumulate(cs)).min():+,.0f} | longest losing run {m} | cost/trade {c.mean():,.0f} | profit per Rs100 spent {100*v.sum()/c.sum():.2f}")
print("--- worse prices (buy and sell)")
for sl in (.02, .03, .05):
    for n, a in (("live", None), ("aim 50", (50, 30, 80)), ("aim 75", (75, 45, 120))):
        if a: A = ent(*a, slip=sl)
        else:
            z.pick = None; A = []
            seen = set()
            for scan in ("14:29", "14:59"):
                z.pick = lambda d, m, c, s: W.F.pick20(d, m, c, s) if m >= 344 else W.F._pick(d, m, c, s)
                for r in z.run(D, E, replace(z.NIFTY_LIVE, scans=(scan,), sl_frac=1.0, slip=sl)).itertuples():
                    k = (r.day, r.side, r.K)
                    if k in seen: continue
                    seen.add(k)
                    if r.filled and int(r.fill_m) < 365: A.append((r.day, r.side, r.K, scan == "14:29", int(r.fill_m), float(r.fill)))
        v = np.array([W.sale(t, slip=sl) for t in A]); print(f"{sl:.0%} worse, {n:7} net {v.sum():+8,.0f} win {100*(v>0).mean():.0f}%")
print("--- scan a minute or more earlier/later, aim 50")
for sh in (-5, -2, -1, 1, 2, 5): A = ent(50, 30, 80, sh=sh); v = np.array([W.sale(t) for t in A]); print(f"{sh:+d} min net {v.sum():+8,.0f} win {100*(v>0).mean():.0f}%", end=" | ")
print("\n--- final sale / check, aim 50"); A = P["aim 50 (30-80)"]
for n, k in (("15:10", dict(end=355)), ("15:15", dict(end=360)), ("15:25", dict(end=370)), ("no 15:00 check", dict(check=0)), ("target 1.5x", dict(tp=1.5)), ("target 2x", dict(tp=2)), ("target 3x", dict(tp=3))): v = np.array([W.sale(t, **k) for t in A]); print(f"{n}: {v.sum():+,.0f} win {100*(v>0).mean():.0f}%", end=" | ")
print(); 
for n in list(P)[1:]: d = G[n] - G["live Rs25/20"]; w = d[rng.integers(0, len(d), (4000, len(d)))].sum(1); print(f"{n} minus live {d.sum():+,.0f}, luck range {np.percentile(w,2.5):+,.0f}..{np.percentile(w,97.5):+,.0f}, chance not better {np.mean(w<=0):.0%}")
