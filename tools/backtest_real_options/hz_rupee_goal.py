"""User's goal: lose at most Rs2,000, make Rs10-20k. Rupee stop/target on the live timing; per trade and per day; 264 expiries."""
import io, contextlib, numpy as np
with contextlib.redirect_stdout(io.StringIO()): import hz_premium_oco as X
W, H, z, E = X.W, X.H, X.z, X.E; rng = np.random.default_rng(9)
def sale(t, lots, loss, gain, ex=.03, frac=None, lag=2):
    d, s, K, first, fm, b = t; q = 65 * lots; o, h, l, c = H.book(d)[K, s][:4]; e = 345 if first and fm < 345 and c[345] < b else 365
    sl = max(b * (frac or 0), b - loss / q if loss else 0); tp = b + gain / q if gain else 0; x = None; at = e + 1
    for m in range(fm + lag, e + 1):
        if sl > 0 and l[m] <= sl: x = min(o[m], sl) * (1 - ex); at = m; break
        if tp and h[m] > tp: x = max(o[m], tp); at = m; break
    if x is None: x = o[e + 1] * .99
    return (x - b) * q - z.charges(b, x, q, False)
def row(n, A, f):
    v = np.array([f(t) for t in A]); s = W.st(A, v); g = s["g"]; w = g[rng.integers(0, len(g), (2000, len(g)))].sum(1); c = np.mean([t[5] for t in A])
    print(f"{n:44} days {len(g)} win {100*(v>0).mean():2.0f}% net {v.sum():+9,.0f} 21-24 {s['a']:+8,.0f} 25-26 {s['b']:+8,.0f} w/o best5 {s['x5']:+8,.0f} worst day {g.min():+7,.0f} days worse than -2.2k {100*(g<-2200).mean():2.0f}% | days >=5k {(g>=5000).sum()} >=10k {(g>=10000).sum()} >=20k {(g>=20000).sum()} | chance<=0 {np.mean(w<=0):.0%}")
P = {"now 12-55/10-42": W.A, "aim40 25-65": X.P["25-65 aim 40 both"]}
for n, A in P.items():
    first = [t for t in A if t[3]]; print("==", n)
    row("deployed: 2 lots, 50%/5x", A, lambda t: X.O.sale(t, .5, 5))
    for gain in (10000, 15000, 20000, 0):
        G = f"target {gain//1000 or 'none'}{'k' if gain else ''}"
        row(f"2 lots x2 scans, 2k per trade, {G}", A, lambda t: sale(t, 2, 2000, gain))
        row(f"2 lots x2 scans, 1k per trade, {G}", A, lambda t: sale(t, 2, 1000, gain))
        row(f"1 lot x2 scans, 1k per trade, {G}", A, lambda t: sale(t, 1, 1000, gain))
        row(f"2 lots, 14:30 only, 2k, {G}", first, lambda t: sale(t, 2, 2000, gain))
    small = [t for t in A if t[5] * 65 <= 2000]; row("1 lot, premium<=Rs30, no stop, no target", small, lambda t: sale(t, 1, 0, 0))
A = W.A; row("1k/trade 2 lots none, stop fills 10% worse", A, lambda t: sale(t, 2, 1000, 0, ex=.1)); row("1 lot 1k none, stop fills 10% worse", A, lambda t: sale(t, 1, 1000, 0, ex=.1))
row("1 lot, 50% stop, none", A, lambda t: sale(t, 1, 0, 0, frac=.5)); row("1 lot, 50% stop, 5x", A, lambda t: X.O.sale(t, .5, 5) / 2)
row("1 lot, stop 50% or 1k (nearer), none", A, lambda t: sale(t, 1, 1000, 0, frac=.5)); row("1 lot, stop 50% or 1k, 10k", A, lambda t: sale(t, 1, 1000, 10000, frac=.5))
