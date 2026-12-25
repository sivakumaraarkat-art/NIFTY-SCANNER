"""Can NIFTY Hero-Zero be improved? Every rule is ranked on Dec-2021..2024 and then judged once on 2025-2026 (real prices)."""
import itertools, sys
import numpy as np, fy, hz_real as H
from dataclasses import replace
z = H.z; N = H.N
D = H.index_days(); E = [d for d in sorted(D) if fy.book(H.U, str(d), False) and len(H.book(d)) > 10]
A, B = [d for d in E if d.year < 2025], [d for d in E if d.year >= 2025]
z.path_prices = H.path; F = {}
def pick(day, m, cfg, sigma):
    o, c = day.o[0], day.c; chg = c[m] - o; mv = abs(chg) / o * 100
    if mv < F.get("move", 0): return None
    if F.get("side") == "live": r = H.pick_live(day, m, cfg, sigma); return r
    s = "CE" if chg > 0 else "PE"
    if F["side"] == "against": s = "PE" if s == "CE" else "CE"
    if F["side"] == "mom30": s = "CE" if c[m] > c[m - 30] else "PE"
    if F["side"] == "agree30" and (c[m] > c[m - 30]) != (chg > 0): return None
    if F["side"] == "break60":
        hi, lo = day.h[m - 60:m].max(), day.l[m - 60:m].min(); s = "CE" if c[m] >= hi else "PE" if c[m] <= lo else None
        if not s: return None
    q = [(abs(v[3][m] - 25), K, v[3][m]) for (K, t), v in H.book(day.d).items() if t == s and v[6] <= m and cfg.band[0] <= v[3][m] <= cfg.band[1] and v[4][m] >= 5e5 and v[5][m] >= 1e5]
    return (s, min(q)[1], min(q)[2]) if q else None
z.pick = pick
def run(days, side, move, scans, stop, tgt, tx, band):
    F.clear(); F.update(side=side, move=move)
    df = z.run(D, days, replace(z.NIFTY_LIVE, scans=scans, sl_frac=stop, target_x=tgt, time_exit=tx, band=band)); f = df[df.filled] if len(df) else df
    if len(f) < 15: return None
    w, l = f.pnl[f.pnl > 0].sum(), -f.pnl[f.pnl <= 0].sum(); return len(f), round(f.pnl.sum()), round(w / l, 2), f
G = list(itertools.product(["live", "with", "against", "mom30", "agree30", "break60"], [0, .3, .6], [("14:29", "14:54"), ("14:29",), ("14:54",)], [1., .5], [2., 3., 1e6], ["", "15:20"], [(12., 55.), (12., 30.), (30., 55.)]))
def job(g): r = run(A, *g); return g, r and r[:3], (lambda x: x and x[:3])(run(B, *g))
if __name__ == "__main__":
    from multiprocessing import Pool
    with Pool(6) as p: R = [x for x in p.imap_unordered(job, G, chunksize=9) if x[1] and x[2]]
    live = next(x for x in R if x[0] == ("live", 0, ("14:29", "14:54"), 1., 2., "", (12., 55.))); print("LIVE", live[1], live[2]); print(len(R), "rule sets")
    R.sort(key=lambda x: -x[1][1]); print("best 12 on 2021-24 -> 2025-26")
    for x in R[:12]: print(x[0], x[1], "->", x[2])
    t = R[:50]; print("top 50: profitable later", sum(x[2][1] > 0 for x in t), "median later", int(np.median([x[2][1] for x in t])), "| all sets: profitable first", sum(x[1][1] > 0 for x in R), "later", sum(x[2][1] > 0 for x in R), "both", sum(x[1][1] > 0 and x[2][1] > 0 for x in R))
    print("rank correlation first vs later", round(np.corrcoef(np.argsort(np.argsort([x[1][1] for x in R])), np.argsort(np.argsort([x[2][1] for x in R])))[0, 1], 2))
    for i, n in enumerate(("side", "move", "scan", "stop", "target", "time exit", "band")):
        print(n, {str(v): (int(np.median([x[1][1] for x in R if x[0][i] == v])), int(np.median([x[2][1] for x in R if x[0][i] == v]))) for v in dict.fromkeys(g[i] for g in G)})
