"""Swing trade maximum holding period: 5 / 7 / 10 / 15 / 20 / 30 trading days.

Same exit rules as src/scanners/swing_trade_exit_monitor.py, checked once a day on daily candles:
  * Target 2 (high >= T2): everything still held is sold at T2.
  * Target 1 (high >= T1, first time): half sold at T1, stop moved to entry +0.5%.
  * Stop: close <= stop, or low <= stop and close <= stop +1%. Filled at the stop, or at the
    close if the close is lower (a gap through the stop).
  * Time limit: after N trading days the rest is sold at that day's close.
  Same-day order follows the monitor: T2, then T1, then the stop.
Stops and targets come from trade_selection (stop_loss_calculator / profit_target_calculator).

Part 1, real trades: every trade in database/active_swing_trades.json and closed_swing_trades.json,
re-run on Kite daily candles from its real entry, stop and targets.
Part 2, 10 years: 41 stocks (backtest_data/hist10y daily candles, no downloads), two setups like the
scanner's: a stage-2 breakout (new 20-day closing high above rising 50/200-day averages, within 8%
of the 52-week high; 2x ATR stop) and a trend pullback (uptrend, dip to the 20-day average, close
back above it; 1.5x ATR stop). Entry at the next open; one open trade per stock at a time, like
the registry. Run as is, every weekday is a signal day; the Monday-only table uses Friday signals.

Run on the VM from STOCK_SWING_V1_updated:  python tools/backtest_swing_hold/swing_hold.py
"""
from __future__ import annotations

import csv
import json
import statistics as st
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from trade_selection.profit_target_calculator import calculate_profit_targets  # noqa: E402
from trade_selection.stop_loss_calculator import calculate_adaptive_stop_loss  # noqa: E402

HOLDS = [5, 7, 10, 15, 20, 30]
CHARGES_PCT = 0.25          # delivery round trip: STT 0.1% x2, stamp, exchange, DP, GST (approx.)


def simulate(bars, i0, entry, sl, t1, t2, hold):
    """bars: list of (date, o, h, l, c). Entry fills on bars[i0] at `entry`; days counted after it.
    Returns (return % on the whole position after charges, days held, exit reason)."""
    half_done, stop, legs = False, sl, []
    for k in range(i0 + 1, len(bars)):
        days = k - i0
        _, o, h, l, c = bars[k]
        left = 0.5 if half_done else 1.0
        if h >= t2:
            legs.append((left, max(t2, o)))       # gap above T2 fills at the open
            return finish(legs, entry), days, "T2"
        if not half_done and h >= t1:
            legs.append((0.5, max(t1, o)))
            half_done, stop = True, entry * 1.005
            left = 0.5
        if c <= stop or (l <= stop and c <= stop * 1.01):
            legs.append((left, min(stop, c) if c < stop else stop))
            return finish(legs, entry), days, ("BE" if half_done else "SL")
        if days >= hold:
            legs.append((left, c))
            return finish(legs, entry), days, ("T1+TIME" if half_done else "TIME")
    return None                                     # not enough data yet


def finish(legs, entry):
    gross = sum(w * (px / entry - 1) * 100 for w, px in legs)
    return gross - CHARGES_PCT


def summary(rows):
    if not rows:
        return None
    rets = [r[0] for r in rows]
    days = [r[1] for r in rows]
    gp = sum(x for x in rets if x > 0)
    gl = -sum(x for x in rets if x < 0)
    return {"n": len(rows), "win": 100 * sum(1 for x in rets if x > 0) / len(rows), "avg": st.mean(rets),
            "median": st.median(rets), "pf": gp / gl if gl else float("inf"), "days": st.mean(days),
            "per_day": sum(rets) / sum(days), "total": sum(rets),
            "time_exit": 100 * sum(1 for r in rows if "TIME" in r[2]) / len(rows)}


