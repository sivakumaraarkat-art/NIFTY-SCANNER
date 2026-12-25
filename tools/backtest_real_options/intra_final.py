"""Stress tests of the candidate: 10:20 and 10:50 scans, stock move >= 4%, target x3 (about +95%), 90-min time stop kept."""
import numpy as np, pandas as pd, intra_real as I
P = I.load(); f = lambda p: p["m"] <= 95 and abs(p["pct"]) >= 4; T = dict(tgt=3)
g = lambda n, f=f, **k: I.stat(n, I.run(P, f, **{**T, **k}))
g("CANDIDATE")
for s in (0, .0075, .01, .015): g(f"  cost {s*100}% per fill", slip=s)
for d in (2, 3, 6, 11): g(f"  buy {d-1} min later", delay=d)
for t in (1, 2, 2.5, 4, 9): g(f"  target x{t}", tgt=t)
for a in (3, 3.5, 4.5, 5, 6): g(f"  stock move >= {a}%", f=lambda p, a=a: p["m"] <= 95 and abs(p["pct"]) >= a)
g("  10:20 only", f=lambda p: f(p) and p["m"] == 65); g("  10:50 only", f=lambda p: f(p) and p["m"] == 95); g("  later scans, same rule", f=lambda p: p["m"] > 95 and abs(p["pct"]) >= 4)
g("  CE", f=lambda p: f(p) and p["side"] == "CE"); g("  PE", f=lambda p: f(p) and p["side"] == "PE")
r = I.run(P, f, **T); v = pd.DataFrame([(x[0], x[1], x[2]) for x in r], columns=["d", "n", "why"]); s = v.n.sort_values()
print("without best 10 / 20 / 40 trades:", *[round(s.iloc[:-k].sum() / 1e3) for k in (10, 20, 40)], "k | best 5", s.tail(5).round().tolist())
z = "".join("L" if x < 0 else "W" for x in v.sort_values("d").n); print("longest losing run", max(map(len, z.split("W"))), "| trades/month", round(len(v) / 60, 1), "| exits", v.why.value_counts(normalize=True).round(2).to_dict(), "avg win", round(v.n[v.n > 0].mean()), "avg loss", round(v.n[v.n < 0].mean()))
h = v.groupby([v.d.str[:4], (v.d.str[5:7] > "06").map({False: "H1", True: "H2"})]).n.sum() / 1e3; print("half-years", {" ".join(k): round(x) for k, x in h.items()})
import json, glob
L = json.load(open("D:/NiftyScanner/backtest_local/intraday_review_1225/last21.json")); print("last week, scans to 10:50:", [(t["option_symbol"], t["close_reason"], round(t["net_pnl"])) for t in L if t["signal_time"][11:16] < "11:00"])
