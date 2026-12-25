"""Where NSE and Kite disagree: raw prices around the event, dividend adjustment, and trade-by-trade matching."""
import json
import pickle

import pandas as pd

import backtest as B

D = B.DATA
EVENTS = [("CCAVENUE", "2026-10-19"), ("SIEMENS", "2025-04-07"), ("STAR", "2024-12-06"), ("ABFRL", "2025-05-22"),
          ("HERITGFOOD", "2023-01-20"), ("STLTECH", "2025-04-24"), ("VEDL", "2026-04-30"), ("ALLCARGO", "2025-11-12"),
          ("RAYMOND", "2025-05-14"), ("NMDC", "2022-10-27"), ("PNBHOUSING", "2023-04-05"), ("ITC", "2025-01-06"), ("RELIANCE", "2023-07-20")]


def around(df, s, d):
    x = df[df.symbol == s].sort_values("date")
    a, b = x[x.date < d].tail(1), x[x.date >= d].head(1)
    return [(f"{r.date:%d%b%y}", round(r.close, 2) if i == 0 else round(r.open, 2)) for i, r in enumerate([*a.itertuples(), *b.itertuples()])]


def main():
    k = pd.read_csv(D / "kite_daily.csv", names=["symbol", "date", "open", "high", "low", "close", "volume"], parse_dates=["date"])
    n = pd.read_parquet(D / "adjusted.parquet")
    acts = json.loads((D / "corporate_actions.json").read_text())
    print("previous close -> open.  NSE adjusted | Kite | NSE actions near the date")
    for s, d in EVENTS:
        near = [(a["exDate"], a["subject"][:45]) for a in acts if a["symbol"] == s and abs((pd.to_datetime(a["exDate"], format="%d-%b-%Y", errors="coerce") - pd.Timestamp(d)).days) < 6]
        print(s, d, "|", around(n, s, d), "|", around(k, s, d), "|", near)
    for s in ("INFY", "COALINDIA", "HEROMOTOCO", "ITC"):
        m = n[n.symbol == s].merge(k[k.symbol == s], on="date", suffixes=("", "_k"))
        r = m.close_k / m.close
        print(s, "Kite level changes at", [f"{x.date():%d%b%y}" for x in m[r.diff().abs() > .002].date], "| dividends",
              [(a["exDate"], a["subject"][:40]) for a in acts if a["symbol"] == s and "ividend" in a["subject"]])
    r1, r2 = pickle.load(open(D / "result_NSE.pkl", "rb")), pickle.load(open(D / "result_Kite.pkl", "rb"))
    for mode in ("full", "live"):
        for kind in ("all", "base"):
            a, b = ({(t["symbol"], t["date"]): t for t in r[src, mode][kind]} for r, src in ((r1, "NSE"), (r2, "Kite")))
            c = a.keys() & b.keys()
            same = sum(a[x]["why"] == b[x]["why"] and abs(a[x]["ret"] - b[x]["ret"]) < .5 for x in c)
            print(mode, kind, "NSE", len(a), "Kite", len(b), "in both", len(c), "same exit and return", same, "| only NSE:", sorted({x[0] for x in a.keys() - b.keys()})[:14])


if __name__ == "__main__":
    main()
