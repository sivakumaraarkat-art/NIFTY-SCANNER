"""Paper record of the options the intraday and BTST scans REJECTED, with what they did afterwards.

Runs once after the market closes. It reads the scan logs, works out which rule stopped each stock, and follows the
option with the live rules (stop, target, 90-minute time stop, 15:25 exit; BTST sells at the next 09:15 open).
It only reads prices: no orders, no Telegram, and the scanners themselves are not touched.

    python src/scanners/rejected_trade_record.py                # record today, fill in yesterday's BTST
    python src/scanners/rejected_trade_record.py --report       # which rule was right, which was too strict

A rule needs about 40 different trades before its result means anything.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import date, datetime, time as time_type, timedelta
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.scanners import options_data_provider as provider  # noqa: E402
from src.scanners import strategy_rules as rules  # noqa: E402

INDEXES = {"NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY", "BANKEX"}
UNKNOWN_HALF_SPREAD = 0.5     # % paid on each side when the log gives no bid-ask gap
MIN_CASES = 40
SQUARE_OFF = time_type(15, 25)
FIELDS = ["date", "scan", "kind", "symbol", "side", "contract", "rule", "detail", "stock_move_pct", "status", "lot_size",
          "entry_time", "entry", "stop", "target", "exit_time", "exit", "exit_reason", "result_pct", "net_1_lot",
          "after_90m", "best", "worst", "half_spread_pct"]

SAVED = re.compile(r"Execution log saved: .*?(intraday|btst)[a-z_]*_(\d{8})_(\d{6})\.json")
CONTRACT = re.compile(r"\b[A-Z0-9&-]+?\d{2}(?:[A-Z]{3}|[1-9OND]\d{2})\d+(?:\.\d+)?(CE|PE)\b")
# (text in the log line, rule name used in the record)
RULES = (("bid-ask spread", "price gap too wide"), ("spot price too low", "share price too low"),
         ("premium too low", "option price too low"), ("contract volume", "too few contracts traded"),
         ("overextended", "option already ran up"), ("no live bid/ask", "no buyers or sellers"),
         ("one lot risks", "BTST lot risk too big"), ("financial results", "results due soon"),
         ("BE/BZ", "BE/BZ series"), ("too short for BTST", "expiry too near"),
         ("Realized Vol", "stock too jumpy"), ("Another strike", ""), ("already", ""), ("earlier today", ""),
         ("No verified", ""), ("No valid live quote", ""))


def names(text: str) -> list[str]:
    return [n for n in re.findall(r"[A-Z0-9&-]+", text) if n not in INDEXES]


def read_block(lines: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Rejections of one scan: symbol -> {rule, detail, side, contract}. The last rule that stopped a stock counts."""
    found: dict[str, dict[str, Any]] = {}
    side: dict[str, str] = {}
    listed: list[str] = []
    done: set[str] = set()      # stopped for a reason that is not a quality rule (already traded, no quote...)

    def add(symbol: str, rule: str, detail: str = "", opt: str | None = None, contract: str = "") -> None:
        if symbol not in INDEXES:
            found[symbol] = {"rule": rule, "detail": detail, "side": opt, "contract": contract}

    for line in lines:
        line = line.strip()
        if m := re.search(r"(BULLISH|BEARISH) \(Targeting (CE|PE)\): (.+)", line):
            for s in names(m.group(3)):
                side[s] = m.group(2)
                listed.append(s)
                if found.get(s, {}).get("rule") == "news not confirmed":
                    del found[s]     # it came back as a mover
        elif m := re.search(r"\[MIN MOVE\] Skipped, moved less than ([\d.]+)%.*?: (.+)", line):
            for s in names(m.group(2)):
                add(s, "stock moved too little", f"under {m.group(1)}%")
        elif m := re.search(r"Stock BTST is CE only.*Skipped bearish: (.+)", line):
            for s in names(m.group(1)):
                add(s, "BTST buys CE only", "", "PE")
        elif m := re.search(r"\[ANTI-FAKE NEWS\] Rejected (\S+):|\[SHIELD\] Skipping (\S+):", line):
            add(m.group(1) or m.group(2), "news not confirmed")
        elif m := re.search(r"IV FILTER: Skipping (\S+) (CE|PE) - IV ([\d.]+)%", line):
            add(m.group(1), "volatility too high", f"IV {m.group(3)}%", m.group(2))
        elif m := re.search(r"SKIPPED:? (\S+?):? (.*)", line):
            head, rest = m.group(1), m.group(2)
            c = CONTRACT.search(line)
            symbol = head
            if c and c.group(0) == head:      # "SKIPPED <contract>: ..." names no stock
                symbol = next((s for s in sorted(listed, key=len, reverse=True) if head.startswith(s)), "")
            rule = next((r for text, r in RULES if text in line), None)
            if not symbol or not rule:
                if symbol:
                    done.add(symbol)
                continue
            detail = re.search(r"\(([^()]*[<>][^()]*)\)", line)
            contract = c.group(0) if c else ""
            add(symbol, rule, detail.group(1) if detail else rest[:60], c.group(1) if c else None, contract)
    for s in listed:
        if s not in found and s not in done:
            add(s, "low score or trade limit", "worked out: the log names no rule")
            found[s]["maybe_selected"] = True
    for s, r in found.items():
        r["side"] = r["side"] or side.get(s)
    return found


