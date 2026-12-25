"""5-year replay of the live swing scan on NSE's official daily data, and the same replay on Zerodha Kite daily data.

Uses the project's own detectors, ranker, position sizing, target and money-limit code. Every Monday that traded:
top 100 stocks by 20-day turnover -> setups with score 80+ (88+ when NIFTY is weak at 09:32) -> max 2 per sector ->
Rs1 lakh total limit. Entry at Monday's open. Exits follow the VM's monitor: whole position at Target 1 / Target 2,
stop on touch (a gap below fills at the open), or the close after 10 weekdays. Stop first if a day touches both.
Two versions of the signal:
  full   last completed candle (normally Friday's)
  live   adds Monday's unfinished candle, as Kite returns it at 09:32: price = open, volume = 8% of the 20-day average
Not modelled: the news / results filter and slippage. Charges 0.25% per round trip.

Run:  python tools/backtest_nse_swing/backtest.py [NSE] [Kite]     (about 90 seconds per source)
"""
import contextlib
import csv
import gzip
import io
import json
import pickle
import random
import statistics as st
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from historical_market_data.technical_indicator_calculator import add_technical_indicators  # noqa: E402
from swing_strategies.swing_setup_engine import generate_setup_candidates  # noqa: E402
from trade_selection.swing_candidate_ranker import rank_trade_candidates  # noqa: E402
from trade_selection.swing_scan_limits import fit_to_capital  # noqa: E402

DATA = ROOT.parent / "backtest_data_local" / "nse_eod"
MINUTES = ROOT.parent / "backtest_local" / "v16" / "cache"
CAPITAL, CHARGES, HOLD, WINDOW, PARTIAL_VOL = 100_000, 0.0025, 10, 150, 0.08
O, H, L, C, V = range(5)


def settings(score):
    return SimpleNamespace(minimum_candidate_score=score, minimum_stock_price=20, maximum_stock_price=999999,
                           max_position_fraction=0.35, initial_capital=CAPITAL, risk_per_trade=0.01)


def not_a_stock(sym, etfs):
    return "-" in sym or sym in etfs or sym.endswith("NAV") or any(x in sym for x in ("BEES", "ETF", "GILT", "GSEC", "SGB"))


def load(source):
    if source == "NSE":
        df = pd.read_parquet(DATA / "adjusted.parquet")
        df["eq"] = df.series == "EQ"
    else:
        df = pd.read_csv(DATA / "kite_daily.csv", names=["symbol", "date", "open", "high", "low", "close", "volume"])
        df["date"], df["eq"] = pd.to_datetime(df.date), True
    etfs = set(pd.read_csv(DATA / "eq_etfseclist.csv", encoding="latin-1").iloc[:, 0].str.strip())
    out = {}
    for sym, g in df.groupby("symbol"):
        if len(g) >= 80 and not not_a_stock(sym, etfs):
            g = g.sort_values("date")
            out[sym] = (g.date.to_numpy("datetime64[D]"), g[["open", "high", "low", "close", "volume"]].to_numpy(float), g["eq"].to_numpy())
    return out


def scan_symbol(job):
    """All setups of one stock on the Mondays when it is in the top 100. job: sym, dates, bars, [row index of Monday], mode"""
    sym, dates, bars, rows, mode = job
    found = []
    for i in rows:
        w = bars[max(0, i - WINDOW):i]
        if mode == "live":
            o = bars[i, O]
            w = np.vstack([w, [o, o, o, o, PARTIAL_VOL * bars[i - 20:i, V].mean()]])
        if len(w) < 60:
            continue
        with contextlib.redirect_stdout(io.StringIO()):
            f = add_technical_indicators(pd.DataFrame(w, columns=["open", "high", "low", "close", "volume"]))
            found += [(dates[i], i, c) for c in generate_setup_candidates({sym: f}, settings(80))]
    return found


