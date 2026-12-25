"""Which scan time is best for NIFTY Hero-Zero? Real prices, live picks and buy trigger, two selling rules, no stop loss."""
import itertools, sys
import numpy as np, pandas as pd, fy, hz_real as H
from dataclasses import replace
from multiprocessing import Pool
z = H.z; D = H.index_days(); E = [d for d in sorted(D) if fy.book(H.U, str(d), False) and len(H.book(d)) > 10]
z.path_prices, z.pick = H.path, H.pick_live; Q = 130; SL = .01
lab = lambda m: f"{(m+555)//60}:{(m+555)%60:02d}"
def sell(day, K, side, fm, b, check):
    c = H.book(day)[K, side][3]; e = max(365, fm + 1)
    if check: a = max(345, fm + 5); e = a if a < e and c[a] < b else e
    x = c[min(e, 374)] * (1 - SL); return (x - b) * Q - z.charges(b, x, Q, False)
def buys(scans):          # scans are the minutes of the clock time; the price is the close of the minute before
    f = z.run(D, E, replace(z.NIFTY_LIVE, scans=tuple(lab(m - 1) for m in scans), sl_frac=1.0)); A = f[["day", "side", "K"]].copy(); al = len(f); f = f[f.filled].copy()
    for n, k in (("s20", False), ("chk", True)): f[n] = [sell(r.day, r.K, r.side, int(r.fill_m), r.fill, k) for r in f.itertuples()]
    return al, f, A
def job(scans): return scans, *buys(scans)
def line(s, al, f, col):
    v = f[col].values; e = np.array([d.year < 2025 for d in f.day]); pf = v[v > 0].sum() / max(-v[v <= 0].sum(), 1); y = np.array([d.year for d in f.day])
    return f"{'+'.join(lab(m) for m in s):12} {len(v):3d}/{al:3d} {v.sum():+9,.0f} PF {pf:.2f} avg {v.mean():+5.0f} win {100*(v>0).mean():2.0f}% | 21-24 {v[e].sum():+8,.0f} 25-26 {v[~e].sum():+8,.0f} | yrs+ {sum(v[y==k].sum()>0 for k in range(2022,2027))}/5 | -best5 {v.sum()-np.sort(v)[-5:].sum():+8,.0f}"
if __name__ == "__main__":
    S1 = [(m,) for m in range(225, 361, 5)]; S2 = [(a, b) for a, b in itertools.combinations(range(285, 356, 5), 2) if b - a >= 10]
    with Pool(6) as p: X = {s[0]: (al, f, A) for s, al, f, A in p.imap_unordered(job, S1, chunksize=1)}
    R = {(m,): v[:2] for m, v in X.items()}
    def pair(a, b):                      # live refuses a second order on a contract already ordered at the first scan
        k = set(map(tuple, X[a][2].values)); g = lambda f: f[[t not in k for t in zip(f.day, f.side, f.K)]]
        return X[a][0] + len(g(X[b][2])), pd.concat([X[a][1], g(X[b][1])]).sort_values(["day", "scan"], kind="stable")
    R.update({s: pair(*s) for s in S2})
    if "--check" in sys.argv: c = buys((315, 340)); print("pair shortcut equals full run:", c[0] == R[315, 340][0], round(c[1].chk.sum()) == round(R[315, 340][1].chk.sum()), len(c[1]) == len(R[315, 340][1]))
    for col, t in (("chk", "15:00 check, rest 15:20"), ("s20", "all at 15:20")):
        print("\n== one scan,", t); [print(line(s, *R[s], col)) for s in S1]
    print("\n== live pair", line((315, 340), *R[315, 340], "chk"))
    e = lambda f: f[[d.year < 2025 for d in f.day]].chk.sum(); o = sorted(S2, key=lambda s: -e(R[s][1])); print("== best pairs chosen on 2021-24"); [print(line(s, *R[s], "chk")) for s in o[:8]]
    l = lambda f: f[[d.year >= 2025 for d in f.day]].chk.sum(); print("pairs", len(S2), "rank correlation first vs later", round(pd.Series([e(R[s][1]) for s in S2]).rank().corr(pd.Series([l(R[s][1]) for s in S2]).rank()), 2), "| live pair rank 21-24", o.index((315, 340)) + 1, "25-26", sorted(S2, key=lambda s: -l(R[s][1])).index((315, 340)) + 1)
    rng = np.random.default_rng(4); n = len(E); W = rng.integers(0, n, (3000, n)); ix = {d: i for i, d in enumerate(E)}; vec = lambda s: np.bincount([ix[d] for d in R[s][1].day], R[s][1].chk, n)
    for s in [(315,), (340,), (315, 340)] + o[:2]: v = vec(s); b = v[W].sum(1); d = (v - vec((315, 340)))[W].sum(1); print("+".join(map(lab, s)), f"luck range {np.percentile(b,2.5):+,.0f}..{np.percentile(b,97.5):+,.0f} chance<=0 {np.mean(b<=0):.0%} | minus live pair {np.percentile(d,2.5):+,.0f}..{np.percentile(d,97.5):+,.0f}; worst day {v.min():+,.0f}")
