"""Stress test of the one simple candidate from hz_improve.py: live picks, 50% stop, no target, sell at 15:20."""
import numpy as np, fy, hz_real as H
from dataclasses import replace
z = H.z; D = H.index_days(); E = [d for d in sorted(D) if fy.book(H.U, str(d), False) and len(H.book(d)) > 10]
z.path_prices, z.pick = H.path, H.pick_live; X = replace(z.NIFTY_LIVE, scans=("14:29", "14:54"), sl_frac=.5, target_x=1e6, time_exit="15:20"); rng = np.random.default_rng(1)
def show(n, c, full=False):
    f = z.run(D, E, c); f = f[f.filled]; s = lambda d: f"{d.pnl.sum():+8,.0f}"; Y = f.day.astype(str).str[:4]
    pf = f.pnl[f.pnl > 0].sum() / -f.pnl[f.pnl <= 0].sum()
    print(f"{n:28} {len(f)}t {s(f)} PF {pf:.2f} |", " ".join(f"{y} {s(f[Y == y])}" for y in ("2022", "2023", "2024", "2025", "2026")))
    if full:
        by = f.groupby("day").pnl.sum(); b = [rng.choice(by.values, len(by)).sum() for _ in range(4000)]
        print(f"   win {100*(f.pnl>0).mean():.0f}%  luck range {np.percentile(b,2.5):+,.0f}..{np.percentile(b,97.5):+,.0f}, chance total<=0 {np.mean(np.array(b)<=0):.0%}; best 5 days {by.nlargest(5).sum():+,.0f}; without them {by.sum()-by.nlargest(5).sum():+,.0f}; worst drop {(by.cumsum()-by.cumsum().cummax()).min():+,.0f}; exits {f.exit.value_counts().to_dict()}")
    return f
# User's choice 25-Dec-2026: no stop. Which exit is best without one?
NS = replace(X, sl_frac=1.0)
a = show("50% stop, sell 15:20", X, True); b = show("NO stop, sell 15:20", NS, True)
show("NO stop, 2x or expiry (live)", replace(NS, target_x=2., time_exit=""), True)
for t in ("15:10", "15:15", "15:25", "15:28", ""): show("NO stop, sell " + (t or "expiry"), replace(NS, time_exit=t))
for t in (3., 4., 6.): show(f"NO stop, {t:g}x or 15:20", replace(NS, target_x=t))
for s in (.02, .03, .05): show(f"NO stop 15:20, slippage {s:.0%}", replace(NS, slip=s))
for n, k in (("one minute later", ("14:30", "14:55")), ("one minute earlier", ("14:28", "14:53")), ("14:30 only", ("14:29",)), ("14:55 only", ("14:54",))): show("NO stop 15:20, " + n, replace(NS, scans=k))
for n, f in (("stop", a), ("no stop", b)):
    Y = f.day.astype(str); print(n, "2021-24", round(f.pnl[Y < "2025"].sum()), "2025-26", round(f.pnl[Y >= "2025"].sum()), "worst trade", round(f.pnl.min()), "worst day", round(f.groupby("day").pnl.sum().min()))
d = (b.groupby("day").pnl.sum() - a.groupby("day").pnl.sum()).values; q = [rng.choice(d, len(d)).sum() for _ in range(4000)]
print(f"no stop minus stop {d.sum():+,.0f}, luck range {np.percentile(q,2.5):+,.0f}..{np.percentile(q,97.5):+,.0f}")
