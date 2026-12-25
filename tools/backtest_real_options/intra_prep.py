"""Spot price at the signal minute for every trade of the live intraday rules (5-year replay) -> intra_trades.csv"""
import glob, pickle, sys
import pandas as pd
sys.path.insert(0, "../backtest_intraday_1y")
from sim_intraday import safe
D = "D:/NiftyScanner/backtest_data_local/"
rows = [dict(t, src="intraday_1y" if "Dec25" in f else "intraday_hist") for f in sorted(glob.glob("D:/NiftyScanner/backtest_local/intraday_stop_study/st_*.pkl")) for t in pickle.load(open(f, "rb"))["live"]]
df = pd.DataFrame(rows); df["day"] = df.day.astype(str); out = []
for (src, sym), g in df.groupby(["src", "sym"]):
    fs = [p for p in glob.glob(f"{D}{src}/minute/{safe(sym)}_*.csv.gz") if p.replace("\\", "/").split("/")[-1][len(safe(sym)) + 1:][:8].isdigit()]
    b = pd.concat([pd.read_csv(p, usecols=["date", "open", "close"]) for p in fs]); b["d"] = b.date.str[:10]; b = b[b.d.isin(set(g.day))]
    b["m"] = b.date.str[11:13].astype(int) * 60 + b.date.str[14:16].astype(int) - 555; b = b.sort_values(["d", "m"])
    o = b.drop_duplicates(["d", "m"]).set_index(["d", "m"]).open; c = b.groupby("d").close.last()
    for r in g.itertuples(index=False): out.append(dict(r._asdict(), ltp=o.get((r.day, r.m)), kclose=c.get(r.day)))
x = pd.DataFrame(out).rename(columns={"opt": "side"}); x.to_csv(D + "fyers_options/intra_trades.csv", index=False)
print(len(x), x.ltp.isna().sum(), x.day.min(), x.day.max(), round(x.net.sum()))
