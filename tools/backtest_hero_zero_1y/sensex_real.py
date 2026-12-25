"""SENSEX Hero-Zero on REAL 1-minute option prices (Fyers expired contracts, Aug-2023 onwards).

Same trade rules as sim_hz.py; only the strike choice and the option prices are real instead of modelled.
Data: shared/fyers/fyers_sensex.py download. Fixed size: 80 shares (4 lots of 20) for every year.
Run with: D:/NiftyScanner/backtest_data_local/fyers_venv/Scripts/python.exe sensex_real.py
"""
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import sim_hz as z
import sensex_5y
from sim_hz import SENSEX_LIVE, N_MIN, m_of, replace, run, stats

SRC = Path("D:/NiftyScanner/backtest_data_local/fyers_sensex_expired")
OUT = Path("D:/NiftyScanner/backtest_data_local/results_hero_zero_1y")
BOOK = {}


def book(d):
    """{(strike, side): (open, high, low, close, cumulative volume, first traded minute)}; quiet minutes repeat the last close."""
    if d not in BOOK:
        out = {}
        df = pd.read_parquet(SRC / f"{d}.parquet")
        df["m"] = [m_of(t) for t in df.time]
        for (K, side), g in df[(df.m >= 0) & (df.m < N_MIN)].groupby(["strike", "side"]):
            g = g.drop_duplicates("m").set_index("m").reindex(range(N_MIN))
            first = g.close.first_valid_index()
            c = g.close.ffill()
            out[int(K), side] = (g.open.fillna(c).values, g.high.fillna(c).values, g.low.fillna(c).values,
                                 c.values, g.volume.fillna(0).cumsum().values, first)
        BOOK[d] = out
    return BOOK[d]


def in_band(day, m, cfg, side):
    lo, hi = cfg.band
    return [(K, v[3][m], v[4][m]) for (K, s), v in book(day.d).items() if s == side and v[5] <= m and lo <= v[3][m] <= hi]


def trend_side(day, m):
    spot, hh, ll = day.c[m], np.max(day.h[:m + 1]), np.min(day.l[:m + 1])
    pos = (spot - ll) / (hh - ll) if hh > ll else 0.5
    return "CE" if pos > 0.6 else "PE" if pos < 0.4 else ("CE" if spot > day.o[0] else "PE")


def pick_new(day, m, cfg, sigma):
    """Live since 24-Dec-2026: nearest strike in the band; the other side only when the trend side has none."""
    side = trend_side(day, m)
    for s in (side, "PE" if side == "CE" else "CE"):
        c = in_band(day, m, cfg, s)
        if c:
            K, p, _ = min(c, key=lambda x: abs(x[0] - day.c[m]))
            return s, K, p
    return None


def pick_old(day, m, cfg, sigma):
    """Before: side = spot vs open, then the busiest strike in the band."""
    side = "CE" if day.c[m] > day.o[0] else "PE"
    c = in_band(day, m, cfg, side)
    if not c:
        return None
    K, p, _ = max(c, key=lambda x: x[2])
    return side, K, p


def real_path(day, K, side, sigma, m0):
    o, h, l, c, _, _ = book(day.d)[K, side]
    return [(m, o[m], h[m], l[m], c[m]) for m in range(m0, N_MIN)]


if __name__ == "__main__":
    D, _ = sensex_5y.load()
    files = sorted(date.fromisoformat(p.stem) for p in SRC.glob("*.parquet"))
    E = [d for d in files if d in D]
    print(f"expiries with real prices {len(files)}, used {len(E)}: {E[0]} to {E[-1]}")
    z.path_prices = real_path
    P = [("ALL", date(2023, 1, 1), date(2027, 1, 1)), ("Aug23-Dec23", date(2023, 1, 1), date(2024, 1, 1)),
         ("2024", date(2024, 1, 1), date(2025, 1, 1)), ("2025", date(2025, 1, 1), date(2026, 1, 1)),
         ("2026", date(2026, 1, 1), date(2027, 1, 1))]
    L = SENSEX_LIVE
    V = [("NEW (live now)", L, pick_new), ("OLD busiest strike", L, pick_old),
         ("new, no stop", replace(L, sl_frac=1.0), pick_new), ("new, no stop, no target", replace(L, sl_frac=1.0, target_x=1e6), pick_new),
         ("new, buy at alert price", replace(L, entry="market"), pick_new), ("new, 2% slippage", replace(L, slip=0.02), pick_new),
         ("new, 0% slippage", replace(L, slip=0.0), pick_new),
         ("new, at 14:00", replace(L, scans=("14:00",)), pick_new), ("new, at 14:55", replace(L, scans=("14:55",)), pick_new)]
    for name, cfg, rule in V:
        z.pick = rule
        df = run(D, E, cfg)
        for label, a, b in P if name[:3] in ("NEW", "OLD") else P[:1]:
            s = stats(df[(df.day >= a) & (df.day < b)])
            print(f"{name}|{label}|exp {sum(a <= d < b for d in E)}|alerts {s['alerts']}|trades {s['trades']}|net {s['net']}|PF {s['pf']}|win {s['win']}|DD {s['dd']}")
        if name.startswith("NEW"):
            t = df[df.filled]
            top = t.pnl.sort_values(ascending=False)
            print(f"  exits {t.exit.value_counts().to_dict()} best5 {top.head(5).round().tolist()} worst {top.min():.0f} "
                  f"charges {t.charges.sum():.0f} before charges {t.gross.sum():.0f}")
            t.to_csv(OUT / "trades_sensex_real.csv", index=False)
