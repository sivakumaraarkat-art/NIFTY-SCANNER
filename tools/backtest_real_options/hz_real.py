"""NIFTY Hero-Zero on REAL 1-minute option prices (Fyers), every weekly expiry since Dec-2021. Offline: reads the cache.

Same alerts, buy trigger and exits as live: scans 14:30 and 14:55, premium 12-55, live scoring on real volume and open
interest (spread assumed tight), GTT buy, no stop, sell all at 2x, otherwise the 15:30 settlement. 130 shares, charges.
"""
import re, sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).parents[1] / "backtest_hero_zero_1y"))
import sim_hz as z, fy
from dataclasses import replace
U = "NSE:NIFTY50-INDEX"; N = z.N_MIN; BOOK = {}

def index_days():
    out = {}
    for d in ("intraday_hist", "intraday_1y"):
        z.DATA = fy.DATA / d; out.update(z.to_days(z.load_min("NIFTY_50"), z.load_min("INDIA_VIX")))
    fr = []
    for s in (U, "NSE:INDIAVIX-INDEX"):
        x = pd.DataFrame([y[:5] for y in fy.bars(s, "2026-12-22", "2026-12-22", False) or []], columns="date open high low close".split())
        x["date"] = pd.to_datetime(x.date, unit="s", utc=True).dt.tz_convert("Asia/Kolkata"); x["d"] = x.date.dt.date; x["m"] = x.date.dt.hour * 60 + x.date.dt.minute - 555; fr.append(x[(x.m >= 0) & (x.m < N)])
    if len(fr[0]):
        t = z.to_days(*fr); out.update(t)
    return out

def book(d):
    if d not in BOOK:
        out = {}
        for s in (fy.book(U, str(d), False) or {}).get("options", []):
            m = re.search(r"(\d{5})(CE|PE)$", s); b = fy.bars(s, str(d), str(d), False)
            if not b: continue
            a = np.full((N, 6), np.nan); t = np.array([x[0] for x in b]); mi = ((t + 19800) % 86400) // 60 - 555
            for i, x in zip(mi, b):
                if 0 <= i < N: a[int(i)] = [x[1], x[2], x[3], x[4], x[5] or 0, (x[6] if len(x) > 6 else 0) or 0]
            c = pd.Series(a[:, 3]).ffill().values; first = np.argmax(~np.isnan(c)) if (~np.isnan(c)).any() else N
            for j in range(3): a[:, j] = np.where(np.isnan(a[:, j]), c, a[:, j])
            out[int(m[1]), m[2]] = (a[:, 0], a[:, 1], a[:, 2], c, np.nan_to_num(a[:, 4]).cumsum(), pd.Series(a[:, 5]).ffill().fillna(0).values, first)
        BOOK[d] = out
    return BOOK[d]

def pick_live(day, m, cfg, sigma):
    chg = day.c[m] - day.o[0]; best = {}
    for (K, s), v in book(day.d).items():
        p, vol, oi = v[3][m], v[4][m], v[5][m]
        if v[6] > m or not cfg.band[0] <= p <= cfg.band[1] or vol < 5e5 or oi < 1e5: continue
        sc = 80 + (5 if abs(p - 25) <= 6 else 0) + (10 if vol >= 1e7 else 7 if vol >= 2e6 else 4) + (10 if oi >= 5e6 else 6 if oi >= 2e6 else 3 if oi >= 5e5 else 0) + 3
        if (chg > 0 and s == "CE") or (chg < 0 and s == "PE"): sc += 4
        k = (-max(50, min(99, sc)), -vol, -oi)
        if s not in best or k < best[s][0]: best[s] = (k, K, p)
    if not best: return None
    if len(best) == 1: s = next(iter(best))
    else:
        c, p = -best["CE"][0][0] + 5 * (chg > 0), -best["PE"][0][0] + 5 * (chg < 0)
        s = "CE" if c > p else "PE" if p > c else ("CE" if chg > 0 else "PE")
    return s, best[s][1], best[s][2]

def path(day, K, side, sigma, m0):
    o, h, l, c = book(day.d)[K, side][:4]; return [(m, o[m], h[m], l[m], c[m]) for m in range(m0, N)]

def split(df): return {"all": df, **{y: df[df.day.astype(str).str[:4] == y] for y in ("2022", "2023", "2024", "2025", "2026")}}

if __name__ == "__main__":
    D = index_days(); E = [d for d in sorted(D) if fy.book(U, str(d), False) and len(book(d)) > 10]
    print("expiries", len(E), E[0], E[-1]); z.path_prices, z.pick = path, pick_live
    L = replace(z.NIFTY_LIVE, sl_frac=1.0)
    V = {"LIVE": L, "old 50% stop": z.NIFTY_LIVE, "14:30 only": replace(L, scans=("14:30",)), "14:55 only": replace(L, scans=("14:55",)),
         "buy at alert price": replace(L, entry="market"), "no target": replace(L, target_x=1e6), "3x target": replace(L, target_x=3.0),
         "1.5x target": replace(L, target_x=1.5), "0% slippage": replace(L, slip=0.0), "2% slippage": replace(L, slip=0.02), "3% slippage": replace(L, slip=0.03)}
    for n, c in V.items():
        df = z.run(D, E, c); print(f"{n:20}", " | ".join(f"{k} {s['trades']}t {s['net']:+,} PF{s['pf']}" for k, x in split(df).items() for s in [z.stats(x)]), "| win", z.stats(df)["win"], "DD", z.stats(df)["dd"], flush=True)
        if n == "LIVE": df.to_csv(fy.OUT / "trades_hz_nifty_real.csv", index=False)
