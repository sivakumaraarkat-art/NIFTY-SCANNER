import pickle
from datetime import date
from sim_hz import *
D, E = pickle.load(open("market.pkl", "rb"))
SPLIT = date(2026, 8, 1)
for ix, base, iv in (("NIFTY", NIFTY_LIVE, 1.25), ("SENSEX", SENSEX_LIVE, 1.6)):
    for sl in (0.5, 0.7, 0.8, 1.0):
        row = []
        for k in (0.85, 1.0, 1.15):
            c = replace(base, sl_frac=sl, iv_mult=iv * k)
            tu = stats(run(D[ix], [d for d in E[ix] if d < SPLIT], c)); he = stats(run(D[ix], [d for d in E[ix] if d >= SPLIT], c)); fy = stats(run(D[ix], E[ix], c))
            row.append(f"tune {tu['net']:>6} held {he['net']:>6} year {fy['net']:>6} pf {fy['pf']:.2f} dd {fy['dd']:>6}")
        print(ix, f"stop -{int(sl*100)}%" if sl < 1 else "no stop ", " || ".join(row))