def read_log(text: str) -> list[dict[str, Any]]:
    """Every finished scan in a cron log. The scan's own file name gives the date and time."""
    scans, block = [], []
    for line in text.splitlines():
        if "[DAILY TRADING DISCIPLINE STATUS]" in line:
            block = []
        if m := SAVED.search(line):
            when = datetime.strptime(m.group(2) + m.group(3), "%Y%m%d%H%M%S")
            scans.append({"kind": m.group(1), "when": when, "file": re.search(r"[^/\\]+\.json", line).group(0),
                          "rejected": read_block(block)})
            block = []
        else:
            block.append(line)
    return scans


def selected_symbols(path: Path) -> set[str] | None:
    """Stocks that became trades in this scan; None when the scan's own file is missing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rows = list(data.get("candidates") or []) + list(data.get("selected_candidates") or [])
    return {r.get("symbol") for r in rows if isinstance(r, dict)}


def news_sides(scan_dir: Path, when: datetime) -> dict[str, str]:
    """CE/PE wanted by the news file the scan used: the newest one written before it."""
    files = [f for f in scan_dir.glob("news_scan_twitter_*.json") if f.name[18:33] <= f"{when:%Y%m%d_%H%M%S}"]
    try:
        data = json.loads(max(files, key=lambda f: f.name).read_text(encoding="utf-8")).get("data") or {}
    except (OSError, ValueError):
        return {}
    return {s: "CE" if "BULLISH" in d.get("sentiment", "") else "PE" for s, d in data.items()
            if "BULLISH" in d.get("sentiment", "") or "BEARISH" in d.get("sentiment", "")}


class KitePrices:
    """One-minute candles from Kite, read only. Each contract and day is asked for once."""

    def __init__(self, kite: Any):
        self.kite, self.tokens, self.cache = kite, {}, {}

    def token(self, key: str) -> int:
        if key not in self.tokens:
            self.tokens[key] = self.kite.ltp([key])[key]["instrument_token"]
        return self.tokens[key]

    def candles(self, *args: Any) -> list[dict[str, Any]]:
        """Kite allows about 3 candle requests a second, shared with the live jobs: go slower and try again."""
        for attempt in range(4):
            time.sleep(0.4 + 2 * attempt)
            try:
                return self.kite.historical_data(*args)
            except Exception:
                if attempt == 3:
                    raise
        return []

    def minutes(self, key: str, day: date) -> list[dict[str, Any]]:
        if (key, day) not in self.cache:
            rows = self.candles(self.token(key), datetime.combine(day, time_type(9, 15)),
                                             datetime.combine(day, time_type(15, 30)), "minute")
            self.cache[key, day] = [{**r, "date": r["date"].replace(tzinfo=None)} for r in rows]
        return self.cache[key, day]

    def previous_close(self, key: str, day: date) -> float:
        """Official close of the last trading day, as the scan uses; the last minute's price can differ by 1%."""
        if (key, day, "close") not in self.cache:
            rows = self.candles(self.token(key), day - timedelta(days=10), day - timedelta(days=1), "day")
            self.cache[key, day, "close"] = float(rows[-1]["close"]) if rows else 0.0
        return self.cache[key, day, "close"]


def price_at(bars: list[dict[str, Any]], when: datetime) -> float:
    past = [b for b in bars if b["date"] <= when.replace(second=0, microsecond=0)]
    return float(past[-1]["close"]) if past else 0.0


def pick_contract(instruments: list[dict], symbol: str, side: str, spot: float, day: date, btst: bool) -> dict | None:
    """Same choice as the live scan: nearest allowed expiry, strike closest to the share price."""
    opts = [i for i in instruments if i.get("name") == symbol and i.get("instrument_type") == side
            and i.get("expiry") and i["expiry"] >= day]
    expiry = provider.pick_correct_expiry(opts, symbol, btst, day, min_dte=3 if btst else 0)
    opts = [i for i in opts if i["expiry"] == expiry]
    return min(opts, key=lambda i: (abs(i["strike"] - spot), i["strike"])) if expiry and opts and spot > 0 else None


