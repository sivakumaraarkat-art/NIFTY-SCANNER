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
f = show("candidate", X, True)
for t in ("15:05", "15:10", "15:15", "15:18", "15:22", "15:25", "15:28"): show("sell at " + t, replace(X, time_exit=t))
for q in (.3, .4, .6, .7, 1.): show(f"stop {q:.0%}", replace(X, sl_frac=q))
for t in (2., 3., 4., 6.): show(f"target {t}x", replace(X, target_x=t))
for s in (0., .02, .03, .05): show(f"slippage {s:.0%}", replace(X, slip=s))
show("price one minute later", replace(X, scans=("14:30", "14:55"))); show("one minute earlier", replace(X, scans=("14:28", "14:53")))
show("14:30 scan only", replace(X, scans=("14:29",))); show("14:55 scan only", replace(X, scans=("14:54",))); show("stop active 4 min after fill", replace(X, oco_lag=4))