def fmt_table(title, by_hold, note=""):
    out = [f"### {title}", ""] + ([note, ""] if note else [])
    out += ["| Max hold | Trades | Win % | Avg return | Median | PF | Avg days held | Return per day held | Closed by time limit |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for n in HOLDS:
        s = by_hold.get(n)
        if s:
            out.append(f"| {n} days | {s['n']:,} | {s['win']:.1f} | {s['avg']:+.2f}% | {s['median']:+.2f}% | {s['pf']:.2f} | "
                       f"{s['days']:.1f} | {s['per_day']:+.3f}% | {s['time_exit']:.0f}% |")
    return "\n".join(out) + "\n"


# ───────────────────────── Part 1: real trades ─────────────────────────
def real_trades():
    from src.scanners.options_data_provider import get_kite_client
    kite = get_kite_client()
    if kite is None:
        return "Part 1 skipped: no Kite session.\n", []
    db = ROOT / "database"
    trades = (json.load(open(db / "active_swing_trades.json"))["active_trades"]
              + json.load(open(db / "closed_swing_trades.json"))["closed_trades"])
    seen, uniq = set(), []
    for t in trades:                                 # a T1 partial leaves two records of one trade
        key = (t["symbol"], t["entry_date"])
        if key not in seen:
            seen.add(key)
            uniq.append(t)
    tokens = {i["tradingsymbol"]: i["instrument_token"] for i in kite.instruments("NSE")}
    rows = defaultdict(list)
    used = 0
    for t in uniq:
        tok = tokens.get(t["symbol"])
        if not tok:
            continue
        d0 = datetime.strptime(t["entry_date"], "%Y-%m-%d").date()
        raw = kite.historical_data(tok, d0, date.today(), "day")
        time.sleep(0.35)
        bars = [(b["date"].date() if hasattr(b["date"], "date") else b["date"], b["open"], b["high"], b["low"], b["close"])
                for b in raw]
        if not bars or bars[0][0] != d0:
            continue
        used += 1
        e = float(t["entry_price"])
        sl = float(t["stop_loss"])
        if sl >= e:                                  # stop already moved to entry +0.5%: T1 is normally 2R
            sl = e - (float(t["target_1"]) - e) / 2
        for n in HOLDS:
            res = simulate(bars, 0, e, sl, float(t["target_1"]), float(t["target_2"]), n)
            if res:
                rows[n].append(res)
    by = {n: summary(r) for n, r in rows.items()}
    note = (f"{used} real trades (entries {min(t['entry_date'] for t in uniq)} to {max(t['entry_date'] for t in uniq)}). "
            "A hold length only counts trades that have already had that many trading days, so longer "
            "limits have fewer, older trades.")
    return fmt_table("Part 1 · your real swing trades, re-run on real daily candles", by, note), rows


# ───────────────────────── Part 2: 10 years ─────────────────────────
def load_daily(path):
    out = []
    with open(path) as f:
        for r in csv.reader(f):
            try:
                out.append((datetime.fromisoformat(r[0][:19]).date(), float(r[1]), float(r[2]), float(r[3]), float(r[4])))
            except (ValueError, IndexError):
                continue
    return out


def sma(vals, n, i):
    return sum(vals[i - n + 1:i + 1]) / n if i >= n - 1 else None


def atr14(bars, i):
    if i < 15:
        return None
    trs = [max(bars[k][2] - bars[k][3], abs(bars[k][2] - bars[k - 1][4]), abs(bars[k][3] - bars[k - 1][4]))
           for k in range(i - 13, i + 1)]
    return sum(trs) / 14


def signals(bars):
    closes = [b[4] for b in bars]
    out = []
    for i in range(252, len(bars) - 1):
        c = closes[i]
        s20, s50, s200 = sma(closes, 20, i), sma(closes, 50, i), sma(closes, 200, i)
        s50_prev = sma(closes, 50, i - 10)
        a = atr14(bars, i)
        if not a or not s50_prev:
            continue
        hi252 = max(b[2] for b in bars[i - 251:i + 1])
        trend = c > s50 > s200 and s50 > s50_prev
        if trend and c >= max(closes[i - 19:i + 1]) and c >= hi252 * 0.92:
            out.append((i, "BREAKOUT", a, None))
        elif trend and bars[i][3] <= s20 * 1.005 and c > s20 and c < max(closes[i - 19:i + 1]) * 0.97:
            out.append((i, "PULLBACK", a, s50))
    return out


def ten_years(monday_only=False):
    rows = {n: [] for n in HOLDS}
    by_year = {n: defaultdict(list) for n in HOLDS}
    by_setup = {n: defaultdict(list) for n in HOLDS}
    files = sorted((ROOT.parent / "backtest_data" / "hist10y").glob("*_day_*.csv"))
    for path in files:
        if path.name.startswith("NIFTY"):
            continue
        bars = load_daily(path)
        sigs = signals(bars)
        for n in HOLDS:
            busy_until = -1
            for i, kind, a, support in sigs:
                if i <= busy_until:
                    continue
                if monday_only and bars[i][0].weekday() != 4:
                    continue
                e = bars[i + 1][1]
                try:
                    sl = calculate_adaptive_stop_loss(e, a, strategy_type=kind, support_level=support)["stop_loss"]
                    tg = calculate_profit_targets(e, sl, atr=a)
                except ValueError:
                    continue
                res = simulate(bars, i + 1, e, sl, tg["target1"], tg["target2"], n)
                if not res:
                    continue
                busy_until = i + 1 + res[1]
                rows[n].append(res)
                by_year[n][bars[i][0].year].append(res[0])
                by_setup[n][kind].append(res)
    return rows, by_year, by_setup


def main() -> int:
    parts = ["# Swing trade: how long to hold at most?", "",
             f"Live exit rules on daily candles; returns are per trade on the whole position, after ~{CHARGES_PCT}% "
             "delivery charges. 'Return per day held' is the average return divided by days the money was tied up: "
             "it measures how hard the capital works.", ""]
    p1, _ = real_trades()
    parts.append(p1)
    for monday, label in ((False, "every weekday signal"), (True, "Friday close signal, Monday entry (like the live scan)")):
        rows, by_year, by_setup = ten_years(monday)
        parts.append(fmt_table(f"Part 2 · 10 years, 41 stocks, {label}", {n: summary(r) for n, r in rows.items()}))
        if not monday:
            for kind in ("BREAKOUT", "PULLBACK"):
                parts.append(fmt_table(f"Part 2 · {kind.lower()} only", {n: summary(by_setup[n][kind]) for n in HOLDS}))
            years = sorted(by_year[10])
            head = "| Year | " + " | ".join(f"{n}d" for n in HOLDS) + " | best |"
            lines = ["### Average return per trade by year (every weekday signal)", "", head,
                     "|---|" + "---:|" * (len(HOLDS) + 1)]
            wins = defaultdict(int)
            for y in years:
                avgs = {n: st.mean(by_year[n][y]) for n in HOLDS if by_year[n][y]}
                best = max(avgs, key=avgs.get)
                wins[best] += 1
                lines.append(f"| {y} | " + " | ".join(f"{avgs.get(n, 0):+.2f}%" for n in HOLDS) + f" | {best}d |")
            lines += ["", "Years each limit was best: " + ", ".join(f"{n}d {wins[n]}" for n in HOLDS), ""]
            parts.append("\n".join(lines))
    out = ROOT.parent / "backtest_runs" / f"swing_hold_{datetime.now():%Y%m%d_%H%M}.md"
    out.write_text("\n".join(parts), encoding="utf-8")
    print("\n".join(parts))
    print(f"Report: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
