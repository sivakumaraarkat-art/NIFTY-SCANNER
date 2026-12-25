"""Same test with the scan price taken at 14:30:00 / 14:55:00 (live scans run 8-19 s after the minute)."""
import numpy as np, fy, hz_real as H
from dataclasses import replace
z = H.z; D = H.index_days(); E = [d for d in sorted(D) if fy.book(H.U, str(d), False) and len(H.book(d)) > 10]
z.path_prices, z.pick = H.path, H.pick_live; L = replace(z.NIFTY_LIVE, sl_frac=1.0); rng = np.random.default_rng(1)
for n, c in (("LIVE no stop", L), ("50% stop", z.NIFTY_LIVE), ("14:30 only", replace(L, scans=("14:29",))), ("14:55 only", replace(L, scans=("14:54",))), ("no stop 2% slip", replace(L, slip=.02))):
    df = z.run(D, E, replace(c, scans=c.scans if len(c.scans) == 1 else ("14:29", "14:54")))
    by = df[df.filled].groupby("day").pnl.sum().values; b = [rng.choice(by, len(by)).sum() for _ in range(3000)]
    print(f"{n:16}", " | ".join(f"{k} {s['trades']}t {s['net']:+,} PF{s['pf']}" for k, x in H.split(df).items() for s in [z.stats(x)]), f"| range {np.percentile(b,2.5):+,.0f}..{np.percentile(b,97.5):+,.0f}")
    if n == "LIVE no stop": print(df.tail(4)[["day","scan","side","K","ltp","filled","fill","exit","pnl"]].to_string()); df.to_csv(fy.OUT / "trades_hz_nifty_real.csv", index=False)
