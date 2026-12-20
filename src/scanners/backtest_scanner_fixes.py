"""Backtest the intraday-options and BTST rule changes against recorded history.

Run on the Oracle VM (needs a live Kite session for historical candles):

    python3 src/scanners/backtest_scanner_fixes.py --data-dir ../backtest_data

Inputs
  * logs/intraday_trade_state.json      every intraday signal and its recorded outcome
  * <data-dir>/intraday_scan_*.json     scan records (score, spread, delta) when archived
  * <data-dir>/btst_alert_batch_*.json  the 5 BTST contracts selected each day
  * cron_logs/cron_btst_11am_summary.log next-morning prices for contracts Kite no longer serves

Limits (stated in the report too)
  * Kite only serves minute candles for unexpired contracts, so full re-simulation
    (time stop, BTST gap fills) is limited to contracts still listed today.
  * Filters only remove trades; the backtest does not invent the replacement trade
    the live scanner might have picked instead.
  * Fills are at the trigger price except on a gap, where the open is used.
"""
from __future__ import annotations

import argparse
import glob
import json
import re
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
from src.scanners.options_data_provider import get_kite_client  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
ACCOUNT_SIZE = 500000.0
INDEXES = {"NIFTY", "SENSEX", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}
NIFTY_TOKEN = 256265


# ──────────────────────────────────────────────────────────────
# Kite helpers
# ──────────────────────────────────────────────────────────────
class Hist:
    def __init__(self, kite: Any):
        self.kite = kite
        self.cache: dict[tuple, list] = {}
        self.calls = 0

    def get(self, token: int, start: datetime, end: datetime, interval: str) -> list[dict]:
        key = (token, start.isoformat(), end.isoformat(), interval)
        if key in self.cache:
            return self.cache[key]
        for attempt in range(4):
            try:
                time.sleep(0.36)
                self.calls += 1
                rows = self.kite.historical_data(token, start, end, interval)
                for r in rows:
                    d = r["date"]
                    r["date"] = d.astimezone(IST) if d.tzinfo else d.replace(tzinfo=IST)
                self.cache[key] = rows
                return rows
            except Exception as exc:  # noqa: BLE001
                if "Too many requests" in str(exc):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                self.cache[key] = []
                return []
        self.cache[key] = []
        return []


def as_ist(v: Any) -> datetime:
    dt = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)


# ──────────────────────────────────────────────────────────────
# NIFTY regime at any minute (same thresholds as get_market_regime_and_vix)
# ──────────────────────────────────────────────────────────────
class NiftyRegime:
    def __init__(self, hist: Hist, first: date, last: date):
        self.by_day: dict[date, list[dict]] = defaultdict(list)
        cur = first - timedelta(days=5)
        while cur <= last:
            chunk_end = min(cur + timedelta(days=55), last + timedelta(days=1))
            for r in hist.get(NIFTY_TOKEN, datetime.combine(cur, time_type(9, 0), IST),
                              datetime.combine(chunk_end, time_type(16, 0), IST), "minute"):
                self.by_day[r["date"].date()].append(r)
            cur = chunk_end + timedelta(days=1)
        self.days = sorted(self.by_day)

    def prev_close(self, d: date) -> Optional[float]:
        prior = [x for x in self.days if x < d]
        return float(self.by_day[prior[-1]][-1]["close"]) if prior else None

    def next_session(self, d: date) -> Optional[date]:
        later = [x for x in self.days if x > d]
        return later[0] if later else None

    def at(self, ts: datetime) -> tuple[str, float, float, float]:
        rows = [r for r in self.by_day.get(ts.date(), []) if r["date"] <= ts]
        pc = self.prev_close(ts.date())
        if not rows or not pc:
            return "NEUTRAL", 0.0, 0.0, 0.0
        ltp, day_open = float(rows[-1]["close"]), float(rows[0]["open"])
        pct = (ltp - pc) / pc * 100
        if pct >= 0.3 and ltp >= day_open:
            reg = "BULLISH"
        elif pct <= -0.3 and ltp <= day_open:
            reg = "BEARISH"
        else:
            reg = "NEUTRAL"
        return reg, pct, ltp, day_open


