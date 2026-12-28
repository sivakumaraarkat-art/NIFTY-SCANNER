"""Only the stock-move limit changes; everything else = deployed rules (10:20 and 10:50 scans, target x2, 90-minute time stop)."""
import numpy as np, pandas as pd, intra_real as I
P = [p for p in I.load() if p["m"] <= 95]; mv = lambda p: p["pct"] if p["side"] == "CE" else -p["pct"]
print("picks by move", pd.Series([mv(p) for p in P]).pipe(lambda s: pd.cut(s, [-99, 0, 2, 2.5, 3, 3.5, 4, 5, 6, 8, 99], right=False)).value_counts(sort=False).to_dict())
for slip in (.005, .01):
    print(f"-- {slip*100}% per fill")
    for x in (2, 3, 3.5, 4, 4.5, 5, 6): I.stat(f"move >= {x}%", I.run(P, lambda p: mv(p) >= x, tgt=2, slip=slip))
print("-- each band alone, 0.5%")
for a, b in ((2, 3), (3, 3.5), (3.5, 4), (4, 4.5), (4.5, 5), (5, 6), (6, 99)): I.stat(f"{a} to {b}%", I.run(P, lambda p: a <= mv(p) < b, tgt=2))
print("-- first 3 years / last 2 years, 0.5%")
for x in (3, 3.5, 4, 5):
    R = I.run(P, lambda p: mv(p) >= x, tgt=2)
    for n, f in (("Dec21-Nov24", lambda d: d < "2024-12-01"), ("Dec24-Dec26", lambda d: d >= "2024-12-01")): I.stat(f">= {x}% {n}", [r for r in R if f(r[0])])
    v = np.sort([r[1] for r in R]); print("      without best 40 trades", round(v[:-40].sum() / 1000), "k; trades per year", round(len(v) / 5))