def scan(frames, mondays, mode, pool):
    value = defaultdict(list)
    for sym, (d, b, eq) in frames.items():
        tv = pd.Series(b[:, C] * b[:, V]).rolling(20).mean().to_numpy()
        pos = np.searchsorted(d, mondays)
        for m, i in zip(mondays, pos):
            # last candle must be recent, and the stock must trade that Monday
            if 60 <= i < len(d) and d[i] == m and eq[i] and (m - d[i - 1]).astype(int) <= 6 and b[i - 1, C] >= 20 and tv[i - 1] >= 1e7:
                value[m].append((tv[i - 1], sym, int(i)))
    rows, universe = defaultdict(list), {}
    for m, x in value.items():
        top = sorted(x, reverse=True)[:100]
        universe[m] = {s for _, s, _ in top}
        for _, s, i in top:
            rows[s].append(i)
    jobs = [(s, frames[s][0], frames[s][1], r, mode) for s, r in rows.items()]
    out = defaultdict(list)
    for part in pool.map(scan_symbol, jobs, chunksize=4):
        for m, i, c in part:
            out[m].append((i, c))
    return out, universe


def nifty_table():
    """date -> (previous close, open, price at 09:32 or None)"""
    idx = {}
    for p in sorted((DATA / "indices").glob("*.csv")):
        with open(p, encoding="latin-1") as f:
            for r in csv.reader(f):
                if r and r[0].strip().lower() == "nifty 50":
                    idx[np.datetime64(p.stem)] = (float(r[2]), float(r[5]))
    at = {}
    for p in MINUTES.glob("256265_*.csv.gz"):
        if p.name[7:11] < "2021" and p.name[16:20] < "2021":
            continue
        for line in gzip.open(p, "rt"):
            if line[11:16] == "09:32":
                at[np.datetime64(line[:10])] = float(line.split(",")[1])
    days = sorted(idx)
    return {d: (idx[a][1], idx[d][0], at.get(d), idx[d][1]) for a, d in zip(days, days[1:])}


def weak(n):
    prev, op, px, _ = n
    px = px or op
    return not (px / prev - 1 >= 0.0025 and px >= op) and (px / prev - 1 <= -0.004 or px < op)


def exit_trade(d, b, i, e, sl, t1, t2, target_first=False):
    for k in range(i, len(d)):
        o, h, l, c, _ = b[k]
        el = int(np.busday_count(d[i], d[k]))
        if k == i:                                   # entry day: the monitor only looks at the 15:20 price
            if c >= t1:
                return k, c if c < t2 else t2, "TARGET"
            if c <= sl:
                return k, c, "STOP"
            continue
        hit = t2 if h >= t2 else t1 if h >= t1 else None
        if l <= sl and not (target_first and hit):
            return k, min(o, sl), "STOP"
        if hit:
            return k, hit, "TARGET"
        if el >= HOLD:
            return k, c, "TIME"
    return len(d) - 1, b[-1, C], "OPEN" if d[-1] >= np.datetime64("2026-12-24") else "DELISTED"


def simulate(frames, signals, mondays, nifty, sector, limits=True, weak_rule=True, target_first=False, cost=CHARGES):
    trades, open_ = [], []
    for m in mondays:
        open_ = [t for t in open_ if t["exit_date"] >= m]
        bar = 88 if weak_rule and m in nifty and weak(nifty[m]) else 80
        cands, idx = [], {}
        for i, c in signals.get(m, []):
            c = dict(c)
            e = float(frames[c["symbol"]][1][i, O])
            c["stop_loss"], c["entry"] = e * c["stop_loss"] / c["entry"], e
            idx[c["symbol"]] = i
            cands.append(c)
        with contextlib.redirect_stdout(io.StringIO()):
            ranked = rank_trade_candidates(cands, settings(bar))
        ranked = [c for c in ranked if c["quantity"] > 0]
        if limits:
            n, keep = defaultdict(int), []
            for c in ranked:
                s = sector(c["symbol"])
                if s and n[s] >= 2:
                    continue
                n[s] += 1
                keep.append(c)
            ranked, _ = fit_to_capital(keep, open_, CAPITAL)
        held = {t["symbol"] for t in open_}
        for c in ranked:
            s = c["symbol"]
            if s in held:
                continue
            d, b, _ = frames[s]
            i, e = idx[s], c["entry"]
            k, px, why = exit_trade(d, b, i, e, c["stop_loss"], c["target_1"], c["target_2"], target_first)
            q = c["quantity"]
            t = {"symbol": s, "setup": c["setup"], "score": c["score"], "date": m, "exit_date": d[k], "entry_price": e, "quantity": q,
                 "stop": c["stop_loss"], "t1": c["target_1"], "exit": px, "why": why, "net": q * (px - e) - cost * q * e,
                 "ret": 100 * (px / e - 1 - cost)}
            trades.append(t)
            open_.append(t)
    return trades


