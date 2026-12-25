"""BTST on REAL option prices (Fyers), Dec-2021 to Dec-2026. Offline: reads what btst_download.py saved.

Buys the contract the live 15:00 scan would pick and sells at the next 09:15 open (stocks), or by stop / half at T1 /
T2 / 11:00 (NIFTY). Live filters that can be rebuilt: premium floor, theta <= 15% a day, realised volatility <= 60%,
40%-gap lot sizing on a Rs 5 lakh account with the lot size traded at the time, at most 4 stocks + 1 NIFTY a day.
"""
import math, sys
from datetime import date
from functools import reduce
from pathlib import Path
import numpy as np, pandas as pd
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).parents[1] / "backtest_intraday_1y")]
import fy, btst_download as B, sim_intraday as S
from src.scanners import strategy_rules as R

def grid(b, day):
    """{minute: (o, h, l, c, v)} for one day."""
    out = {}
    for x in b:
        t = pd.Timestamp(x[0], unit="s", tz="Asia/Kolkata")
        if str(t.date()) == day: out[t.hour * 60 + t.minute - 555] = x[1:6]
    return out

def implied(px, spot, K, t, side):
    lo, hi = 0.03, 3.0
    if px <= S.bs(spot, K, t, lo, side): return lo
    for _ in range(40):
        mid = (lo + hi) / 2
        if S.bs(spot, K, t, mid, side) < px: lo = mid
        else: hi = mid
    return mid

def build(df, exps, res, kind, min_dte=3):
    rows, why = [], {}
    for r in df.itertuples():
        x = res(r, exps, False, min_dte)
        if isinstance(x, str): why[x] = why.get(x, 0) + 1; continue
        sym, K, spot, e = x; b = fy.bars(sym, r.day, r.nxt, False, live=e > B.LAST)
        if not b: why["no candles"] = why.get("no candles", 0) + 1; continue
        g, n = grid(b, r.day), grid(b, r.nxt)
        pre = [m for m in g if 330 <= m < 345]; late = [m for m in g if 345 <= m <= 350]
        first = min((m for m in n if m <= 15), default=None)
        if not pre or not late or first is None: why["not trading at 15:00 or at the open"] = why.get("not trading at 15:00 or at the open", 0) + 1; continue
        ois = [int(v[6]) for v in b if len(v) > 6 and v[6]]; lot = reduce(math.gcd, ois) if ois else 0   # volumes have rounding noise before 2026
        px = g[min(late)][0]; t = S.t_days_at(date.fromisoformat(r.day), 345, date.fromisoformat(e)); iv = implied(px, spot, K, t, r.side)
        d, th, vg = S.greeks(spot, K, t, iv, r.side)
        buy2 = [g[m] for m in g if 360 <= m < 370]; p1520 = sum(v[3] * v[4] for v in buy2) / sum(v[4] for v in buy2) if buy2 and sum(v[4] for v in buy2) else None
        path = [(m, *n[m][:4]) for m in sorted(n) if m < 105]; o = n[first]
        o5 = [n[m] for m in n if first <= m < first + 5]
        rows.append(dict(day=r.day, nxt=r.nxt, sym=r.sym, side=r.side, kind=kind, score=r.score, pct=r.pct, rv=r.rv, c=sym, K=K, spot=spot, exp=e, dte=(date.fromisoformat(e) - date.fromisoformat(r.day)).days,
            hold=(date.fromisoformat(r.nxt) - date.fromisoformat(r.day)).days, wd=date.fromisoformat(r.day).weekday(), px=px, p1520=p1520, iv=iv, delta=d, theta=th, vega=vg, lot=lot,
            vol=sum(v[4] for m, v in g.items() if m < 345), open=o[0], open_c=o[3], v5=sum(v[3] * v[4] for v in o5) / max(sum(v[4] for v in o5), 1) if sum(v[4] for v in o5) else o[0], path=path, first=first, nopen=r.nopen))
    print(kind, "usable", len(rows), "of", len(df), "| left out:", why); return pd.DataFrame(rows)

if __name__ == "__main__":
    c = pd.read_csv(fy.OUT / "btst_candidates.csv"); k = sys.argv[1]
    if k == "NIFTY": out = build(B.nifty_slot(), B.expiry_list("NSE:NIFTY50-INDEX", False), B.resolve_nifty, "index")
    else: out = build(c[c.side == k], B.expiry_list("NSE:RELIANCE-EQ", False), B.resolve, "stock")
    out.to_pickle(fy.OUT / f"btst_picks_{k}.pkl")
