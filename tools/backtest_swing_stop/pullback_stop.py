"""TREND PULLBACK stop distance: 10-year test of the live detector with different stops.

Signals: the real detect_trend_pullback_setup (score >= 80) on daily candles, every weekday, at most one per
stock in 11 trading days, so every stop rule is tested on the same signals. Entry: next open, keeping the
detector's percentage distance. Targets: the live calculate_profit_targets. Exits as on the VM: whole position
at Target 1 / Target 2, stop on touch (a gap fills at the open), 10-day limit at the close. If a day touches both
stop and target the stop counts first (--target-first reverses that). Position = Rs1,000 risk / stop distance,
as live, so results are in R (1 R = Rs1,000) after 0.25% delivery charges.

Run:  python tools/backtest_swing_stop/pullback_stop.py [data folder] [--target-first]
"""
import contextlib
import io
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from historical_market_data.technical_indicator_calculator import add_technical_indicators  # noqa: E402
from swing_strategies.trend_pullback_detector import detect_trend_pullback_setup  # noqa: E402
from trade_selection.profit_target_calculator import calculate_profit_targets  # noqa: E402

HOLD, CHARGES = 10, 0.0025
SETTINGS = SimpleNamespace(minimum_candidate_score=80)


def tighter(c, a, s):                                   # the rule until 23-Dec-2026
    return max(s - 0.5 * a, c - 1.5 * a)


RULES = {
    "old: tighter of SMA20 / 1.5 ATR": tighter,
    "old, at least 1.0 ATR away": lambda c, a, s: min(tighter(c, a, s), c - 1.0 * a),
    "old, at least 2.5% away": lambda c, a, s: min(tighter(c, a, s), c * 0.975),
    "1.5 ATR": lambda c, a, s: c - 1.5 * a,
    "wider of SMA20 / 1.5 ATR": lambda c, a, s: min(s - 0.5 * a, c - 1.5 * a),
    "2.0 ATR": lambda c, a, s: c - 2.0 * a,
    "2.5 ATR": lambda c, a, s: c - 2.5 * a,
}


def load(path):
    df = pd.read_csv(path, header=None if path.read_text()[:1].isdigit() else 0)
    df = df.iloc[:, :6]
    df.columns = ["date", "open", "high", "low", "close", "volume"]
    df["date"] = pd.to_datetime(df["date"].astype(str).str[:10])
    return add_technical_indicators(df)


def signals(df):
    near = (df.close > df.sma50) & ((df.close / df.sma20 - 1).abs() <= 0.031)      # needed for a score of 80
    last = -99
    for i in [k for k in range(200, len(df) - HOLD - 1) if near.iloc[k]]:
        if i - last > HOLD and detect_trend_pullback_setup("X", df.iloc[i - 70:i + 1], SETTINGS):
            last = i
            yield i


def trade(df, i, stop_rule, target_first):
    row = df.iloc[i]
    c, a = float(row.close), float(row.atr14)
    pct = 1 - max(c * 0.90, min(stop_rule(c, a, float(row.sma20)), c * 0.99)) / c
    e = float(df.open.iloc[i + 1])
    sl = e * (1 - pct)
    tg = calculate_profit_targets(e, sl, atr=a)
    for d in range(1, HOLD + 1):
        o, h, low, cl = (float(df[x].iloc[i + d]) for x in ("open", "high", "low", "close"))
        hit = tg["target2"] if h >= tg["target2"] else tg["target1"] if h >= tg["target1"] else None
        stopped = low <= sl
        if stopped and not (target_first and hit):
            px, why = min(o, sl), "SL"
        elif hit:
            px, why = max(o, hit), "T"
        elif d == HOLD:
            px, why = cl, "TIME"
        else:
            continue
        return {"r": (px / e - 1 - CHARGES) / pct, "why": why, "days": d, "value": 1000 / pct, "pct": pct,
                "year": row.date.year}


def stats(rows):
    r = [x["r"] for x in rows]
    loss = -sum(x for x in r if x < 0)
    return {"n": len(r), "avg": st.mean(r), "pf": sum(x for x in r if x > 0) / loss if loss else 9.99,
            "win": 100 * sum(x > 0 for x in r) / len(r)}


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    folder = Path(args[0]) if args else ROOT.parent / "backtest_data_local" / "swing_hist10y_daily_vol"
    rows = defaultdict(list)
    files = [p for p in sorted(folder.glob("*_day_*.csv")) if not p.name.startswith("NIFTY")]
    for p in files:
        with contextlib.redirect_stdout(io.StringIO()):
            df = load(p)
        for i in signals(df):
            for name, rule in RULES.items():
                rows[name].append(trade(df, i, rule, "--target-first" in sys.argv))
    years = sorted({x["year"] for x in rows["1.5 ATR"]})
    mid = years[len(years) // 2]
    base = defaultdict(list)
    for x in rows["old: tighter of SMA20 / 1.5 ATR"]:
        base[x["year"]].append(x["r"])
    print(f"{len(files)} stocks, {len(rows['1.5 ATR'])} signals, {years[0]}-{years[-1]}; halves split at {mid}\n")
    print("| Stop rule | Avg R | PF | Win % | Stopped % | PF 1st half | PF 2nd half | Years better than old "
          "| Median stop | Largest position | Under 2% |\n|---|" + "---:|" * 10)
    for name, x in rows.items():
        s = stats(x)
        yr = defaultdict(list)
        for t in x:
            yr[t["year"]].append(t["r"])
        better = sum(st.mean(yr[y]) > st.mean(base[y]) for y in years)
        print(f"| {name} | {s['avg']:+.3f} | {s['pf']:.2f} | {s['win']:.0f} | "
              f"{100 * sum(t['why'] == 'SL' for t in x) / len(x):.0f} | {stats([t for t in x if t['year'] < mid])['pf']:.2f} | "
              f"{stats([t for t in x if t['year'] >= mid])['pf']:.2f} | {better}/{len(years)} | "
              f"{100 * st.median(t['pct'] for t in x):.2f}% | Rs{max(t['value'] for t in x):,.0f} | "
              f"{100 * sum(t['pct'] < 0.02 for t in x) / len(x):.0f}% |")


if __name__ == "__main__":
    main()
