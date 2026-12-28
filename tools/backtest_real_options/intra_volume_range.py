"""Published ideas on our own picks: unusual volume ("stocks in play") and opening-range breakout, on real option prices.
rvol = shares traded up to the scan / average of the same minutes on the previous 14 days; or = beyond the 09:15-09:29 high (CE) or low (PE).
python intra_volume_range.py   (first run builds intra_features.csv)"""
import glob, sys
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
D = "D:/NiftyScanner/backtest_data_local/"; F = D + "fyers_options/intra_features.csv"
def one(a):
    src, sym, need = a
    sys.path.insert(0, "../backtest_intraday_1y"); from sim_intraday import safe
    fs = [p for p in glob.glob(f"{D}{src}/minute/{safe(sym)}_*.csv.gz") if p.replace("\\", "/").split("/")[-1][len(safe(sym)) + 1:][:8].isdigit()]
    b = pd.concat([pd.read_csv(p, usecols=["date", "high", "low", "close", "volume"]) for p in fs]).drop_duplicates("date").sort_values("date")
    b["d"] = b.date.str[:10]; b["m"] = b.date.str[11:13].astype(int) * 60 + b.date.str[14:16].astype(int) - 555; b = b[b.m < 95]; out = []
    r = b[b.m < 15].groupby("d").agg(hi=("high", "max"), lo=("low", "min"), n=("m", "size"))
    for m in {x[1] for x in need}:
        g = b[b.m < m].groupby("d").agg(v=("volume", "sum"), c=("close", "last")); g["avg"] = g.v.shift(1).rolling(14, min_periods=10).mean(); g = g.join(r)
        out += [(d, sym, m, g.v[d] / g.avg[d], g.c[d], g.hi[d], g.lo[d]) for d, mm in need if mm == m and d in g.index]
    return out
if __name__ == "__main__":
    import intra_real as I, os
    P = [p for p in I.load() if p["m"] <= 95]; need = {}
    for p in P: need.setdefault((p["src"], p["sym"]), set()).add((p["day"], p["m"]))
    if not os.path.exists(F):
        with ProcessPoolExecutor(6) as ex: rows = [x for z in ex.map(one, [(*k, sorted(v)) for k, v in need.items()], chunksize=4) for x in z]
        pd.DataFrame(rows, columns="day sym m rvol c hi lo".split()).to_csv(F, index=False)
    f = {(a.day, a.sym, a.m): a for a in pd.read_csv(F).itertuples()}
    for p in P:
        a = f.get((p["day"], p["sym"], p["m"])); p["rv"] = a.rvol if a else np.nan; p["or"] = bool(a and (a.c > a.hi if p["side"] == "CE" else a.c < a.lo))
    mv = lambda p: abs(p["pct"]); ok = [p for p in P if p["rv"] == p["rv"]]; print("picks", len(P), "with volume history", len(ok), "median rvol", round(np.median([p["rv"] for p in ok]), 2))
    T = {"live rules (4%)": lambda p: mv(p) >= 4, "4% + range break": lambda p: mv(p) >= 4 and p["or"], "4%, no range break": lambda p: mv(p) >= 4 and not p["or"],
         **{f"4% + rvol>={x}": (lambda p, x=x: mv(p) >= 4 and p["rv"] >= x) for x in (1.5, 2, 3, 5)}, "4%, rvol<2": lambda p: mv(p) >= 4 and p["rv"] < 2,
         "3% + rvol>=2": lambda p: p["rv"] >= 2, "3% + rvol>=3": lambda p: p["rv"] >= 3, "3% + rvol>=3 + range break": lambda p: p["rv"] >= 3 and p["or"], "4% + rvol>=2 + range break": lambda p: mv(p) >= 4 and p["rv"] >= 2 and p["or"]}
    for n, g in T.items():
        R = I.run(ok, g, tgt=2); print("==", n)
        I.stat("  all 5 years", R); I.stat("  Dec21-Nov24", [r for r in R if r[0] < "2024-12-01"]); I.stat("  Dec24-Dec26", [r for r in R if r[0] >= "2024-12-01"]); I.stat("  1% per fill", I.run(ok, g, tgt=2, slip=.01))
