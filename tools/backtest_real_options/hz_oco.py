"""Live plan + an OCO GTT (stop and target) placed about 2 minutes after the fill. 2 lots, 1% worse fills; stop sells 3% under its trigger."""
import io, contextlib, numpy as np
with contextlib.redirect_stdout(io.StringIO()): import hz_winrate as W
H, z, A = W.H, W.z, W.A; Q = 130; rng = np.random.default_rng(6)
def sale(t, sl, tp, lag=2, ex=.03, check=True):
    d, s, K, first, fm, b = t; o, h, l, c = H.book(d)[K, s][:4]; e = 345 if check and first and fm < 345 and c[345] < b else 365; x = None
    for m in range(fm + lag, e + 1):
        if sl and l[m] <= sl * b: x = min(o[m], sl * b) * (1 - ex); break        # stop first when both are touched
        if tp and h[m] > tp * b: x = max(o[m], tp * b); break
    if x is None: x = o[e + 1] * .99
    return (x - b) * Q - z.charges(b, x, Q, False)
def row(n, **k):
    v = np.array([sale(t, **k) for t in A]); s = W.st(A, v); g = s["g"]; w = g[rng.integers(0, len(g), (3000, len(g)))].sum(1)
    print(f"{n:26} win {s['win']:2.0f}% net {s['net']:+9,.0f} PF {s['pf']:.2f} 21-24 {s['a']:+8,.0f} 25-26 {s['b']:+8,.0f} w/o best5 {s['x5']:+8,.0f} worst day {s['worst']:+7,.0f} chance<=0 {np.mean(w<=0):.0%}")
row("no stop, no target", sl=0, tp=0)
for sl in (0, .3, .4, .5, .6, .7):
    for tp in (2, 3, 4, 5, 0):
        if sl or tp: row(f"stop {sl:.0%} of buy, target {tp or 'none'}x", sl=sl, tp=tp)
print("--- stop 50% details"); 
for tp in (3, 5): row(f"50%/{tp}x, no 15:00 check", sl=.5, tp=tp, check=False); row(f"50%/{tp}x, stop fills 10% worse", sl=.5, tp=tp, ex=.1); row(f"50%/{tp}x, GTT 4 min late", sl=.5, tp=tp, lag=4)
