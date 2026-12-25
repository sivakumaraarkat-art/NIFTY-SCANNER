"""Candle-by-candle comparison of NSE's official daily data (adjusted by build_nse.py) with Zerodha Kite's daily data."""
import json

import numpy as np
import pandas as pd

from backtest import DATA, not_a_stock

PX = ["open", "high", "low", "close"]


def main():
    k = pd.read_csv(DATA / "kite_daily.csv", names=["symbol", "date", *PX, "volume"], parse_dates=["date"])
    etf = set(pd.read_csv(DATA / "eq_etfseclist.csv", encoding="latin-1").iloc[:, 0].str.strip())
    n = pd.read_parquet(DATA / "adjusted.parquet")
    want = [s for s in (DATA / "kite_symbols.txt").read_text().split() if not not_a_stock(s, etf)]
    n, k = n[n.symbol.isin(want)], k[k.symbol.isin(want)]
    have = set(k.symbol)
    print(f"stocks wanted {len(want)}, in Kite {len(have)}, missing from Kite: {sorted(set(want) - have)}")
    m = n.merge(k, on=["symbol", "date"], how="outer", suffixes=("", "_k"), indicator=True)
    m = m[m.symbol.isin(have)]
    print("candles in both / only NSE / only Kite:", *(int((m._merge == x).sum()) for x in ("both", "left_only", "right_only")))
    for side in ("left_only", "right_only"):
        x = m[m._merge == side]
        print(" ", side, "by symbol", x.symbol.value_counts().head(12).to_dict(), "| by date", x.date.dt.strftime("%Y-%m-%d").value_counts().head(5).to_dict())
    b = m[m._merge == "both"].copy()
    for c in PX:
        d = (b[c + "_k"] / b[c] - 1).abs()
        print(f"  {c:5}: within 0.1% {100 * (d < .001).mean():.2f}%, 0.1-1% {100 * ((d >= .001) & (d < .01)).mean():.2f}%, over 1% {100 * (d >= .01).mean():.2f}%")
    # daily moves do not depend on how far back an adjustment reaches
    b = b.sort_values(["symbol", "date"])
    g = b.groupby("symbol")
    dr = (g.close.pct_change() - g.close_k.pct_change()).abs()
    print(f"  daily % move of the close differs by more than 0.5 points: {int((dr > .005).sum())} of {len(b)}")
    print(b[dr > .03].assign(diff=dr)[["symbol", "date", "close", "close_k", "diff"]].sort_values("diff", ascending=False).head(25).to_string())
    v = (b.volume_k / b.volume - 1).abs()
    print(f"  volume within 1%: {100 * (v < .01).mean():.2f}%")
    b["ratio"] = b.close_k / b.close
    first = b.groupby("symbol").ratio.first()
    off = first[(first - 1).abs() > .01].sort_values()
    acts = {}
    for s, d, subj, *_ in json.loads((DATA / "adjustments.json").read_text())["applied"]:
        acts.setdefault(s, []).append((d, "/".join(subj)[:30]))
    print(f"stocks whose oldest candle differs by over 1%: {len(off)}")
    for s, r in off.items():
        print("  ", s, round(r, 3), acts.get(s))


if __name__ == "__main__":
    main()
