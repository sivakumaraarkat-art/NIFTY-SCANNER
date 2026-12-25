"""Final test: lose at most about Rs3,000 a day. Real 1-minute option prices, 264 expiries, live timing and clock sales."""
import io, contextlib, itertools, numpy as np
from dataclasses import replace
with contextlib.redirect_stdout(io.StringIO()): import hz_winrate as W
F, H, z, D, E = W.F, W.H, W.z, W.D, W.E; rng = np.random.default_rng(11); LIM = -3300
BAND = {"live": None, "25-65": (25, 65, 40), "30-80": (30, 80, 50), "20-45": (20, 45, 30)}; C = {}
def ent(scan, band, slip=.01, sh=0):
    k = (scan, band, slip, sh)
    if k in C: return C[k]
    m = scan - 1 + sh; b = BAND[band]
    z.pick = W.near(*b) if b else (lambda d, mm, c, s: F.pick20(d, mm, c, s) if scan == 345 else F._pick(d, mm, c, s))
    out = {}
    for r in z.run(D, E, replace(z.NIFTY_LIVE, scans=(f"{(m+555)//60}:{(m+555)%60:02d}",), sl_frac=1.0, band=(1., 400.) if b else (12., 55.), slip=slip)).itertuples():
        if r.filled and int(r.fill_m) < 365: out[r.day] = (r.day, r.side, r.K, scan == 315, int(r.fill_m), float(r.fill))
    C[k] = out; return out
def sale(t, lots, loss, gain, ex=.03, lag=2, slip=.01, late=1, end=365):
    d, s, K, first, fm, b = t; q = 65 * lots; o, h, l, c = H.book(d)[K, s][:4]; e = 345 if first and fm < 345 and c[345] < b else end; sl = b - loss / q; tp = b + gain / q if gain else 1e9; x = None
    for m in range(fm + lag, e + 1):
        if sl > 0 and l[m] <= sl: x = min(o[m], sl) * (1 - ex); break
        if h[m] > tp: x = max(o[m], tp); break
    if x is None: x = o[min(e + late, 374)] * (1 - slip)
    return (x - b) * q - z.charges(b, x, q, False)
def days(band, mode, lots, risk, gain, slip=.01, sh=0, **k):
    A = ent(315, band, slip, sh) if mode != "15:00" else {}; B = ent(345, band, slip, sh) if mode != "14:30" else {}; g = {}
    r1, r2 = {"14:30": (risk, 0), "15:00": (0, risk), "both half": (risk / 2, risk / 2), "both 2/3+1/3": (risk * 2 / 3, risk / 3)}[mode]
    for d, t in A.items(): g[d] = sale(t, lots, r1, gain, slip=slip, **k)
    for d, t in B.items():
        if d in A and A[d][1:3] == t[1:3]: continue
        g[d] = g.get(d, 0) + sale(t, lots, r2, gain, slip=slip, **k)
    return g
def desc(n, g):
    y = np.array([d.year for d in g]); v = np.array(list(g.values())); w = v[rng.integers(0, len(v), (3000, len(v)))].sum(1); cs = np.cumsum(v[np.argsort(list(g))]); run = m = 0
    for x in v[np.argsort(list(g))]: run = run + 1 if x <= 0 else 0; m = max(m, run)
    print(f"{n}\n   days {len(v)} win {100*(v>0).mean():.0f}% net {v.sum():+,.0f} PF {v[v>0].sum()/-v[v<=0].sum():.2f} avg win {v[v>0].mean():+,.0f} avg loss {v[v<=0].mean():+,.0f} | " + " ".join(f"{q}:{v[y==q].sum():+,.0f}" for q in range(2022, 2027))
          + f"\n   worst day {v.min():+,.0f}, over 3.3k {(v<LIM).sum()} days | >=5k {(v>=5000).sum()} >=10k {(v>=10000).sum()} >=20k {(v>=20000).sum()} | w/o best5 {v.sum()-np.sort(v)[-5:].sum():+,.0f} | deepest drop {(cs-np.maximum.accumulate(cs)).min():+,.0f} | losing run {m} | luck {np.percentile(w,2.5):+,.0f}..{np.percentile(w,97.5):+,.0f} chance<=0 {np.mean(w<=0):.0%}", flush=True)
G = list(itertools.product(BAND, ("14:30", "15:00", "both half", "both 2/3+1/3"), (1, 2, 3), (2000, 2500, 3000), (10000, 20000, 0)))
R = {g: days(*g) for g in G}; val = lambda g, q: sum(x for d, x in R[g].items() if q(d.year)); bad = lambda g, q: np.mean([x < LIM for d, x in R[g].items() if q(d.year)] or [0])
ok = lambda g, q: bad(g, q) <= .03
print(len(G), "plans;", sum(ok(g, lambda y: 1) for g in G), "keep days over 3.3k loss under 3%")
print("best 8 on 2021-24 within the limit -> 2025-26")
for g in sorted([g for g in G if ok(g, lambda y: y < 2025)], key=lambda g: -val(g, lambda y: y < 2025))[:8]: print("  ", g, f"{val(g, lambda y: y<2025):+,.0f} -> {val(g, lambda y: y>2024):+,.0f}  worst {min(R[g].values()):+,.0f}")
print("year by year: best plan of earlier years used on the next year"); tot = 0
for y in (2023, 2024, 2025, 2026):
    b = max([g for g in G if ok(g, lambda q: q < y)], key=lambda g: val(g, lambda q: q < y)); x = val(b, lambda q: q == y); tot += x; print("  ", y, b, f"{x:+,.0f}")
print("   total unseen", f"{tot:+,.0f}")
print("medians of plans within limit:"); L = [g for g in G if ok(g, lambda y: 1)]
for i, n in enumerate(("band", "scan", "lots", "stop", "target")): print("  ", n, {v: (int(np.median([sum(R[g].values()) for g in L if g[i] == v])), sum(g[i] == v for g in L)) for v in dict.fromkeys(g[i] for g in L)})
print(); picks = [("live", "14:30", 2, 3000, 20000), ("25-65", "14:30", 2, 3000, 20000), ("30-80", "14:30", 2, 3000, 20000), ("live", "both half", 2, 3000, 20000), ("live", "both half", 1, 3000, 20000), ("25-65", "both half", 1, 3000, 20000), ("live", "14:30", 2, 2000, 20000), ("25-65", "15:00", 2, 3000, 20000)]
for g in picks: desc(str(g), R[g])
print("\nSTRESS (net / worst day / days over 3.3k)")
for g in picks[:3] + [picks[4], picks[5], picks[7]]:
    out = []
    for n, k in (("2% worse", dict(slip=.02)), ("3% worse", dict(slip=.03)), ("5% worse", dict(slip=.05)), ("stop fills 10% worse", dict(ex=.1)), ("stop GTT 5 min late", dict(lag=5)), ("sold 3 min late", dict(late=3)), ("scan -2m", dict(sh=-2)), ("-1m", dict(sh=-1)), ("+1m", dict(sh=1)), ("+2m", dict(sh=2)), ("15:15 sale", dict(end=360))):
        v = np.array(list(days(*g, **k).values())); out.append(f"{n} {v.sum():+,.0f}/{v.min():+,.0f}/{(v<LIM).sum()}")
    print(g, " | ".join(out))
for b in ("live", "25-65"): c = np.array([t[5] * 130 * 1.03 for t in ent(315, b).values()]); print(b, f"2 lots cost avg {c.mean():,.0f} max {c.max():,.0f}, within 7,938: {100*np.mean(c<=7938):.0f}%")