# ──────────────────────────────────────────────────────────────
# Simulators
# ──────────────────────────────────────────────────────────────
def simulate_intraday(candles: list[dict], entry_time: datetime, entry: float, sl: float, t1: float,
                      time_stop_min: int = 0, time_stop_gain: float = 0.0) -> tuple[str, float]:
    """Mirror of intraday_trade_monitor: first-touch exits, SL wins a same-candle tie, 15:25 square-off."""
    end = entry_time.replace(hour=15, minute=30, second=0, microsecond=0)
    valid = [c for c in candles if entry_time <= c["date"] and c["date"] + timedelta(minutes=1) <= end
             and c["date"].date() == entry_time.date()]
    checked_time_stop = False
    for c in valid:
        hi, lo, cl = float(c["high"]), float(c["low"]), float(c["close"])
        if lo <= sl:
            return "SL_HIT", sl
        if hi >= t1:
            return "T1_HIT", t1
        if time_stop_min and not checked_time_stop and c["date"] >= entry_time + timedelta(minutes=time_stop_min):
            checked_time_stop = True
            if R.time_stop_due(entry_time, c["date"], cl, entry, time_stop_min, time_stop_gain):
                return "TIME_STOP", cl
    sq = [c for c in valid if c["date"].time() <= time_type(15, 25)]
    if not sq:
        return "NO_DATA", entry
    return "EOD_SQUARE_OFF", float(sq[-1]["close"])


def simulate_btst(candles: list[dict], entry: float, sl: float, t1: float, t2: float,
                  window_end: time_type = time_type(11, 0)) -> tuple[str, float]:
    """Next-morning exit: gap below SL fills at the open; 50% at T1, rest trails to breakeven; flat by 11:00.

    Returns (reason, blended exit price per unit).
    """
    rows = [c for c in candles if time_type(9, 15) <= c["date"].time() < window_end]
    if not rows:
        return "NO_DATA", entry
    first_open = float(rows[0]["open"])
    if first_open <= sl:
        return "GAP_THROUGH_SL", first_open
    half_done, half_price, stop = False, 0.0, sl
    if first_open >= t2:
        return "GAP_ABOVE_T2", first_open
    if first_open >= t1:
        half_done, half_price, stop = True, first_open, entry
    for c in rows:
        hi, lo = float(c["high"]), float(c["low"])
        if lo <= stop:
            if half_done:
                return "T1_THEN_BE", (half_price + stop) / 2
            return "SL_HIT", stop
        if not half_done and hi >= t1:
            half_done, half_price, stop = True, t1, entry
        if half_done and hi >= t2:
            return "T1_T2", (half_price + t2) / 2
    last = float(rows[-1]["close"])
    if half_done:
        return "T1_THEN_1100", (half_price + last) / 2
    return "EXIT_1100", last


# ──────────────────────────────────────────────────────────────
# Data loading
# ──────────────────────────────────────────────────────────────
def load_scan_index(data_dir: Path) -> dict[tuple[str, str], dict]:
    """(option_symbol, signal minute) -> candidate dict from archived intraday scans."""
    idx: dict[tuple[str, str], dict] = {}
    for f in sorted(glob.glob(str(data_dir / "intraday_scan_powerful_sl_*.json"))):
        try:
            d = json.loads(Path(f).read_text())
        except (OSError, json.JSONDecodeError):
            continue
        ts = str(d.get("execution", {}).get("timestamp", ""))[:16]
        for c in d.get("candidates", []):
            idx[(c.get("option_symbol"), ts)] = c
    return idx