def first_trade_after(bars: list[dict[str, Any]], when: datetime, wait: int = 5) -> int | None:
    """Index of the first minute after the scan in which the option really traded (at most `wait` minutes)."""
    start = when.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for i, b in enumerate(bars):
        if b["date"] >= start:
            if b["date"] >= start + timedelta(minutes=wait):
                return None
            if b.get("volume", 0) > 0:
                return i
    return None


def follow_intraday(bars: list[dict[str, Any]], i: int, entry: float, stop: float, target: float) -> tuple[datetime, float, str]:
    """Same order as the live monitor: stop before target in one candle, then the time stop, then 15:25."""
    start, checked = bars[i]["date"], False
    for b in bars[i:]:
        if b["date"].time() >= SQUARE_OFF:
            return b["date"], float(b["open"]), "15:25 exit"
        if b["low"] <= stop:
            return b["date"], min(stop, float(b["open"])), "stop"
        if b["high"] >= target:
            return b["date"], target, "target"
        if not checked and b["date"] >= start + timedelta(minutes=rules.TIME_STOP_MINUTES):
            checked = True
            if rules.time_stop_due(start, b["date"], float(b["close"]), entry):
                return b["date"], float(b["close"]), "90-minute stop"
    return bars[-1]["date"], float(bars[-1]["close"]), "last price"


def evaluate(row: dict[str, Any], instruments: list[dict], prices: Any, today: date) -> dict[str, Any]:
    """Fill in the option and its result. status: done, waiting (BTST before the next open) or why there is no price."""
    when = datetime.strptime(f"{row['date']} {row['scan']}", "%Y-%m-%d %H:%M:%S")
    day, btst = when.date(), row["kind"] == "btst"
    spot_key = "NSE:" + row["symbol"]
    spot = price_at(prices.minutes(spot_key, day), when)
    prev = prices.previous_close(spot_key, day)
    if spot <= 0 or prev <= 0:
        return {**row, "status": "no share price"}
    row["stock_move_pct"] = round((spot / prev - 1) * 100, 2)
    # Not in the log or the news file: the scan found it as a gainer (CE) or a loser (PE).
    row["side"] = row["side"] or ("CE" if spot >= prev else "PE")
    if row["contract"]:
        c = next((i for i in instruments if i["tradingsymbol"] == row["contract"]), None)
    else:
        c = pick_contract(instruments, row["symbol"], row["side"], spot, day, btst)
    if c is None:
        return {**row, "status": "option not listed any more"}
    row["contract"], row["lot_size"] = c["tradingsymbol"], int(c["lot_size"])
    key = "NFO:" + c["tradingsymbol"]
    bars = prices.minutes(key, day)
    i = first_trade_after(bars, when)
    if i is None:
        return {**row, "status": "option did not trade"}
    half = float(row["half_spread_pct"]) / 100
    entry = round(float(bars[i]["open"]) * (1 + half), 2)
    row.update(entry_time=f"{bars[i]['date']:%H:%M}", entry=entry)

    if btst:
        nxt = next((b for n in range(1, 8) if (d := day + timedelta(days=n)) <= today and d.weekday() < 5
                    and (b := prices.minutes(key, d))), None)
        if nxt is None:
            return {**row, "status": "waiting"}
        out_time, out, why = nxt[0]["date"], float(nxt[0]["open"]), "next open"
        row.update(best=max(b["high"] for b in nxt), worst=min(b["low"] for b in nxt))
    else:
        days = rules.days_to_expiry(c["expiry"], when)
        iv = provider.implied_volatility(entry, spot, c["strike"], days, opt_type=row["side"])
        delta, theta, vega = provider.calculate_greeks(spot, c["strike"], days, r=0.07, iv_pct=iv, opt_type=row["side"])
        risk = provider.calculate_powerful_sl_engine(entry, delta, iv * 100, theta, vega, days_held=0.25)["sl_risk"]
        stop, target = round(entry - risk, 2), rules.intraday_targets(entry, risk)[1]
        out_time, out, why = follow_intraday(bars, i, entry, stop, target)
        later = price_at(bars, bars[i]["date"] + timedelta(minutes=rules.TIME_STOP_MINUTES))
        row.update(stop=stop, target=target, after_90m=later, best=max(b["high"] for b in bars[i:]),
                   worst=min(b["low"] for b in bars[i:]))
    out = round(out * (1 - half), 2)
    lot = row["lot_size"]
    net = (out - entry) * lot - rules.option_round_trip_charges(entry, out, lot)
    row.update(exit_time=f"{out_time:%d-%b %H:%M}", exit=out, exit_reason=why, status="done",
               result_pct=round(net / (entry * lot) * 100, 1), net_1_lot=round(net))
    return row


