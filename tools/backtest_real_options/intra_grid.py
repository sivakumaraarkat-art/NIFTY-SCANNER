"""Pick the best of 144 rule sets on Dec-21..Nov-24, check on Dec-24..Dec-26 (real prices, 0.5% per fill)."""
import itertools, numpy as np, pandas as pd, intra_real as I
P = I.load(); df = pd.read_csv(I.fy.OUT / "intra_trades.csv").dropna(subset=["ltp"]); k = {(p["day"], p["sym"], p["m"]) for p in P}
h = np.array([(a, b, c) in k for a, b, c in zip(df.day, df.sym, df.m)]); print("model avg/trade: kept", round(df.net[h].mean()), "missing", round(df.net[~h].mean()), "| kept share by year", df.groupby(df.day.str[:4]).apply(lambda g: round(h[g.index if False else df.index.get_indexer(g.index)].mean(), 2)).to_dict())
F = {"all": lambda p: True, "till 10:50": lambda p: p["m"] <= 95, "move>=4": lambda p: abs(p["pct"]) >= 4, "till 10:50 & move>=4": lambda p: p["m"] <= 95 and abs(p["pct"]) >= 4, "PE": lambda p: p["side"] == "PE", "PE till 10:50": lambda p: p["side"] == "PE" and p["m"] <= 95, "trend till 10:50": lambda p: p["m"] <= 95 and (p["regime"], p["side"]) in (("BULLISH", "CE"), ("BEARISH", "PE")), "8+ days": lambda p: p["rdte"] >= 8}
rows = []
for st, tg, ts in itertools.product((1, 1.5, 2), (1, 1.5, 3), (90, 0)):
    R = I.run(P, stop=st, tgt=tg, tstop=ts)
    for n, f in F.items():
        v = [(r[0], r[1]) for r in R if f(r[3])]; a = np.array([x for d, x in v if d < "2024-12-01"]); b = np.array([x for d, x in v if d >= "2024-12-01"])
        rows.append((n, st, tg, ts, len(a), a.sum() / 1e3, a[a > 0].sum() / -a[a < 0].sum(), len(b), b.sum() / 1e3, b[b > 0].sum() / -b[b < 0].sum()))
g = pd.DataFrame(rows, columns="filter stop tgt tstop n1 net1 PF1 n2 net2 PF2".split()).round(2).sort_values("PF1", ascending=False)
print(len(g), "rule sets; profitable first 3y", (g.net1 > 0).sum(), "| both", ((g.net1 > 0) & (g.net2 > 0)).sum()); print(g.head(12).to_string(index=False)); print("top 20 on old years -> newer years: avg net", round(g.head(20).net2.mean(), 1), "k, profitable", (g.head(20).net2 > 0).sum())