def parse_11am_log(path: Path) -> dict[tuple[str, str], dict]:
    """(scan date ISO, option symbol) -> {entry, px_1100, low, high} from the 11 AM BTST audit log."""
    out: dict[tuple[str, str], dict] = {}
    if not path.exists():
        return out
    scan_day, sym, rec = None, None, {}
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = re.sub(r"<[^>]+>", "", raw)
        m = re.search(r"Scan Date:\s*(\d{4}-\d{2}-\d{2})", line)
        if m:
            scan_day = m.group(1)
            continue
        m = re.search(r"#\d+\s+([A-Z0-9&-]+(?:CE|PE))\b", line)
        if m:
            sym, rec = m.group(1), {}
            continue
        m = re.search(r"Entry:\s*₹([\d.,]+)\s*→\s*11 AM:\s*₹([\d.,]+)", line)
        if m and sym:
            rec["entry"], rec["px_1100"] = float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))
            continue
        m = re.search(r"Range:\s*Low ₹([\d.,]+)\s*—\s*High ₹([\d.,]+)", line)
        if m and sym and scan_day:
            rec["low"], rec["high"] = float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))
            out[(scan_day, sym)] = dict(rec)
    return out


# ──────────────────────────────────────────────────────────────
# Reporting helpers
# ──────────────────────────────────────────────────────────────
def summarize(rows: list[dict], pnl_key: str = "net") -> dict:
    n = len(rows)
    if not n:
        return {"trades": 0, "win_rate": 0.0, "gross": 0.0, "charges": 0.0, "net": 0.0, "avg_net": 0.0,
                "max_dd": 0.0, "worst_day": 0.0}
    wins = sum(1 for r in rows if r[pnl_key] > 0)
    by_day: dict[str, float] = defaultdict(float)
    for r in rows:
        by_day[r["day"]] += r[pnl_key]
    eq = peak = dd = 0.0
    for d in sorted(by_day):
        eq += by_day[d]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return {
        "trades": n,
        "win_rate": round(wins / n * 100, 1),
        "gross": round(sum(r["gross"] for r in rows), 0),
        "charges": round(sum(r["charges"] for r in rows), 0),
        "net": round(sum(r["net"] for r in rows), 0),
        "avg_net": round(sum(r["net"] for r in rows) / n, 0),
        "max_dd": round(dd, 0),
        "worst_day": round(min(by_day.values()), 0),
        "days": len(by_day),
        "losing_days": sum(1 for v in by_day.values() if v < 0),
    }


