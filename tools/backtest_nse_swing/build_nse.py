"""Turn the raw NSE daily files into one split/bonus/demerger-adjusted table (nse_eod/adjusted.parquet).

Renamed symbols are joined under the newest name. A factor is applied only when the ex-date price gap agrees with it.
"""
import json
import re
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

OUT = Path(__file__).resolve().parents[3] / "backtest_data_local" / "nse_eod"
COLS = {"SYMBOL": "symbol", "SERIES": "series", "OPEN_PRICE": "open", "HIGH_PRICE": "high", "LOW_PRICE": "low",
        "CLOSE_PRICE": "close", "TTL_TRD_QNTY": "volume", "TURNOVER_LACS": "lacs"}


def read(path):
    df = pd.read_csv(path, skipinitialspace=True)
    df.columns = df.columns.str.strip()
    # NSE also answers for holidays and weekends, with another day's data: keep only files dated as named
    if pd.to_datetime(df["DATE1"].iloc[0], format="%d-%b-%Y") != pd.Timestamp(path.stem):
        return None
    df = df[list(COLS)].rename(columns=COLS)
    df["symbol"], df["series"] = df.symbol.astype(str).str.strip(), df.series.astype(str).str.strip()
    df = df[df.series.isin(["EQ", "BE", "BZ"])].copy()
    df["date"] = pd.Timestamp(path.stem)
    for c in ("open", "high", "low", "close", "volume", "lacs"):
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    return df


def renames():
    text = (OUT / "symbolchange.csv").read_bytes().decode("latin-1")
    out = []
    for line in text.splitlines()[1:]:
        p = [x.strip() for x in line.rsplit(",", 3)]
        d = pd.to_datetime(p[-1], format="%d-%b-%Y", errors="coerce") if len(p) == 4 else pd.NaT
        if pd.notna(d) and d >= pd.Timestamp("2021-12-01"):
            out.append((d, p[1], p[2]))
    return sorted(out)


def factor(subject):
    s, f = subject.lower(), 1.0
    if "ncrps" in s or "debenture" in s:
        return 1.0
    m = re.search(r"bonus\D*(\d+)\s*:\s*(\d+)", s)
    if m:
        a, b = int(m[1]), int(m[2])
        f *= b / (a + b)
    if re.search(r"split|sub-?div|consolidation", s):
        m = re.search(r"from\s+r[se]\.?\s*([\d.]+).*?to\s+r[se]\.?\s*([\d.]+)", s)
        if m:
            f *= float(m[2].strip(".")) / float(m[1].strip("."))
    return f


def main():
    files = sorted((OUT / "stocks").glob("*.csv"))
    with ProcessPoolExecutor(8) as ex:
        got = [x for x in ex.map(read, files, chunksize=20) if x is not None]
    df = pd.concat(got, ignore_index=True)
    index_days = {p.stem for p in (OUT / "indices").glob("*.csv")}
    stock_days = {f"{d:%Y-%m-%d}" for d in df.date.unique()}
    print("days with index file but no valid stock file:", sorted(index_days - stock_days))
    print("days with stock file but no index file:", sorted(stock_days - index_days))
    df = df.dropna(subset=["open", "high", "low", "close"])
    df = df[(df.close > 0) & (df.open > 0) & (df.low > 0)]
    ren = renames()
    for d, old, new in ren:
        df.loc[(df.symbol == old) & (df.date < d), "symbol"] = new
    df = df.sort_values("volume").drop_duplicates(["symbol", "date"], keep="last").sort_values(["symbol", "date"])

    acts = defaultdict(set)
    for a in json.loads((OUT / "corporate_actions.json").read_text()):
        ex = pd.to_datetime(a["exDate"], format="%d-%b-%Y", errors="coerce")
        if pd.isna(ex):
            continue
        sym, subj = a["symbol"].strip(), a["subject"].strip()
        for d, old, new in ren:
            if sym == old and ex < d:
                sym = new
        f = factor(subj)
        dem = bool(re.search("demerg|scheme of arrangement", subj, re.I)) and f == 1.0 and "ncrps" not in subj.lower()
        if f != 1.0 or dem:
            acts[sym].add((ex, "demerger" if dem else subj, f))

    applied, rejected, parts = [], [], []
    for sym, g in df.groupby("symbol", sort=False):
        g = g.reset_index(drop=True)
        by_day = defaultdict(lambda: [1.0, False, []])
        for ex, subj, f in acts.get(sym, ()):
            by_day[ex][0] *= f
            by_day[ex][1] |= subj == "demerger"
            by_day[ex][2].append(subj)
        for ex, (f, dem, subj) in sorted(by_day.items()):
            k = int(g.date.searchsorted(ex))
            if k == 0 or k >= len(g):
                continue
            gap = raw_gap = g.open[k] / g.close[k - 1]
            if dem and f == 1.0:
                if gap > 0.97:
                    continue
                f = gap
            elif not 0.7 < raw_gap / f < 1.4:
                rejected.append((sym, str(ex.date()), subj, round(raw_gap, 3), round(f, 3)))
                continue
            g.loc[: k - 1, ["open", "high", "low", "close"]] *= f
            g.loc[: k - 1, "volume"] /= f
            applied.append((sym, str(ex.date()), subj, round(raw_gap, 3), round(f, 3)))
        parts.append(g)
    adj = pd.concat(parts, ignore_index=True)
    adj.to_parquet(OUT / "adjusted.parquet", index=False)
    (OUT / "adjustments.json").write_text(json.dumps({"applied": applied, "rejected": rejected}, indent=0))

    adj["prev"] = adj.groupby("symbol").close.shift()
    adj["avg_lacs"] = adj.groupby("symbol").lacs.transform(lambda s: s.rolling(20, min_periods=20).mean())
    odd = adj[(adj.avg_lacs > 5000) & ((adj.open / adj.prev < 0.75) | (adj.open / adj.prev > 1.35))]
    print(f"{len(files)} days {files[0].stem}..{files[-1].stem}, {adj.symbol.nunique()} symbols, {len(adj):,} rows")
    print(f"adjustments applied {len(applied)}, rejected {len(rejected)}")
    print("rejected:", rejected[:30])
    print("unexplained gaps in liquid stocks:\n", odd[["symbol", "date", "prev", "open", "close"]].to_string())
    top = adj[adj.avg_lacs >= 1000].copy()
    top["rk"] = top.groupby("date").avg_lacs.rank(ascending=False)
    syms = sorted(top[top.rk <= 170].symbol.unique())
    (OUT / "kite_symbols.txt").write_text("\n".join(syms))
    print(len(syms), "symbols ever in the top 170 by 20-day turnover -> kite_symbols.txt")


if __name__ == "__main__":
    main()
