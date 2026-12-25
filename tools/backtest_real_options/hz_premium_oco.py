"""Premium ranges x stop/target GTT, 2 lots, live timing (14:30 + 15:00, 15:00 check, 15:20 sale). Best chosen on 2021-24, judged on 2025-26."""
import io, contextlib, numpy as np
from dataclasses import replace
with contextlib.redirect_stdout(io.StringIO()): import hz_oco as O
W, H, z, E, D = O.W, O.H, O.z, O.W.E, O.W.D; rng = np.random.default_rng(8); FUNDS = 7938
def ent(b1, b2):
    A = []; seen = set()
    for scan, (lo, hi, aim) in (("14:29", b1), ("14:59", b2)):
        z.pick = W.near(lo, hi, aim)
        for r in z.run(D, E, replace(z.NIFTY_LIVE, scans=(scan,), sl_frac=1.0, band=(1., 400.))).itertuples():
            k = (r.day, r.side, r.K)
            if k in seen: continue
            seen.add(k)
            if r.filled and int(r.fill_m) < 365: A.append((r.day, r.side, r.K, scan == "14:29", int(r.fill_m), float(r.fill)))
    return A
P = {"live 12-55 / 10-42": W.A, "yours 15-20 / 8-10": ent((15, 20, 17.5), (8, 10, 9)), "10-20 / 8-15": ent((10, 20, 15), (8, 15, 11)), "20-40 / 15-30": ent((20, 40, 30), (15, 30, 22)),
     "25-65 aim 40 both": ent((25, 65, 40),) if 0 else ent((25, 65, 40), (25, 65, 40)), "30-80 aim 50 both": ent((30, 80, 50), (30, 80, 50))}
R = {}
for n, A in P.items():
    day = {}
    for t in A: day[t[0]] = day.get(t[0], 0) + t[5] * 130 * 1.05
    c = np.array(list(day.values())); print(f"\n{n}: {len(A)} trades, buy cost per trade {np.mean([t[5]*130 for t in A]):,.0f}, both trades fit in Rs{FUNDS:,} on {100*np.mean(c<=FUNDS):.0f}% of days")
    for sl in (0, .4, .5, .6):
        for tp in (2, 3, 5, 0):
            v = np.array([O.sale(t, sl, tp) for t in A]); s = W.st(A, v); R[n, sl, tp] = s
            if (sl, tp) in ((0, 0), (0, 2), (.5, 2), (.5, 3), (.5, 5), (.5, 0), (.6, 5)):
                g = s["g"]; w = g[rng.integers(0, len(g), (2000, len(g)))].sum(1)
                print(f"  stop {sl:.0%} target {tp or '-'}x  win {s['win']:2.0f}% net {s['net']:+9,.0f} PF {s['pf']:.2f} 21-24 {s['a']:+8,.0f} 25-26 {s['b']:+8,.0f} w/o best5 {s['x5']:+8,.0f} worst day {s['worst']:+7,.0f} chance<=0 {np.mean(w<=0):.0%}")
print("\nbest 6 on 2021-24 -> 2025-26"); 
for k, s in sorted(R.items(), key=lambda q: -q[1]["a"])[:6]: print(k, f"{s['a']:+,.0f} -> {s['b']:+,.0f}, win {s['win']:.0f}%, worst day {s['worst']:+,.0f}")
A = P["25-65 aim 40 both"]
for n, k in (("stop fills 10% worse", dict(ex=.1)), ("GTT 4 min late", dict(lag=4))): v = np.array([O.sale(t, .5, 5, **k) for t in A]); print("aim 40, 50%/5x,", n, f"{v.sum():+,.0f}")
