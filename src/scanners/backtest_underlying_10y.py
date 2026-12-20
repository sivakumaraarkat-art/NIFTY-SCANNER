"""10-year stress test of the intraday-options and BTST rules on Zerodha stock/index candles.

Zerodha does not serve candles for expired option contracts, so option premiums are
MODELLED: an at-the-money option priced with Black-Scholes from the underlying's real
15-minute Kite candles, its 20-day realised volatility as the implied volatility, and
a fixed time to expiry. This tests whether each RULE holds up across ten years of
market conditions; the rupee figures are estimates, not a replay of real fills.

Run on the Oracle VM (needs a live Kite session):

    python3 src/scanners/backtest_underlying_10y.py --years 10

Signals are simple proxies of the live scanners (the scanners' option-chain inputs
were never recorded for past years):
  * Intraday: first 15-minute close beyond the 09:15-09:45 opening range, in the
    direction of the day's move vs the previous close; one trade per symbol per day.
    Stop -20%, target +8% of premium (the medians of the live monitor's trades),
    flat by 15:15.
  * BTST: at 15:00, stock up/down >= 1.5% on the day and closing in the top/bottom
    quarter of its range -> CE/PE. NIFTY: old rule = trade in the day's direction;
    new rule = strategy_rules.index_btst_direction. Stop -15%, targets from
    strategy_rules.btst_targets, gap fills at the open, otherwise out at 11:00.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics as st
import sys
import time
from collections import defaultdict
from datetime import date, datetime, time as time_type, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.scanners import strategy_rules as R  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
ACCOUNT = 500000.0
INTRADAY_CAPITAL = 25000.0        # premium bought per intraday trade (live median ~Rs23k)
BTST_RISK_BUDGET = ACCOUNT * R.BTST_RISK_PCT_OF_ACCOUNT / 100.0
HALF_SPREAD = 0.005               # 0.5% slippage on each fill
RATE = 0.065
IV_MARKUP = 1.10                  # implied vol usually trades above realised
MIN_IV = 0.12
DTE_STOCK = 8                     # trading days to expiry (mid-month stock option)
DTE_INDEX = 3                     # trading days to expiry (weekly NIFTY option)
INTRADAY_SL, INTRADAY_T1 = 0.20, 0.08
BTST_SL = 0.15
BTST_EXIT_BY = time_type(11, 0)
FLAT_BY = time_type(15, 15)
_CUT = R.INTRADAY_ENTRY_CUTOFF
# (name, entry cutoff, time stop, stop %, target %)
VARIANTS = (
    ("A", None, False, INTRADAY_SL, INTRADAY_T1), ("B", _CUT, False, INTRADAY_SL, INTRADAY_T1),
    ("T", None, True, INTRADAY_SL, INTRADAY_T1), ("C", _CUT, True, INTRADAY_SL, INTRADAY_T1),
    ("G13.5/14", _CUT, True, 0.135, 0.14), ("G17/23", _CUT, True, 0.17, 0.23),
    ("G20/15", _CUT, True, 0.20, 0.15), ("G10/14", _CUT, True, 0.10, 0.14),
)

STOCKS = [
    "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "SBIN", "AXISBANK", "KOTAKBANK",
    "LT", "ITC", "BHARTIARTL", "HINDUNILVR", "BAJFINANCE", "MARUTI", "TATASTEEL",
    "SUNPHARMA", "M&M", "TITAN", "ASIANPAINT", "ULTRACEMCO", "WIPRO", "HCLTECH", "NTPC",
    "POWERGRID", "ONGC", "COALINDIA", "JSWSTEEL", "HINDALCO", "VEDL", "TECHM", "DRREDDY",
    "CIPLA", "BAJAJ-AUTO", "HEROMOTOCO", "EICHERMOT", "GRASIM", "ADANIPORTS",
    "INDUSINDBK", "BPCL", "TATAPOWER",
]
INDEX_TOKENS = {"NIFTY": 256265}


# ──────────────────────────────────────────────────────────────
# Kite data with a disk cache
# ──────────────────────────────────────────────────────────────
class Fetcher:
    CHUNK = {"15minute": 195, "day": 1900}

    def __init__(self, kite: Any, cache_dir: Path):
        self.kite = kite
        self.cache_dir = cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.calls = 0

    def _call(self, token: int, a: datetime, b: datetime, interval: str) -> list:
        for attempt in range(5):
            try:
                time.sleep(0.36)
                self.calls += 1
                return self.kite.historical_data(token, a, b, interval)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                if "Too many requests" in msg or "timed out" in msg.lower():
                    time.sleep(2.0 * (attempt + 1))
                    continue
                print(f"   ! {token} {a:%Y-%m-%d} {interval}: {msg[:120]}")
                return []
        return []

    def bars(self, name: str, token: int, start: date, end: date, interval: str) -> list[tuple]:
        safe = name.replace("&", "_").replace("-", "_")
        path = self.cache_dir / f"{safe}_{interval}_{start:%Y%m%d}_{end:%Y%m%d}.csv"
        if path.exists():
            with path.open() as fh:
                return [(datetime.fromisoformat(r[0]), *map(float, r[1:5])) for r in csv.reader(fh)]
        out: list[tuple] = []
        cur = start
        step = timedelta(days=self.CHUNK[interval])
        while cur <= end:
            stop = min(cur + step, end)
            rows = self._call(token, datetime.combine(cur, time_type(0, 0)),
                              datetime.combine(stop, time_type(23, 59)), interval)
            for r in rows:
                d = r["date"]
                d = d.astimezone(IST).replace(tzinfo=None) if d.tzinfo else d
                out.append((d, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])))
            cur = stop + timedelta(days=1)
        out.sort(key=lambda x: x[0])
        dedup = []
        for row in out:
            if not dedup or row[0] != dedup[-1][0]:
                dedup.append(row)
        if dedup:
            with path.open("w", newline="") as fh:
                w = csv.writer(fh)
                for r in dedup:
                    w.writerow([r[0].isoformat(), *r[1:]])
        return dedup


# ──────────────────────────────────────────────────────────────
# Option model
# ──────────────────────────────────────────────────────────────
def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(spot: float, strike: float, t_years: float, vol: float, opt: str) -> float:
    if t_years <= 1e-6:
        return max(spot - strike, 0.0) if opt == "CE" else max(strike - spot, 0.0)
    sq = vol * math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (RATE + 0.5 * vol * vol) * t_years) / sq
    d2 = d1 - sq
    if opt == "CE":
        return spot * _ncdf(d1) - strike * math.exp(-RATE * t_years) * _ncdf(d2)
    return strike * math.exp(-RATE * t_years) * _ncdf(-d2) - spot * _ncdf(-d1)


def bar_fraction(ts: datetime) -> float:
    """Fraction of the trading session elapsed at ``ts`` (09:15 -> 0, 15:30 -> 1)."""
    mins = (ts.hour * 60 + ts.minute) - (9 * 60 + 15)
    return min(max(mins / 375.0, 0.0), 1.0)


class Opt:
    """An ATM option struck at entry; price(spot, ts) gives its modelled premium."""

    def __init__(self, spot: float, opt: str, vol: float, dte: float, entry_day: date, entry_ts: datetime,
                 sessions: list[date]):
        self.k = spot
        self.opt = opt
        self.vol = vol
        self.dte = dte
        self.day_index = {d: i for i, d in enumerate(sessions)}
        self.i0 = self.day_index[entry_day]
        self.f0 = bar_fraction(entry_ts)

    def price(self, spot: float, ts: datetime) -> float:
        elapsed = (self.day_index[ts.date()] - self.i0) + (bar_fraction(ts) - self.f0)
        t = max(self.dte - elapsed, 0.02) / 252.0
        return bs_price(spot, self.k, t, self.vol, self.opt)


# ──────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────
def rv20(closes: list[float]) -> Optional[float]:
    if len(closes) < 21:
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 20, len(closes))]
    return st.pstdev(rets) * math.sqrt(252)


def charges(entry: float, exit_px: float, qty: int) -> float:
    return R.option_round_trip_charges(entry, exit_px, qty)


def trade_row(**kw) -> dict:
    e, x, q = kw["entry"], kw["exit"], kw["qty"]
    gross = (x - e) * q
    ch = charges(e, x, q)
    kw.update(gross=round(gross, 2), charges=round(ch, 2), net=round(gross - ch, 2),
              ret_pct=round((x / e - 1) * 100, 2) if e else 0.0)
    return kw


def summarize(rows: list[dict]) -> dict:
    if not rows:
        return dict(trades=0, win=0.0, gross=0, charges=0, net=0, avg=0, dd=0, worst_day=0, worst_trade=0,
                    losing_days="0/0")
    by_day: dict[date, float] = defaultdict(float)
    for r in rows:
        by_day[r["day"]] += r["net"]
    eq = peak = dd = 0.0
    for d in sorted(by_day):
        eq += by_day[d]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    net = sum(r["net"] for r in rows)
    return dict(
        trades=len(rows),
        win=round(100 * sum(1 for r in rows if r["net"] > 0) / len(rows), 1),
        gross=round(sum(r["gross"] for r in rows)),
        charges=round(sum(r["charges"] for r in rows)),
        net=round(net),
        avg=round(net / len(rows)),
        dd=round(dd),
        worst_day=round(min(by_day.values())),
        worst_trade=round(min(r["net"] for r in rows)),
        losing_days=f"{sum(1 for v in by_day.values() if v < 0)}/{len(by_day)}",
    )


def md_table(title: str, items: list[tuple[str, dict]]) -> str:
    head = ("| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg net ₹ | Max drawdown ₹ "
            "| Worst day ₹ | Worst trade ₹ | Losing days |\n|---|" + "---:|" * 10)
    lines = [f"### {title}", "", head]
    for name, s in items:
        lines.append(f"| {name} | {s['trades']:,} | {s['win']} | {s['gross']:,} | {s['charges']:,} | {s['net']:,} "
                     f"| {s['avg']:,} | {s['dd']:,} | {s['worst_day']:,} | {s['worst_trade']:,} | {s['losing_days']} |")
    return "\n".join(lines) + "\n"


def yearly_table(title: str, variants: dict[str, list[dict]]) -> str:
    years = sorted({r["day"].year for rows in variants.values() for r in rows})
    names = list(variants)
    lines = [f"### {title}", "", "| Year | " + " | ".join(f"{n} net ₹" for n in names) + " |",
             "|---|" + "---:|" * len(names)]
    for y in years:
        cells = [f"{round(sum(r['net'] for r in variants[n] if r['day'].year == y)):,}" for n in names]
        lines.append(f"| {y} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


# ──────────────────────────────────────────────────────────────
# Intraday simulation
# ──────────────────────────────────────────────────────────────
def intraday_trades(name: str, days: dict[date, list[tuple]], prev_close: dict[date, float],
                    vol_of: dict[date, Optional[float]], sessions: list[date], dte: float) -> list[dict]:
    out = []
    for d, bars in days.items():
        if len(bars) < 20 or d not in prev_close or not vol_of.get(d):
            continue
        or_hi = max(b[2] for b in bars[:2])
        or_lo = min(b[3] for b in bars[:2])
        pc = prev_close[d]
        for i in range(2, len(bars)):
            ts, o, h, l, c = bars[i]
            entry_ts = ts + timedelta(minutes=15)
            if entry_ts.time() > time_type(15, 0):
                break
            side = "CE" if (c > or_hi and c > pc) else "PE" if (c < or_lo and c < pc) else None
            if not side:
                continue
            rv = vol_of[d]
            opt = Opt(c, side, max(rv * IV_MARKUP, MIN_IV), dte, d, entry_ts, sessions)
            prem = opt.price(c, entry_ts) * (1 + HALF_SPREAD)
            if prem <= 0.5:
                break
            qty = int(INTRADAY_CAPITAL // prem)
            if qty <= 0:
                break
            path = [(b[0] + timedelta(minutes=15), b[2], b[3], b[4]) for b in bars[i + 1:]]
            for rule_name, cutoff, time_stop, sl_pct, t1_pct in VARIANTS:
                if cutoff and entry_ts.time() >= cutoff:
                    continue
                px, why = simulate_intraday(opt, prem, path, time_stop, entry_ts, sl_pct, t1_pct)
                out.append(trade_row(variant=rule_name, symbol=name, day=d, side=side, entry_time=entry_ts,
                                     entry=round(prem, 2), exit=round(px * (1 - HALF_SPREAD), 2), qty=qty,
                                     reason=why, rv=round(rv * 100, 1)))
            break
    return out


def simulate_intraday(opt: Opt, prem: float, path: list[tuple], time_stop: bool, entry_ts: datetime,
                      sl_pct: float = INTRADAY_SL, t1_pct: float = INTRADAY_T1) -> tuple[float, str]:
    sl = prem * (1 - sl_pct)
    t1 = prem * (1 + t1_pct)
    last = prem
    for end_ts, hi, lo, cl in path:
        best_spot, worst_spot = (hi, lo) if opt.opt == "CE" else (lo, hi)
        worst = opt.price(worst_spot, end_ts)
        best = opt.price(best_spot, end_ts)
        if worst <= sl:
            return sl, "SL"
        if best >= t1:
            return t1, "T1"
        last = opt.price(cl, end_ts)
        if time_stop and R.time_stop_due(entry_ts, end_ts, last, prem):
            return last, "TIME"
        if end_ts.time() >= FLAT_BY:
            return last, "EOD"
    return last, "EOD"


# ──────────────────────────────────────────────────────────────
# BTST simulation
# ──────────────────────────────────────────────────────────────
def btst_trades(name: str, days: dict[date, list[tuple]], prev_close: dict[date, float],
                vol_of: dict[date, Optional[float]], sessions: list[date], dte: float, is_index: bool) -> list[dict]:
    out = []
    order = sorted(days)
    for idx, d in enumerate(order[:-1]):
        bars = days[d]
        nxt_day = order[idx + 1]
        nxt = days[nxt_day]
        if len(bars) < 20 or len(nxt) < 8 or d not in prev_close or not vol_of.get(d):
            continue
        upto = [b for b in bars if b[0] + timedelta(minutes=15) <= datetime.combine(d, time_type(15, 0))]
        if not upto:
            continue
        ltp = upto[-1][4]
        entry_ts = upto[-1][0] + timedelta(minutes=15)
        day_open = upto[0][1]
        hi = max(b[2] for b in upto)
        lo = min(b[3] for b in upto)
        chg = (ltp / prev_close[d] - 1) * 100
        pos = (ltp - lo) / (hi - lo) if hi > lo else 0.5
        if is_index:
            old_side = "CE" if chg > 0 else "PE" if chg < 0 else None
            direction = R.index_btst_direction(chg, ltp, day_open)
            new_side = {"BULLISH": "CE", "BEARISH": "PE"}.get(direction or "")
        else:
            old_side = "CE" if (chg >= 1.5 and pos >= 0.75) else "PE" if (chg <= -1.5 and pos <= 0.25) else None
            new_side = old_side
        if not old_side and not new_side:
            continue
        rv = vol_of[d]
        for variant, side, gap_sized in (("OLD", old_side, False), ("NEW", new_side, True)):
            if not side:
                continue
            opt = Opt(ltp, side, max(rv * IV_MARKUP, MIN_IV), dte, d, entry_ts, sessions)
            prem = opt.price(ltp, entry_ts) * (1 + HALF_SPREAD)
            if prem <= 0.5:
                continue
            sl = prem * (1 - BTST_SL)
            t1, _t2 = R.btst_targets(prem, sl)
            risk_unit = max(prem - sl, prem * R.BTST_GAP_LOSS_PCT / 100.0) if gap_sized else prem - sl
            qty = int(BTST_RISK_BUDGET // risk_unit)
            if qty <= 0:
                continue
            exits = [(variant, BTST_EXIT_BY, False)]
            if variant == "NEW":
                exits += [("NEW@OPEN", BTST_EXIT_BY, True), ("NEW@0930", time_type(9, 30), False),
                          ("NEW@1000", time_type(10, 0), False)]
            for vname, exit_by, at_open in exits:
                px, why, open_ret = simulate_btst(opt, prem, sl, t1, nxt, exit_by, at_open)
                out.append(trade_row(variant=vname, symbol=name, day=nxt_day, side=side, entry=round(prem, 2),
                                     exit=round(px * (1 - HALF_SPREAD), 2), qty=qty, reason=why,
                                     open_ret=round(open_ret, 2), index=is_index, chg=round(chg, 2)))
    return out


def simulate_btst(opt: Opt, prem: float, sl: float, t1: float, nxt: list[tuple],
                  exit_by: time_type = BTST_EXIT_BY, at_open: bool = False) -> tuple[float, str, float]:
    first_ts = nxt[0][0]
    open_px = opt.price(nxt[0][1], first_ts)
    open_ret = (open_px / prem - 1) * 100
    if at_open:
        return open_px, "OPEN", open_ret
    if open_px <= sl:
        return open_px, "GAP_SL", open_ret
    if open_px >= t1:
        return open_px, "GAP_T1", open_ret
    last = open_px
    for ts, o, h, l, c in nxt:
        end_ts = ts + timedelta(minutes=15)
        best_spot, worst_spot = (h, l) if opt.opt == "CE" else (l, h)
        if opt.price(worst_spot, end_ts) <= sl:
            return sl, "SL", open_ret
        if opt.price(best_spot, end_ts) >= t1:
            return t1, "T1", open_ret
        last = opt.price(c, end_ts)
        if end_ts.time() >= exit_by:
            return last, "TIME", open_ret
    return last, "TIME", open_ret


# ──────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────
def group_days(bars: list[tuple]) -> dict[date, list[tuple]]:
    days: dict[date, list[tuple]] = defaultdict(list)
    for b in bars:
        if time_type(9, 15) <= b[0].time() < time_type(15, 30):
            days[b[0].date()].append(b)
    return dict(days)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=float, default=10.0)
    ap.add_argument("--end", default=None, help="last day, YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--cache-dir", default=str(ROOT.parent / "backtest_data" / "hist10y"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--limit", type=int, default=0, help="only the first N stocks (smoke test)")
    args = ap.parse_args()

    from src.scanners.options_data_provider import get_kite_client
    kite = get_kite_client()
    if kite is None:
        print("No Kite session")
        return 1
    end = date.fromisoformat(args.end) if args.end else datetime.now(IST).date() - timedelta(days=1)
    start = end - timedelta(days=int(args.years * 365.25))
    fetch = Fetcher(kite, Path(args.cache_dir))
    nse = {i["tradingsymbol"]: i["instrument_token"] for i in kite.instruments("NSE")}
    stocks = STOCKS[: args.limit] if args.limit else STOCKS
    universe = [(s, nse[s], False) for s in stocks if s in nse] + [(n, t, True) for n, t in INDEX_TOKENS.items()]
    missing = [s for s in stocks if s not in nse]
    t0 = time.time()

    intraday: list[dict] = []
    btst: list[dict] = []
    coverage = {}
    for n, (name, token, is_index) in enumerate(universe, 1):
        daily = fetch.bars(name, token, start - timedelta(days=60), end, "day")
        m15 = fetch.bars(name, token, start, end, "15minute")
        days = group_days(m15)
        if not days:
            print(f"[{n}/{len(universe)}] {name}: no intraday data")
            continue
        closes = {b[0].date(): b[4] for b in daily}
        dlist = sorted(closes)
        prev_close, vol_of = {}, {}
        for i, d in enumerate(dlist):
            if i:
                prev_close[d] = closes[dlist[i - 1]]
            vol_of[d] = rv20([closes[x] for x in dlist[max(0, i - 21):i]])
        sessions = sorted(set(days) | set(dlist))
        dte = DTE_INDEX if is_index else DTE_STOCK
        coverage[name] = (min(days).isoformat(), max(days).isoformat(), len(days))
        intraday += intraday_trades(name, days, prev_close, vol_of, sessions, dte)
        btst += btst_trades(name, days, prev_close, vol_of, sessions, dte, is_index)
        print(f"[{n}/{len(universe)}] {name}: {len(days)} sessions {min(days)}..{max(days)} "
              f"calls={fetch.calls} t={time.time() - t0:.0f}s", flush=True)

    rep = build_report(intraday, btst, coverage, missing, start, end, fetch.calls)
    out = Path(args.out) if args.out else ROOT.parent / "backtest_runs" / f"backtest_10y_{datetime.now(IST):%Y%m%d_%H%M}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rep, encoding="utf-8")
    print(rep)
    print(f"Report: {out}")
    return 0


def build_report(intraday: list[dict], btst: list[dict], coverage: dict, missing: list[str],
                 start: date, end: date, calls: int) -> str:
    V = lambda rows, v: [r for r in rows if r["variant"] == v]  # noqa: E731
    first = min((c[0] for c in coverage.values()), default="?")
    parts = [
        f"# 10-year rule stress test — {datetime.now(IST):%d %b %Y %H:%M} IST",
        "",
        f"Requested window {start} to {end}; Kite data starts {first}. {len(coverage)} underlyings "
        f"({', '.join(sorted(coverage))}). Kite calls: {calls}."
        + (f" Not on NSE today (skipped): {', '.join(missing)}." if missing else ""),
        "",
        "**Option premiums are modelled** (Zerodha has no candles for expired options): ATM Black-Scholes "
        f"from real 15-minute Kite candles, IV = 20-day realised vol x{IV_MARKUP} (floor {MIN_IV:.0%}), "
        f"{DTE_STOCK} trading days to expiry for stocks, {DTE_INDEX} for NIFTY, 0.5% slippage per fill, "
        "Zerodha charges on every trade. Signals are proxies of the live scanners. Survivorship bias: the "
        "stock list is today's large caps. Read the tables as *does the rule help*, not as expected profit.",
        "",
        "## Intraday options",
        "",
        f"Entry: first 15-minute close beyond the opening range, with the day's direction. Premium bought "
        f"₹{INTRADAY_CAPITAL:,.0f} per trade; stop -{INTRADAY_SL:.0%}, target +{INTRADAY_T1:.0%}, flat by 15:15.",
        "",
        md_table("Rule variants", [
            ("A. Old: entries until 15:00, no time stop", summarize(V(intraday, "A"))),
            ("B. + no entries from 13:00", summarize(V(intraday, "B"))),
            ("T. Time stop only (90 min / +3%)", summarize(V(intraday, "T"))),
            ("C. New: 13:00 cutoff + time stop", summarize(V(intraday, "C"))),
        ]),
    ]
    c_rows = V(intraday, "C")
    parts.append(md_table("New rules split by underlying realised volatility (60% guard)", [
        (f"RV {lo}-{hi}%", summarize([r for r in c_rows if lo <= r["rv"] < hi]))
        for lo, hi in ((0, 20), (20, 30), (30, 40), (40, 60), (60, 1000))
    ]))
    parts.append(md_table("Stop / target grid (13:00 cutoff + time stop)", [
        ("Stop 20% / target 8% (C)", summarize(c_rows)),
        ("Stop 13.5% / target 14% (code now)", summarize(V(intraday, "G13.5/14"))),
        ("Stop 17% / target 23%", summarize(V(intraday, "G17/23"))),
        ("Stop 20% / target 15%", summarize(V(intraday, "G20/15"))),
        ("Stop 10% / target 14%", summarize(V(intraday, "G10/14"))),
    ]))
    parts.append(yearly_table("Stop / target grid net by year", {
        "20/8": c_rows, "13.5/14": V(intraday, "G13.5/14"), "17/23": V(intraday, "G17/23"),
        "20/15": V(intraday, "G20/15")}))
    a_rows = V(intraday, "A")
    parts.append(md_table("Old rules split by entry time", [
        (label, summarize([r for r in a_rows if lo <= r["entry_time"].time() < hi]))
        for label, lo, hi in (("09:45-11:00", time_type(9, 45), time_type(11)),
                              ("11:00-13:00", time_type(11), time_type(13)),
                              ("13:00-15:00", time_type(13), time_type(15, 1)))
    ]))
    parts.append(yearly_table("Intraday net by year", {"A old": a_rows, "B cutoff": V(intraday, "B"),
                                                       "C new": c_rows}))
    parts.append(md_table("New rules: stocks vs NIFTY", [
        ("Stocks", summarize([r for r in c_rows if r["symbol"] != "NIFTY"])),
        ("NIFTY", summarize([r for r in c_rows if r["symbol"] == "NIFTY"])),
    ]))

    old, new = V(btst, "OLD"), V(btst, "NEW")
    parts += [
        "## BTST",
        "",
        f"Entry 15:00; stop -{BTST_SL:.0%}, T1 from strategy_rules.btst_targets, gap fills at the open, "
        f"otherwise out at 11:00. Risk budget ₹{BTST_RISK_BUDGET:,.0f} per trade: old sizing divides by the stop "
        f"distance, new sizing by the larger of the stop and a {R.BTST_GAP_LOSS_PCT:.0f}% gap.",
        "",
        md_table("Stocks: old sizing vs 40% gap sizing (same trades)", [
            ("Old sizing", summarize([r for r in old if not r["index"]])),
            ("New sizing", summarize([r for r in new if not r["index"]])),
        ]),
        md_table("NIFTY: old (any day, day's direction) vs new (clear trend only)", [
            ("Old: every day", summarize([r for r in old if r["index"]])),
            ("New: trend filter + gap sizing", summarize([r for r in new if r["index"]])),
            ("Trend filter, old sizing (filter effect alone)", summarize(
                [r for r in old if r["index"] and any(
                    n["day"] == r["day"] and n["side"] == r["side"] for n in new if n["index"])])),
        ]),
    ]
    st_new = lambda v: [r for r in V(btst, v) if not r["index"]]  # noqa: E731
    parts.append(md_table("Stocks, new rules: when to exit next morning", [
        ("Sell at the open", summarize(st_new("NEW@OPEN"))),
        ("Stop/target, out by 09:30", summarize(st_new("NEW@0930"))),
        ("Stop/target, out by 10:00", summarize(st_new("NEW@1000"))),
        ("Stop/target, out by 11:00 (now)", summarize(st_new("NEW"))),
    ]))
    parts.append(md_table("Stocks, new rules, sell at the open: by the stock's move on the day", [
        (label, summarize([r for r in st_new("NEW@OPEN") if lo <= abs(r["chg"]) < hi]))
        for label, lo, hi in (("1.5-2.5%", 1.5, 2.5), ("2.5-4%", 2.5, 4), ("4%+", 4, 1000))
    ]))
    parts.append(md_table("Stocks, new rules, out by 11:00: by the stock's move on the day", [
        (label, summarize([r for r in st_new("NEW") if lo <= abs(r["chg"]) < hi]))
        for label, lo, hi in (("1.5-2.5%", 1.5, 2.5), ("2.5-4%", 2.5, 4), ("4%+", 4, 1000))
    ]))
    parts.append(md_table("Stocks, new rules, sell at the open: CE vs PE", [
        (s_, summarize([r for r in st_new("NEW@OPEN") if r["side"] == s_])) for s_ in ("CE", "PE")
    ]))
    parts.append(yearly_table("BTST stock exit timing net by year", {
        "Open": st_new("NEW@OPEN"), "09:30": st_new("NEW@0930"), "11:00": st_new("NEW")}))
    stock_old = [r for r in old if not r["index"]]
    gaps = [r["open_ret"] for r in stock_old]
    through = [r for r in stock_old if r["reason"] == "GAP_SL"]
    if gaps:
        q = st.quantiles(gaps, n=100)
        worst = sorted(gaps)[:5]
        parts += [
            "### Overnight gap risk (stock BTST, modelled premium at the next open)",
            "",
            f"- Trades: {len(gaps):,}. Opened through the 15% stop: {len(through):,} "
            f"({100 * len(through) / len(gaps):.1f}%), averaging {st.mean(r['open_ret'] for r in through):.1f}% "
            f"when they did." if through else f"- Trades: {len(gaps):,}; none gapped through the stop.",
            f"- Premium at the open: 1st percentile {q[0]:.1f}%, 5th {q[4]:.1f}%, median {q[49]:.1f}%. "
            f"Worst five: {', '.join(f'{x:.0f}%' for x in worst)}.",
            f"- Opens worse than -{R.BTST_GAP_LOSS_PCT:.0f}% (beyond the sizing assumption): "
            f"{sum(1 for x in gaps if x <= -R.BTST_GAP_LOSS_PCT)}.",
            "",
        ]
    parts.append(yearly_table("BTST stock net by year", {"Old sizing": stock_old,
                                                        "New sizing": [r for r in new if not r["index"]]}))
    parts.append(yearly_table("NIFTY BTST net by year", {"Old": [r for r in old if r["index"]],
                                                        "New": [r for r in new if r["index"]]}))
    parts += [
        "## Not tested",
        "",
        "- Skipping stocks with results within 3 days: Kite has no historical results calendar.",
        "- Score de-inflation and the live bid/ask check: they need option-chain data that was never recorded.",
        "",
    ]
    return "\n".join(parts)


if __name__ == "__main__":
    raise SystemExit(main())
