"""SENSEX: live (Rs8-15 band, far OTM) vs at-the-money variants, both halves x 3 IV levels."""
import pickle
from datetime import date
from sim_hz import *
D, E = pickle.load(open("D:/NiftyScanner/backtest_data_local/results_hero_zero_1y/market.pkl", "rb"))
SPLIT = date(2026, 8, 1)
ix = "SENSEX"
tune = [d for d in E[ix] if d < SPLIT]; held = [d for d in E[ix] if d >= SPLIT]
def row(cfg, ivb):
    r = []
    for k in (0.85, 1.0, 1.15):
        c = replace(cfg, iv_mult=ivb * k)
        r.append((stats(run(D[ix], tune, c)), stats(run(D[ix], held, c)), stats(run(D[ix], E[ix], c))))
    return r
live = SENSEX_LIVE
atm = lambda band, **kw: replace(SENSEX_LIVE, band=band, band_late=band, limit_pad="nifty", **kw)
variants = [("LIVE Rs8-15 far OTM", live)]
for band in ((20.0, 60.0), (25.0, 90.0), (30.0, 120.0)):
    variants += [(f"ATM band {band[0]:.0f}-{band[1]:.0f} stop-50%", atm(band)),
                 (f"ATM band {band[0]:.0f}-{band[1]:.0f} no stop", atm(band, sl_frac=1.0))]
variants += [("ATM 25-90 no stop, side=open", atm((25.0, 90.0), sl_frac=1.0, side_rule="open")),
             ("ATM 25-90 no stop, 14:30+14:55", atm((25.0, 90.0), sl_frac=1.0, scans=("14:30", "14:55")))]
for ivb in (1.25, 1.6):
    print(f"\n=== IV base {ivb} x VIX (each cell: IV x0.85 / x1.0 / x1.15) ===")
    base = row(live, ivb)
    for name, cfg in variants:
        r = row(cfg, ivb)
        both = all(r[i][h]["net"] > base[i][h]["net"] for i in range(3) for h in (0, 1)) if name[:4] != "LIVE" else False
        f = lambda j: " / ".join(f"{x[j]['net']:>6}" for x in r)
        mid = r[1][2]
        print(f"{name:34} tune {f(0)} | held {f(1)} | year {f(2)} | mid: {mid['trades']} tr, PF {mid['pf']}, win {mid['win']}%, DD {mid['dd']}, avg fill {''}{'' }{'  <== beats live both halves, all IV' if both else ''}", flush=True)
