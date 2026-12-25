"""User's choice: 1 lot at 14:30, 2 lots at 15:00. How to split a Rs3,000 daily loss limit?"""
import io, contextlib, numpy as np
with contextlib.redirect_stdout(io.StringIO()): import hz_final_3k as X
def plan(r1, r2, g1=20000, g2=20000, slip=.01, sh=0, l1=1, l2=2, **k):
    A, B, g = X.ent(315, "live", slip, sh), X.ent(345, "live", slip, sh), {}
    for d, t in A.items(): g[d] = X.sale(t, l1, r1, g1, slip=slip, **k)
    for d, t in B.items():
        if d in A and A[d][1:3] == t[1:3]: continue
        g[d] = g.get(d, 0) + X.sale(t, l2, r2, g2, slip=slip, **k)
    return g
for n, g in (("2 lots 14:30 only (last plan)", X.days("live", "14:30", 2, 3000, 20000)), *((f"1+2 lots, limits {a}+{b}", plan(a, b)) for a, b in ((1000, 2000), (1250, 1750), (1500, 1500), (1500, 2000), (9e9, 9e9))), ("1+2, 1000+2000, targets 10k+20k", plan(1000, 2000, 10000)), ("1+2, 1000+2000, targets 10k+10k", plan(1000, 2000, 10000, 10000))): X.desc(n, g)
for sc in (315, 345): c = [t[5] * 65 * (1 if sc == 315 else 2) for t in X.ent(sc, "live").values()]; print(sc, "cost avg", round(np.mean(c)), "max", round(max(c)))
A, B = X.ent(315, "live"), X.ent(345, "live"); c = np.array([(A[d][5] * 65 if d in A else 0) + (B[d][5] * 130 if d in B and not (d in A and A[d][1:3] == B[d][1:3]) else 0) for d in set(A) | set(B)]); print("day cost avg", round(c.mean()), "max", round(c.max()), "within 7,938", round(100*np.mean(c <= 7938)), "% | same contract twice on", sum(d in A and A[d][1:3] == B[d][1:3] for d in B), "days")
print("STRESS 1000+2000"); 
for n, k in (("2% worse", dict(slip=.02)), ("3%", dict(slip=.03)), ("5%", dict(slip=.05)), ("stop 10% worse", dict(ex=.1)), ("GTT 5m late", dict(lag=5)), ("sold 3m late", dict(late=3)), ("-2m", dict(sh=-2)), ("-1m", dict(sh=-1)), ("+1m", dict(sh=1)), ("+2m", dict(sh=2))):
    v = np.array(list(plan(1000, 2000, **k).values())); print(f"{n} {v.sum():+,.0f}/{v.min():+,.0f}/{(v<-3300).sum()}", end=" | ")