def table(title: str, rows: list[tuple[str, dict]]) -> str:
    out = [f"\n### {title}\n", "| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg net ₹ | Max drawdown ₹ | Worst day ₹ | Losing days |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name, s in rows:
        out.append(f"| {name} | {s['trades']} | {s['win_rate']} | {s['gross']:,.0f} | {s['charges']:,.0f} | {s['net']:,.0f} | "
                   f"{s['avg_net']:,.0f} | {s['max_dd']:,.0f} | {s['worst_day']:,.0f} | {s.get('losing_days', 0)}/{s.get('days', 0)} |")
    return "\n".join(out)


def priced(row: dict, exit_price: float, qty: int) -> dict:
    gross = (exit_price - row["entry"]) * qty
    charges = R.option_round_trip_charges(row["entry"], exit_price, qty, R.exchange_for_symbol(row["option_symbol"]))
    return {**row, "exit": exit_price, "qty": qty, "gross": gross, "charges": charges, "net": gross - charges}


# ──────────────────────────────────────────────────────────────
# INTRADAY BACKTEST
# ──────────────────────────────────────────────────────────────
def run_intraday(kite, hist: Hist, regime: NiftyRegime, data_dir: Path, tokens: dict[str, int],
                 rv_lookup, results_cal) -> tuple[str, dict]:
    state = json.loads((ROOT / "logs" / "intraday_trade_state.json").read_text())
    scans = load_scan_index(data_dir)
    base = []
    for t in state["trades"].values():
        if t.get("status") != "CLOSED" or t.get("pnl") is None or not t.get("entry_price"):
            continue
        st = as_ist(t["signal_time"])
        qty = int(t.get("lots", 1)) * int(t.get("lot_size", 1))
        reg, pct, _, _ = regime.at(st)
        scan = scans.get((t["option_symbol"], str(t["signal_time"])[:16]))
        row = {
            "day": t["trade_date"], "option_symbol": t["option_symbol"], "symbol": t["symbol"],
            "type": t["option_type"], "entry": float(t["entry_price"]), "sl": float(t["stop_loss"]),
            "t1": float(t["t1"]), "signal_time": st, "regime": reg, "nifty_pct": pct,
            "recorded_reason": t.get("close_reason"), "scan": scan,
        }
        base.append(priced(row, float(t["close_price"]), qty))

    def keep(rows, fn):
        return [r for r in rows if fn(r)]

    out = {}
    out["A. Old rules (as recorded)"] = base
    cut = keep(base, lambda r: R.intraday_entry_allowed(r["signal_time"].time()))
    out["B. + no entries after 13:00"] = cut
    pe = keep(cut, lambda r: r["type"] != "PE" or "BEARISH" in r["regime"])
    out["C. + PE only in bearish NIFTY"] = pe
    both = keep(pe, lambda r: R.direction_allowed(r["type"], r["regime"]))
    out["C2. + also no CE in bearish NIFTY"] = both

    # Score de-inflation (only trades with an archived scan record)
    with_scan = [r for r in cut if r["scan"]]

    def raw_score(r):
        c = r["scan"]
        sc = int(c.get("score", 0)) - R.legacy_score_bonus(float(c.get("spread_pct", 0)), float(c.get("delta", 0)))
        return sc + R.liquidity_score_adjustment(float(c.get("spread_pct", 0)), bool(c.get("bid_price")) and bool(c.get("ask_price")))

    score_rows = {"B (scan-matched trades only)": with_scan}
    for floor in (88, 90, 92):
        score_rows[f"D. + de-inflated score >= {floor}"] = keep(with_scan, lambda r, f=floor: raw_score(r) >= f)

    # RV buckets (diagnostic, then the chosen limit)
    rv_rows = []
    for r in cut:
        rv = rv_lookup(r["symbol"], r["signal_time"].date())
        if rv is not None:
            rv_rows.append({**r, "rv": rv})

    # Time-stop re-simulation on contracts Kite still serves
    resim_base, resim_variants, match = [], defaultdict(list), [0, 0]
    variants = [(60, 0.0), (60, 3.0), (75, 3.0), (90, 3.0), (90, 5.0), (120, 3.0)]
    for r in cut:
        tok = tokens.get(r["option_symbol"])
        if not tok:
            continue
        st = r["signal_time"]
        candles = hist.get(tok, st, st.replace(hour=15, minute=30), "minute")
        if not candles:
            continue
        reason, px = simulate_intraday(candles, st, r["entry"], r["sl"], r["t1"])
        if reason == "NO_DATA":
            continue
        match[1] += 1
        match[0] += int(reason == r["recorded_reason"])
        resim_base.append(priced(r, px, r["qty"]))
        for mins, gain in variants:
            rs, p2 = simulate_intraday(candles, st, r["entry"], r["sl"], r["t1"], mins, gain)
            resim_variants[(mins, gain)].append({**priced(r, p2, r["qty"]), "reason": rs})

    report = ["\n## Intraday options\n",
              f"{len(base)} closed trades from the monitor's state file "
              f"({min(r['day'] for r in base)} to {max(r['day'] for r in base)}). Old-rule P&L is the recorded outcome; "
              "charges are added to every variant. Variants are cumulative (each adds one rule)."]
    report.append(table("Rule filters (recorded outcomes)", [(k, summarize(v)) for k, v in out.items()]))
    report.append(table(f"Score de-inflation ({len(with_scan)} trades with archived scan records)",
                        [(k, summarize(v)) for k, v in score_rows.items()]))

    if rv_rows:
        buckets = [(0, 30), (30, 40), (40, 50), (50, 60), (60, 75), (75, 999)]
        brow = []
        for lo, hi in buckets:
            seg = [x for x in rv_rows if lo <= x["rv"] < hi]
            brow.append((f"RV {lo}-{hi if hi < 999 else '∞'}%", summarize(seg)))
        report.append(table(f"Underlying realised volatility (correctly annualised, {len(rv_rows)} trades after rule B)", brow))

    if resim_base:
        report.append(f"\nRe-simulated {len(resim_base)} trades from Kite minute candles "
                      f"(contracts still listed). The simulator matched the recorded exit on "
                      f"{match[0]}/{match[1]} trades ({match[0] / max(match[1], 1) * 100:.0f}%).")
        rows = [("Re-simulated, no time stop", summarize(resim_base))]
        for (mins, gain), v in resim_variants.items():
            ts_n = sum(1 for x in v if x["reason"] == "TIME_STOP")
            rows.append((f"Time stop {mins} min, need +{gain:g}% ({ts_n} stopped)", summarize(v)))
        report.append(table("Time stop (re-simulated subset, after rule B)", rows))

    data = {"filters": {k: summarize(v) for k, v in out.items()},
            "score": {k: summarize(v) for k, v in score_rows.items()},
            "time_stop": {f"{m}m_{g}": summarize(v) for (m, g), v in resim_variants.items()},
            "resim_base": summarize(resim_base) if resim_base else {},
            "resim_match": match}
    return "\n".join(report), data


# ──────────────────────────────────────────────────────────────
# BTST BACKTEST
# ──────────────────────────────────────────────────────────────
def run_btst(hist: Hist, regime: NiftyRegime, data_dir: Path, tokens: dict[str, int], results_cal,
             gap_pcts=(35.0, 40.0, 45.0)) -> tuple[str, dict]:
    audit = parse_11am_log(Path("/home/ubuntu/NiftyScanner/cron_logs/cron_btst_11am_summary.log"))
    trades = []
    for f in sorted(glob.glob(str(data_dir / "btst_alert_batch_*.json"))):
        b = json.loads(Path(f).read_text())
        created = as_ist(b["created_at"])
        scan_day = created.date()
        nxt = regime.next_session(scan_day)
        if not nxt:
            continue
        min_score = 86
        src = data_dir / b.get("source_log", "")
        if src.exists():
            try:
                min_score = int(json.loads(src.read_text()).get("execution", {}).get("min_score", 86))
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        reg, pct, ltp, day_open = regime.at(created)
        for c in b.get("selected_candidates", []):
            sym = c["option_symbol"]
            entry, sl = float(c["entry_price"]), float(c.get("powerful_sl", c["sl"]))
            row = {"day": scan_day.isoformat(), "option_symbol": sym, "symbol": c["symbol"],
                   "type": c.get("option_type", c.get("type")), "entry": entry, "sl": sl,
                   "t1": float(c["t1"]), "t2": float(c["t2"]), "lot_size": int(c["lot_size"]),
                   "old_qty": int(c["recommended_qty"]) * int(c["lot_size"]),
                   "score": int(c.get("score", 0)), "spread": float(c.get("spread_pct", 0)),
                   "delta": float(c.get("delta", 0)), "min_score": min_score,
                   "nifty_pct": pct, "nifty_ltp": ltp, "nifty_open": day_open}
            tok = tokens.get(sym)
            candles = hist.get(tok, datetime.combine(nxt, time_type(9, 15), IST),
                               datetime.combine(nxt, time_type(11, 5), IST), "minute") if tok else []
            row["candles"] = candles
            row["audit"] = audit.get((scan_day.isoformat(), sym))
            if not candles and not row["audit"]:
                continue
            trades.append(row)

    def exit_price(r, t1, t2):
        if r["candles"]:
            return simulate_btst(r["candles"], r["entry"], r["sl"], t1, t2)
        return "AUDIT_1100_MTM", r["audit"]["px_1100"]

    def raw_score(r):
        return r["score"] - R.legacy_score_bonus(r["spread"], r["delta"]) + R.liquidity_score_adjustment(r["spread"], True)

    def index_ok(r):
        if r["symbol"] not in INDEXES:
            return True
        d = R.index_btst_direction(r["nifty_pct"], r["nifty_ltp"], r["nifty_open"])
        return d is not None and ((d == "BULLISH") == (r["type"] == "CE"))

    def results_ok(r):
        return r["symbol"] in INDEXES or not R.has_results_soon(r["symbol"], date.fromisoformat(r["day"]), results_cal)

    rows_by_variant: dict[str, list] = defaultdict(list)
    reasons = defaultdict(int)
    for r in trades:
        reason, px = exit_price(r, r["t1"], r["t2"])
        reasons[reason] += 1
        rows_by_variant["A. Old rules (recorded size)"].append(priced(r, px, r["old_qty"]))
        steps = [
            ("B. + drop forced fallback picks", r["score"] >= r["min_score"]),
            ("C. + index only with NIFTY trend", index_ok(r)),
            ("D. + skip results within 3 days", results_ok(r)),
            ("E. + de-inflated score >= min", raw_score(r) >= r["min_score"]),
        ]
        alive = True
        for name, ok in steps:
            alive = alive and ok
            if alive:
                rows_by_variant[name].append(priced(r, px, r["old_qty"]))
        if not alive:
            continue
        t1n, t2n = R.btst_targets(r["entry"], r["sl"])
        _, pxn = exit_price(r, t1n, t2n)
        for gp in gap_pcts:
            lots = R.btst_lots(r["entry"], r["lot_size"], ACCOUNT_SIZE, r["entry"] - r["sl"], gap_loss_pct=gp)
            if lots > 0:
                rows_by_variant[f"F. + gap sizing {gp:g}% + recomputed targets"].append(priced(r, pxn, lots * r["lot_size"]))

    sources = sum(1 for r in trades if r["candles"])
    report = ["\n## BTST\n",
              f"{len(trades)} selected contracts from {len(set(r['day'] for r in trades))} sessions "
              f"({min(r['day'] for r in trades)} to {max(r['day'] for r in trades)}). "
              f"{sources} repriced from next-morning Kite minute candles (gap below the stop fills at the open, "
              f"50% at T1 then breakeven trail, flat by 11:00); {len(trades) - sources} expired contracts use the "
              "11 AM price from the audit log.",
              "Exit mix (old rules): " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1]))]
    report.append(table("BTST variants (cumulative)", [(k, summarize(v)) for k, v in sorted(rows_by_variant.items())]))
    gap_through = [r for r in trades if r["candles"] and simulate_btst(r["candles"], r["entry"], r["sl"], r["t1"], r["t2"])[0] == "GAP_THROUGH_SL"]
    if gap_through:
        losses = [(float(r["candles"][0]["open"]) - r["entry"]) / r["entry"] * 100 for r in gap_through]
        report.append(f"\n{len(gap_through)} trades gapped through the stop at the open; average open vs entry "
                      f"{sum(losses) / len(losses):.1f}% (worst {min(losses):.1f}%), against a planned stop of about -15%.")
    # ── Stock CE only + sell stocks at the 09:15 open (rules from the 10-year test) ──
    # Only trades with next-morning Kite candles: the audit log has no opening price.
    def open_price(r):
        rows = [c for c in r["candles"] if c["date"].time() >= time_type(9, 15)]
        return float(rows[0]["open"]) if rows else None

    def new_exit(r, t1, t2):
        if r["symbol"] not in INDEXES and R.BTST_STOCK_EXIT_AT_OPEN:
            return open_price(r)
        return simulate_btst(r["candles"], r["entry"], r["sl"], t1, t2)[1]

    def stock_ce(r):
        return R.btst_side_allowed(r["type"], r["symbol"] in INDEXES, allow_stock_pe=False)

    def all_filters(r):
        return (r["score"] >= r["min_score"] and index_ok(r) and results_ok(r)
                and raw_score(r) >= r["min_score"])

    cand = [r for r in trades if r["candles"] and open_price(r) is not None]
    sides: dict[str, list] = defaultdict(list)
    for r in cand:
        old_px = simulate_btst(r["candles"], r["entry"], r["sl"], r["t1"], r["t2"])[1]
        is_idx = r["symbol"] in INDEXES
        sides["1. Old rules (recorded size, stop/target to 11:00)"].append(priced(r, old_px, r["old_qty"]))
        if not is_idx:
            sides[f"   Stock {r['type']} only, old rules"].append(priced(r, old_px, r["old_qty"]))
        if stock_ce(r):
            sides["2. + stock CE only"].append(priced(r, old_px, r["old_qty"]))
            sides["3. + stocks sold at the 09:15 open"].append(priced(r, new_exit(r, r["t1"], r["t2"]), r["old_qty"]))
        if not is_idx:
            sides[f"   Stock {r['type']}, sold at the open"].append(priced(r, open_price(r), r["old_qty"]))
        if all_filters(r) and stock_ce(r):
            t1n, t2n = R.btst_targets(r["entry"], r["sl"])
            lots = R.btst_lots(r["entry"], r["lot_size"], ACCOUNT_SIZE, r["entry"] - r["sl"])
            if lots > 0:
                sides["4. All new rules (filters C-E, 40% gap sizing, CE only, open exit)"].append(
                    priced(r, new_exit(r, t1n, t2n), lots * r["lot_size"]))
            sides["5. All new rules, recorded size (sizing effect removed)"].append(
                priced(r, new_exit(r, t1n, t2n), r["old_qty"]))
    report.append(table(f"Stock CE only + sell at the open ({len(cand)} trades with Kite candles)",
                        [(k, summarize(v)) for k, v in sorted(sides.items(), key=lambda kv: kv[0].strip())]))

    data = {k: summarize(v) for k, v in rows_by_variant.items()}
    data.update({"ce_open::" + k.strip(): summarize(v) for k, v in sides.items()})
    return "\n".join(report), data


