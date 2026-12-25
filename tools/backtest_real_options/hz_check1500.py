"""Stress test: at a check time sell if the option is below x times the buy, otherwise hold to 15:20."""
import numpy as np, hz_exit_study as S
T, P, e = S.T, S.P, S.early; days = S.pd.factorize(T.day)[0]; n = days.max() + 1; rng = np.random.default_rng(3); W = rng.integers(0, n, (4000, n))
def pnl(t1, x, t="15:20", slip=.01, lag=0, buy=0.):
    v = []
    for fm, b, o, h, l, c, *_ in P:
        a = max(S.M(t1), fm + 1); z = max(S.M(t), fm + 1)
        q = (o[a + lag] if lag else c[a]) if c[a] < x * b else c[z]
        b2 = b * (1 + buy); v.append((q * (1 - slip) - b2) * S.Q - S.z.charges(b2, q * (1 - slip), S.Q, False))
    return np.array(v)
def show(name, v, full=False):
    y = T.day.str[:4]; print(f"{name:36}{v.sum():+9,.0f} PF {S.pf(v):.2f} |", " ".join(f"{k} {v[(y==k).values].sum():+8,.0f}" for k in ("2022","2023","2024","2025","2026")))
    if full:
        by = np.bincount(days, v, n); b = by[W].sum(1); dd = np.cumsum(by); print(f"    win {100*(v>0).mean():.0f}%, luck range {np.percentile(b,2.5):+,.0f}..{np.percentile(b,97.5):+,.0f}, chance<=0 {np.mean(b<=0):.0%}; without best 5 days {by.sum()-np.sort(by)[-5:].sum():+,.0f}; worst day {by.min():+,.0f}; worst drop {(dd-np.maximum.accumulate(dd)).min():+,.0f}; sold early {np.mean([c[max(S.M('15:00'),fm+1)]<b for fm,b,o,h,l,c,*_ in P]):.0%}")
print("no check, sell 15:20"); show("base", S.res["sell 15:20"], True); show("15:00 check at buy price", pnl("15:00", 1), True)
for t in ("14:56", "14:58", "14:59", "15:01", "15:02", "15:03", "15:05", "15:08", "15:10"): show("check at " + t, pnl(t, 1))
for x in (.5, .7, .9, 1.1, 1.2, 1.5): show(f"15:00, keep only above {x}x", pnl("15:00", x))
for t in ("15:10", "15:15", "15:25", "15:28"): show("15:00 check, rest sold " + t, pnl("15:00", 1, t))
show("sold 1 minute late", pnl("15:00", 1, lag=1))
for s in (.02, .03, .05): show(f"worse fills: sell {s:.0%} lower", pnl("15:00", 1, slip=s, buy=s - .01))