def stats(t):
    if not t:
        return dict(n=0, win=0, pf=0, net=0, avg=0, ret=0, dd=0)
    net = [x["net"] for x in t]
    loss = -sum(x for x in net if x < 0)
    eq = np.cumsum([x["net"] for x in sorted(t, key=lambda x: x["exit_date"])])
    return dict(n=len(t), win=100 * sum(x > 0 for x in net) / len(t), pf=sum(x for x in net if x > 0) / loss if loss else 9.99,
                net=sum(net), avg=st.mean(net), ret=st.mean(x["ret"] for x in t), dd=float((eq - np.maximum.accumulate(np.r_[0, eq])[1:]).min()))


def ci(t, n=2000):
    """90% range of the average return per trade, resampling whole weeks."""
    wk = defaultdict(list)
    for x in t:
        wk[x["date"]].append(x["ret"])
    wk, rnd = list(wk.values()), random.Random(7)
    a = sorted(st.mean(v for w in rnd.choices(wk, k=len(wk)) for v in w) for _ in range(n))
    return a[int(n * .05)], a[int(n * .95)]


def row(name, t):
    s = stats(t)
    return f"| {name} | {s['n']} | {s['win']:.0f}% | {s['pf']:.2f} | {s['net']:+,.0f} | {s['avg']:+,.0f} | {s['ret']:+.2f}% | {s['dd']:,.0f} |"


HEAD = "| Test | Trades | Win | PF | Net Rs | Avg Rs | Avg return | Worst fall Rs |\n|---|---:|---:|---:|---:|---:|---:|---:|"


def main():
    with contextlib.redirect_stdout(io.StringIO()):
        from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector
    nifty = nifty_table()
    sources = sys.argv[1:] or ["NSE", "Kite"]
    result = {}
    with ProcessPoolExecutor(8) as pool:
        for src in sources:
            frames = load(src)
            cal = sorted(nifty)
            mondays = np.array([d for d in cal if pd.Timestamp(d).weekday() == 0 and d > cal[60]])
            print(f"\n## {src}: {len(frames)} stocks, Mondays {mondays[0]} to {mondays[-1]} ({len(mondays)}), "
                  f"weak-NIFTY Mondays {sum(weak(nifty[m]) for m in mondays)}, without a 09:32 price {sum(nifty[m][2] is None for m in mondays)}")
            print(HEAD)
            for mode in ("full", "live"):
                sig, uni = scan(frames, mondays, mode, pool)
                run = lambda **k: simulate(frames, sig, mondays, nifty, get_stock_sector, **k)  # noqa: E731
                base = run()
                allsig = run(limits=False)
                result[src, mode] = dict(base=base, all=allsig, sig=sig, uni=uni)
                print(row(f"**{mode}: live rules**", base))
                print(row(f"{mode}: no weak-NIFTY rule", run(weak_rule=False)))
                print(row(f"{mode}: target first if both touched", run(target_first=True)))
                print(row(f"{mode}: + 0.2% slippage", run(cost=CHARGES + .002)))
                print(row(f"{mode}: every signal, no money limit", allsig))
                print(row(f"{mode}: every signal, no weak rule", run(limits=False, weak_rule=False)))
                for s in sorted({x["setup"] for x in allsig}):
                    print(row(f"{mode}: every signal, {s}", [x for x in allsig if x["setup"] == s]))
                for y in range(2022, 2027):
                    print(row(f"{mode}: live rules {y}", [x for x in base if str(x["date"])[:4] == str(y)]))
                for nm, t in (("live rules", base), ("every signal", allsig)):
                    if len(t) > 5:
                        lo, hi = ci(t)
                        print(f"\n{mode} {nm}: average return per trade 90% range {lo:+.2f}% to {hi:+.2f}%; exits",
                              {w: sum(x["why"] == w for x in t) for w in ("TARGET", "STOP", "TIME", "OPEN", "DELISTED")}, "\n")
    d = [x for x in sorted(nifty) if x >= mondays[0]]
    print(f"\nNIFTY over the same period: {100 * (nifty[d[-1]][3] / nifty[d[0]][1] - 1):+.1f}%")
    pickle.dump(result, open(DATA / f"result_{"_".join(sources)}.pkl", "wb"))


if __name__ == "__main__":
    main()
