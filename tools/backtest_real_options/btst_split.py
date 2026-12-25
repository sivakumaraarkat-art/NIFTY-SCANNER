import pandas as pd, numpy as np, fy
import btst_report as R
d = pd.read_csv(fy.OUT / "trades_btst_CE.csv"); y = d.day.str[:4]
for n, m in (("long hold (2+ nights), <=7 days left", (d.hold >= 2) & (d.dte <= 7)), ("long hold, 8+ days left", (d.hold >= 2) & (d.dte > 7)), ("1 night, <=7 days left", (d.hold == 1) & (d.dte <= 7)), ("1 night, 8+", (d.hold == 1) & (d.dte > 7))):
    q = d[m]; print(f"{n:38}", R.st(q), "|", " ".join(f"{k} {q.net[q.day.str[:4]==k].sum():+,.0f}" for k in ("2022","2023","2024","2025","2026")), "|", R.luck(q))
z = d[~((d.hold >= 2) & (d.dte <= 7))]; print("skip that group:", R.st(z))
p = pd.read_pickle(fy.OUT / "btst_picks_CE.pkl")
for s in (.0075, .0125, .015): print(f"slippage {s:.2%}", R.st(R.trades(p, True, slip=s)))
for a, b in ((0, 10), (10, 25), (25, 60), (60, 1e9)): print(f"premium {a}-{b}", R.st(d[(d.px >= a) & (d.px < b)]))