def new_rows(scans: list[dict[str, Any]], scan_dir: Path) -> list[dict[str, Any]]:
    rows = []
    for s in scans:
        chosen = selected_symbols(scan_dir / s["file"])
        news = news_sides(scan_dir, s["when"])
        for symbol, r in s["rejected"].items():
            if symbol in (chosen or set()) or (r.get("maybe_selected") and chosen is None):
                continue
            gap = re.search(r"([\d.]+)% >", r["detail"]) if r["rule"] == "price gap too wide" else None
            rows.append({**dict.fromkeys(FIELDS, ""), "date": f"{s['when']:%Y-%m-%d}", "scan": f"{s['when']:%H:%M:%S}",
                         "kind": s["kind"], "symbol": symbol, "side": r["side"] or news.get(symbol, ""), "contract": r["contract"],
                         "rule": r["rule"], "detail": r["detail"],
                         "half_spread_pct": round(float(gap.group(1)) / 2, 2) if gap else UNKNOWN_HALF_SPREAD})
    return rows


def load(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def save(path: Path, rows: list[dict[str, Any]], fields: list[str] = FIELDS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def update(path: Path, scans: list[dict[str, Any]], scan_dir: Path, instruments: list[dict], prices: Any,
           now: datetime) -> dict[str, int]:
    """Add new rejections and finish the waiting ones. Safe to run again: finished rows are never changed."""
    rows = load(path)
    have = {(r["date"], r["scan"], r["kind"], r["symbol"]) for r in rows}
    fresh = [r for r in new_rows(scans, scan_dir) if (r["date"], r["scan"], r["kind"], r["symbol"]) not in have]
    counts: dict[str, int] = defaultdict(int)
    for r in fresh + rows:
        if r["status"] in ("", "waiting", "price error"):
            if r["date"] == f"{now:%Y-%m-%d}" and now.time() < time_type(15, 30):
                continue            # today's candles are not complete yet
            try:
                r.update(evaluate(r, instruments, prices, now.date()))
            except Exception as e:  # one bad quote must not lose the other rows; it is tried again next time
                r["status"] = "price error"
                print(f"price error {r['symbol']} {r['date']}: {type(e).__name__} {e}")
            counts[r["status"]] += 1
    save(path, sorted(rows + fresh, key=lambda r: (r["date"], r["scan"], r["symbol"])))
    counts["new"] = len(fresh)
    return dict(counts)


def report(rows: list[dict[str, Any]]) -> str:
    """One line per rule. A stock rejected in both scans of a day by the same rule counts once."""
    groups: dict[tuple[str, str], dict] = defaultdict(dict)
    for r in rows:
        if r["status"] == "done":
            groups[r["kind"], r["rule"]].setdefault((r["date"], r["symbol"], r["side"]), float(r["net_1_lot"]))
    out = [f"{'':9}{'Rule':<27}{'Cases':>6}{'Won':>6}{'Net, 1 lot each':>17}{'PF':>7}  Reading"]
    for (kind, rule), cases in sorted(groups.items(), key=lambda g: (g[0][0], -len(g[1]))):
        v = list(cases.values())
        won, lost = sum(x for x in v if x > 0), -sum(x for x in v if x < 0)
        pf = won / lost if lost else float("inf")
        reading = f"too few (needs {MIN_CASES})" if len(v) < MIN_CASES else "rule helps" if pf < 1 else "rule may be too strict"
        out.append(f"{kind:<9}{rule:<27}{len(v):>6}{sum(x > 0 for x in v):>6}{sum(v):>17,.0f}{pf:>7.2f}  {reading}")
    other = defaultdict(int)
    for r in rows:
        if r["status"] != "done":
            other[r["status"] or "not checked yet"] += 1
    if other:
        out.append("No result: " + ", ".join(f"{k} {n}" for k, n in sorted(other.items())))
    return "\n".join(out)


def main() -> int:
    p = argparse.ArgumentParser(description="Paper record of rejected intraday and BTST options. Read only.")
    p.add_argument("--logs", type=Path, nargs="*", default=[ROOT.parent / "cron_logs" / "cron_intraday.log",
                                                             ROOT.parent / "cron_logs" / "cron_btst.log"])
    p.add_argument("--scan-dir", type=Path, default=ROOT / "logs")
    p.add_argument("--out", type=Path, default=ROOT / "database" / "rejected_trades.csv")
    p.add_argument("--report", action="store_true")
    args = p.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not args.report:
        kite = provider.get_kite_client()
        if kite is None:
            print("No Kite login: nothing recorded.")
            return 1
        scans = [s for f in args.logs if f.exists() for s in read_log(f.read_text(encoding="utf-8", errors="replace"))]
        counts = update(args.out, scans, args.scan_dir, provider.get_nfo_instruments(kite), KitePrices(kite), datetime.now())
        print(f"{datetime.now():%Y-%m-%d %H:%M} scans read {len(scans)}: {counts}")
    print(report(load(args.out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
