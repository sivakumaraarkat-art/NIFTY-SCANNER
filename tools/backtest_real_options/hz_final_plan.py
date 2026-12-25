"""The exact plan to be built: scans 14:30 + 15:00, 1 lot, no stop; 14:30 buys sold at 15:00 if below cost; everything else sold 15:20; unfilled buys cancelled 15:20."""
import numpy as np, hz_schedule as S
from dataclasses import replace
z, H, D, E = S.z, S.H, S.D, S.E; Q = 65; rng = np.random.default_rng(5)
import hz_real
_pick = hz_real.pick_live
def pick20(day, m, cfg, sigma):         # live 15:00 branch: premium 10-42, aims at 20
    chg = day.c[m] - day.o[0]; best = {}
    for (K, s), v in H.book(day.d).items():
        p, vol, oi = v[3][m], v[4][m], v[5][m]
        if v[6] > m or not 10 <= p <= 42 or vol < 5e5 or oi < 1e5: continue
        sc = 83 + (5 if abs(p - 20) <= 6 else 0) + (10 if vol >= 1e7 else 7 if vol >= 2e6 else 4) + (10 if oi >= 5e6 else 6 if oi >= 2e6 else 3 if oi >= 5e5 else 0) + (4 if (chg > 0) == (s == "CE") and chg else 0)
        k = (-max(50, min(99, sc)), -vol, -oi)
        if s not in best or k < best[s][0]: best[s] = (k, K, p)
    if not best: return None
    if len(best) == 1: s = next(iter(best))
    else:
        c, p = -best["CE"][0][0] + 5 * (chg > 0), -best["PE"][0][0] + 5 * (chg < 0); s = "CE" if c > p else "PE" if p > c else ("CE" if chg > 0 else "PE")
    return s, best[s][1], best[s][2]
def plan(band15="12-55", late=2, slip=.01, second=345, check=True, recheck15=False, exitm=365):
    out = []; un = 0
    z.pick = lambda d, m, c, s: pick20(d, m, c, s) if (m >= 344 and band15 == "10-42") else _pick(d, m, c, s)
    f = z.run(D, E, replace(z.NIFTY_LIVE, scans=("14:29", S.lab(second - 1)), sl_frac=1.0, slip=slip))
    for r in f[f.filled].itertuples():
        fm = int(r.fill_m)
        if fm >= exitm: un += 1; continue
        o, h, l, c = H.book(r.day)[r.K, r.side][:4]; first = r.scan < 330; m = exitm
        if check and (first or recheck15):
            a = max(345, fm + (5 if not first else 0))
            if a < exitm and c[a] < r.fill: m = a
        x = o[min(m + late, 374)] * (1 - slip); out.append((r.day, first, (x - r.fill) * Q - z.charges(r.fill, x, Q, False)))
    return out, un
def show(n, a, full=False):
    v = np.array([x[2] for x in a[0]]); y = np.array([x[0].year for x in a[0]]); fst = np.array([x[1] for x in a[0]])
    print(f"{n:44} {len(v)}t {v.sum():+8,.0f} PF {v[v>0].sum()/-v[v<=0].sum():.2f} | 21-24 {v[y<2025].sum():+7,.0f} 25-26 {v[y>2024].sum():+7,.0f} | first {v[fst].sum():+7,.0f} second {v[~fst].sum():+7,.0f}", "".join(f" {k}:{v[y==k].sum():+,.0f}" for k in range(2022, 2027)))
    if full:
        d = {}; [d.__setitem__(x[0], d.get(x[0], 0) + x[2]) for x in a[0]]; b = np.array(list(d.values())); w = b[rng.integers(0, len(b), (4000, len(b)))].sum(1); cs = np.cumsum(b)
        print(f"     luck {np.percentile(w,2.5):+,.0f}..{np.percentile(w,97.5):+,.0f}, chance<=0 {np.mean(w<=0):.0%}, worst day {b.min():+,.0f}, worst drop {(cs-np.maximum.accumulate(cs)).min():+,.0f}, win {100*(v>0).mean():.0f}%, without best 5 days {b.sum()-np.sort(b)[-5:].sum():+,.0f}")
if __name__ == "__main__":
    show("PLAN 14:30+15:00 band 12-55, sold 1-2 min late", plan(), True); show("15:00 scan with live 10-42 band", plan("10-42"), True)
    show("PLAN, 15:00 buys also checked after 5 min", plan(recheck15=True)); show("PLAN, no 15:00 check", plan(check=False))
    show("14:30+14:55 same rules", plan(second=340)); [show(f"PLAN sold {k} min late", plan(late=k)) for k in (0, 1, 4)]
    [show(f"PLAN, {s:.0%} worse fills", plan(slip=s)) for s in (.02, .03, .05)]
    def late(mode):      # a 14:30 buy still unfilled at 15:00: keep waiting (no 15:00 check later), or cancel it; the same contract is not ordered twice
        A = {}
        for scan in ("14:29", "14:59"):
            z.pick = lambda d, m, c, s: pick20(d, m, c, s) if m >= 344 else _pick(d, m, c, s)
            A[scan] = z.run(D, E, replace(z.NIFTY_LIVE, scans=(scan,), sl_frac=1.0))
        first = {(r.day, r.side, r.K): (r.filled, r.fill_m) for r in A["14:29"].itertuples()}; out = []
        for scan, f in A.items():
            for r in f[f.filled].itertuples():
                fm = int(r.fill_m); F1 = scan == "14:29"
                if fm >= 365 or (F1 and mode != "keep" and fm >= 345): continue
                if not F1 and (r.day, r.side, r.K) in first:
                    a, b = first[r.day, r.side, r.K]
                    if mode != "cancel, may reorder" or (a and b < 345): continue
                o, h, l, c = H.book(r.day)[r.K, r.side][:4]; m = 345 if F1 and fm < 345 and c[345] < r.fill else 365
                x = o[m + 1] * .99; out.append((r.day, F1, (x - r.fill) * Q - z.charges(r.fill, x, Q, False)))
        return out, 0
    for m in ("keep", "cancel", "cancel, may reorder"): show("unfilled at 15:00: " + m, late(m), True)
