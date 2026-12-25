"""15:00 BTST movers for every day since Dec-2021 from Kite minute candles (live rules: move >= 1.2%, top/bottom 25% of
the range, volume >= 200k, price >= 80; score as live). One row per stock-day with the next session's first prices."""
import json, sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).parents[1] / "backtest_intraday_1y"))
import sim_intraday as S
D = Path("D:/NiftyScanner/backtest_data_local")

def one(sym):
    out = []
    for root in (D / "intraday_hist", D / "intraday_1y"):
        df = S.load_minutes(root / "minute", sym); dp = root / "day" / f"{S.safe(sym)}.csv.gz"
        if df.empty or not dp.exists(): continue
        dd = pd.read_csv(dp); dd["d"] = dd.date.str[:10]; c = dd.set_index("d").close.astype(float)
        pc = c.shift(1); rv = (np.log(c / c.shift(1)).rolling(20).std() * np.sqrt(252) * 100).shift(1)
        df["d"] = df.date.dt.strftime("%Y-%m-%d"); df["m"] = df.date.dt.hour * 60 + df.date.dt.minute - 555
        g = {d: x for d, x in df[(df.m >= 0) & (df.m < 375)].groupby("d")}; days = sorted(g)
        for d, nx in zip(days, days[1:]):
            x = g[d][g[d].m < 345]; p = pc.get(d)
            if x.empty or not p or p != p: continue
            ltp, vol, hi, lo = float(x.close.iloc[-1]), float(x.volume.sum()), x.high.max(), x.low.min()
            pct = (ltp - p) / p * 100; pos = (ltp - lo) / (hi - lo) * 100 if hi > lo else 50.0
            side = "CE" if pct >= 1.2 and pos >= 75 else "PE" if pct <= -1.2 and pos <= 25 else None
            if side is None or ltp < 80 or vol < 200000: continue
            y = g[nx]; r = rv.get(d)
            out.append((d, nx, sym, side, int(min(95, 70 + abs(pct) * 5 + (5 if vol >= 5e5 else 0))), pct, ltp, r, float(c.get(d, np.nan)),
                        float(y.open.iloc[0]), int(y.m.iloc[0]), root.name))
    return out
if __name__ == "__main__":
    u = sorted({s for r in ("intraday_hist", "intraday_1y") for s in json.loads((D / r / "universe.json").read_text())} - {"NIFTY 50", "INDIA VIX"})
    if len(sys.argv) > 1: u = u[:int(sys.argv[1])]
    with ProcessPoolExecutor(6) as ex: rows = [r for x in ex.map(one, u, chunksize=4) for r in x]
    df = pd.DataFrame(rows, columns="day nxt sym side score pct ltp rv kclose nopen nopen_m src".split())
    df = df[df.score >= 86].assign(a=lambda t: t.pct.abs()).sort_values(["day", "side", "score", "a"], ascending=[1, 1, 0, 0])
    df = df.drop_duplicates(["day", "sym"]); df = df[df.groupby(["day", "side"]).cumcount() < 6]
    if len(sys.argv) == 1: df.to_csv(D / "fyers_options" / "btst_candidates.csv", index=False)
    print(len(u), "stocks,", df.day.nunique(), "days", df.day.min(), df.day.max(), df.side.value_counts().to_dict(), df.groupby(["day","side"]).size().describe()[["mean","max"]].to_dict())