# ──────────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(ROOT.parent / "backtest_data"))
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    out_dir = Path(args.out) if args.out else data_dir / "results"
    out_dir.mkdir(parents=True, exist_ok=True)

    kite = get_kite_client()
    if kite is None:
        print("Kite session unavailable; cannot backtest.")
        return 1
    hist = Hist(kite)
    tokens = {i["tradingsymbol"]: i["instrument_token"] for ex in ("NFO", "BFO") for i in kite.instruments(ex)}
    eq_tokens = {i["tradingsymbol"]: i["instrument_token"] for i in kite.instruments("NSE")}

    state = json.loads((ROOT / "logs" / "intraday_trade_state.json").read_text())
    days = sorted({t["trade_date"] for t in state["trades"].values() if t.get("trade_date")})
    first = datetime.strptime(days[0], "%Y%m%d").date()
    last = date.today()
    regime = NiftyRegime(hist, first, last)

    rv_cache: dict[str, list] = {}

    def rv_lookup(symbol: str, d: date) -> Optional[float]:
        tok = eq_tokens.get(symbol)
        if not tok:
            return None
        if symbol not in rv_cache:
            rv_cache[symbol] = hist.get(tok, datetime.combine(last - timedelta(days=99), time_type(9, 0), IST),
                                        datetime.combine(last, time_type(16, 0), IST), "5minute")
        rows = [c for c in rv_cache[symbol] if c["date"].date() < d]
        sessions = sorted({c["date"].date() for c in rows})[-20:]
        rows = [c for c in rows if c["date"].date() in set(sessions)]
        return R.realized_vol_pct(rows) if len(sessions) >= 10 else None

    try:
        results_cal = R.fetch_results_meetings(first - timedelta(days=2), last + timedelta(days=5))
    except Exception as exc:  # noqa: BLE001
        print(f"Results calendar unavailable: {exc}")
        results_cal = {}

    intraday_md, intraday_data = run_intraday(kite, hist, regime, data_dir, tokens, rv_lookup, results_cal)
    btst_md, btst_data = run_btst(hist, regime, data_dir, tokens, results_cal)

    head = [f"# Scanner rule-change backtest — {datetime.now(IST):%d %b %Y %H:%M} IST",
            "",
            f"Account size ₹{ACCOUNT_SIZE:,.0f}; charges per round trip use the Zerodha options model in "
            f"strategy_rules.py (brokerage ₹{R.BROKERAGE_PER_ORDER:g}/order, STT {R.STT_SELL_PCT}% on sell, "
            f"NSE {R.NSE_TXN_PCT}%, stamp {R.STAMP_BUY_PCT}%, GST {R.GST_PCT:g}%). Kite calls: {hist.calls}.",
            "",
            "Limits: filters only remove trades (no replacement picks are invented); full re-simulation needs "
            "contracts Kite still lists; trigger-price fills except gaps, which fill at the open."]
    md = "\n".join(head) + intraday_md + "\n" + btst_md + "\n"
    (out_dir / "backtest_report.md").write_text(md, encoding="utf-8")
    (out_dir / "backtest_results.json").write_text(json.dumps({"intraday": intraday_data, "btst": btst_data}, indent=2, default=str))
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
