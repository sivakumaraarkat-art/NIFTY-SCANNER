"""Side-by-side paper test: what the OLD intraday option plan (15-Oct to 14-Nov-2026) would have done today.

Old plan: scans 09:50, 10:50 ... 14:50; news stocks first, then stocks up/down 0.8% and near the day's high/low; up to 3 CE and
3 PE per scan; sell at +8%, stop up to 20%, out at 15:25. Runs once after the close and rebuilds the scans from real one-minute
prices. It only reads prices and news files: no orders, no Telegram, and the live scanner is not touched.

    python src/scanners/old_plan_paper.py                  # record today
    python src/scanners/old_plan_paper.py --report         # old plan next to the current plan

Known differences from the old script: buys at the first real trade after the scan with 0.5% worse price per fill, and the old
15-point score cut for a bid-ask gap above 8% is left out, because old bid and ask prices are not available.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import date, datetime, time as time_type
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.scanners import options_data_provider as provider  # noqa: E402
from src.scanners import rejected_trade_record as rec  # noqa: E402
from src.scanners import strategy_rules as rules  # noqa: E402

SCANS = [time_type(h, 50) for h in range(9, 15)]
ACCOUNT, TARGET, MAX_STOP, SLIP = 500000.0, 0.08, 0.20, 0.005
FIELDS = ["date", "scan", "symbol", "side", "source", "score", "stock_move_pct", "contract", "status", "lots", "lot_size",
          "entry_time", "entry", "stop", "target", "exit_time", "exit", "exit_reason", "net"]


def news_picks(scan_dir: Path, when: datetime) -> list[tuple[str, str, int, str]]:
    """Every bullish or bearish stock in the newest news file before the scan (the old plan did not check the source)."""
    files = [f for f in scan_dir.glob("news_scan_twitter_*.json") if f.name[18:33] <= f"{when:%Y%m%d_%H%M%S}"]
    try:
        data = json.loads(max(files, key=lambda f: f.name).read_text(encoding="utf-8")).get("data") or {}
    except (OSError, ValueError):
        return []
    out = []
    for symbol, d in data.items():
        sentiment, raw = d.get("sentiment", ""), float(d.get("avg_score", d.get("score", 70)))
        if "BEARISH" in sentiment:
            out.append((symbol, "PE", int(min(95, max(60, 100 - raw))), "news"))
        elif "BULLISH" in sentiment:
            out.append((symbol, "CE", int(min(95, max(60, raw))), "news"))
    return sorted(out, key=lambda x: x[2], reverse=True)


def movers(stocks: dict[str, tuple[list[dict], float]], when: datetime, top_n: int = 6) -> list[tuple[str, str, int, str]]:
    """Top gainers and losers from the candles that were complete at the scan time."""
    up, down = [], []
    for symbol, (bars, prev) in stocks.items():
        seen = [b for b in bars if b["date"] < when]
        if not seen or prev <= 0 or seen[-1]["close"] < 40:
            continue
        ltp, high, low = seen[-1]["close"], max(b["high"] for b in seen), min(b["low"] for b in seen)
        pct = (ltp / prev - 1) * 100
        place = (ltp - low) / (high - low) * 100 if high > low else 50.0
        score = int(min(95, 70 + abs(pct) * 5))
        if pct >= 0.8 and place >= 70:
            up.append((symbol, "CE", score, "mover"))
        elif pct <= -0.8 and place <= 30:
            down.append((symbol, "PE", score, "mover"))
    return sum((sorted(x, key=lambda m: m[2], reverse=True)[:top_n] for x in (up, down)), [])


def choose(candidates: list[tuple]) -> list[tuple]:
    """3 best CE and 3 best PE, news ahead of movers; filled up to 6 only when fewer than 4 were found."""
    ranked = sorted(candidates, key=lambda c: c[2] + (30 if c[3] == "news" else 0), reverse=True)
    chosen = [c for c in ranked if c[1] == "CE"][:3] + [c for c in ranked if c[1] == "PE"][:3]
    if len(chosen) < 4:
        chosen += [c for c in ranked if c not in chosen][:6 - len(chosen)]
    return chosen


def old_stop(entry: float, delta: float, iv: float, theta: float, vega: float, days_held: float = 1.0) -> float:
    """The old four-layer stop, never more than 20% below the entry."""
    level = 2 if iv > 0.30 else 1 if iv > 0.20 else 0
    gap = entry * abs(delta) * (0.18, 0.20, 0.22)[level] + (iv / 0.20 * entry * 0.05 if iv > 0.20 else 0.0)
    gap += abs(theta) * days_held * (1.5, 2.0, 2.5)[level] + abs(vega) * (5.0, 5.0, 7.5)[level]
    return round(max(entry - gap, entry * (1 - MAX_STOP)), 2)


def follow(bars: list[dict], i: int, stop: float, target: float) -> tuple[datetime, float, str]:
    for b in bars[i:]:
        if b["date"].time() >= rec.SQUARE_OFF:
            return b["date"], float(b["open"]), "15:25 exit"
        if b["low"] <= stop:
            return b["date"], min(stop, float(b["open"])), "stop"
        if b["high"] >= target:
            return b["date"], target, "target"
    return bars[-1]["date"], float(bars[-1]["close"]), "last price"


def price_trade(row: dict[str, Any], contract: dict, spot: float, when: datetime, prices: Any) -> dict[str, Any]:
    bars = prices.minutes("NFO:" + contract["tradingsymbol"], when.date())
    i = rec.first_trade_after(bars, when)
    if i is None:
        return {**row, "status": "option did not trade"}
    price, lot, dte = float(bars[i]["open"]), int(contract["lot_size"]), max(1, (contract["expiry"] - when.date()).days)
    iv = provider.implied_volatility(price, spot, contract["strike"], dte, opt_type=row["side"])
    delta, theta, vega = provider.calculate_greeks(spot, contract["strike"], dte, r=0.07, iv_pct=iv, opt_type=row["side"])
    stop, target = old_stop(price, delta, iv, theta, vega), round(price * (1 + TARGET), 2)
    lots = max(1, int(ACCOUNT * 0.01 / max((price - stop) * lot, 0.01)))
    if iv > 0.40 and lots > 1:
        lots = max(1, lots // 2)
    out_time, out, why = follow(bars, i, stop, target)
    bought, sold, qty = round(price * (1 + SLIP), 2), round(out * (1 - SLIP), 2), lots * lot
    net = (sold - bought) * qty - rules.option_round_trip_charges(bought, sold, qty)
    return {**row, "status": "done", "lots": lots, "lot_size": lot, "entry_time": f"{bars[i]['date']:%H:%M}", "entry": bought,
            "stop": stop, "target": target, "exit_time": f"{out_time:%H:%M}", "exit": sold, "exit_reason": why, "net": round(net)}


def run_day(day: date, instruments: list[dict], prices: Any, scan_dir: Path) -> list[dict[str, Any]]:
    names = sorted({i["name"] for i in instruments if i.get("segment") == "NFO-FUT" and not i["name"].startswith("NIFTY")} - rec.INDEXES)
    stocks, missing = {}, []
    for s in names:
        try:
            stocks[s] = prices.minutes("NSE:" + s, day), prices.previous_close("NSE:" + s, day)
        except Exception as e:
            missing.append(f"{s} ({type(e).__name__})")
    if missing:
        print(f"no share prices for {len(missing)}: {', '.join(missing[:8])}")
    if len(missing) > len(names) * 0.05:
        raise RuntimeError("too many shares without prices: the day is not recorded, run it again")
    if not any(b for b, _ in stocks.values()):
        return []                               # holiday
    rows, bought = [], set()
    for t in SCANS:
        when, seen, candidates = datetime.combine(day, t), set(), []
        for c in news_picks(scan_dir, when) + movers(stocks, when):
            if c[0] not in seen:
                seen.add(c[0])
                candidates.append(c)
        for symbol, side, score, source in choose([c for c in candidates if c[0] in stocks]):
            bars, prev = stocks[symbol]
            past = [b for b in bars if b["date"] < when]
            opts = [i for i in instruments if i["name"] == symbol and i["instrument_type"] == side and i["expiry"] >= day]
            if not past or not opts:
                continue
            spot, expiry = float(past[-1]["close"]), min(i["expiry"] for i in opts)
            contract = min((i for i in opts if i["expiry"] == expiry), key=lambda i: (abs(i["strike"] - spot), i["strike"]))
            if contract["tradingsymbol"] in bought:
                continue                        # the old trade monitor also counted an option once a day
            row = {**dict.fromkeys(FIELDS, ""), "date": f"{day}", "scan": f"{t:%H:%M}", "symbol": symbol, "side": side,
                   "source": source, "score": score, "contract": contract["tradingsymbol"],
                   "stock_move_pct": round((spot / prev - 1) * 100, 2) if prev else ""}
            try:
                row = price_trade(row, contract, spot, when, prices)
            except Exception as e:
                row["status"] = f"price error {type(e).__name__}"
            if row["status"] == "done":
                bought.add(contract["tradingsymbol"])
            rows.append(row)
    return rows


def current_plan(state: Path) -> dict[str, list[float]]:
    """Net result per trade of the live paper plan, by day, from the trade monitor's file."""
    try:
        trades = json.loads(state.read_text(encoding="utf-8"))["trades"].values()
    except (OSError, ValueError, KeyError):
        return {}
    out: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        if t.get("status") == "CLOSED" and t.get("close_price"):
            qty = t["lots"] * t["lot_size"]
            net = (t["close_price"] - t["entry_price"]) * qty - rules.option_round_trip_charges(t["entry_price"], t["close_price"], qty)
            out[f"{t['trade_date'][:4]}-{t['trade_date'][4:6]}-{t['trade_date'][6:]}"].append(net)
    return out


def report(rows: list[dict[str, Any]], live: dict[str, list[float]]) -> str:
    old: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        old[r["date"]] += [float(r["net"])] if r["status"] == "done" else []

    def cell(v: list[float]) -> str:
        return f"{len(v):>7}{sum(x > 0 for x in v):>5}{sum(v):>+11,.0f}"

    out = [f"{'':12}{'OLD PLAN':>23}{'CURRENT PLAN':>23}", f"{'Date':<12}" + f"{'Trades':>7}{'Won':>5}{'Net Rs':>11}" * 2]
    out += [f"{d:<12}{cell(old[d])}{cell(live.get(d, []))}" for d in sorted(old)]
    a, b = [x for v in old.values() for x in v], [x for d in old for x in live.get(d, [])]
    out.append(f"{'TOTAL':<12}{cell(a)}{cell(b)}")
    for name, v in (("Old", a), ("Current", b)):
        lost = -sum(x for x in v if x < 0)
        out.append(f"{name} plan profit factor: {sum(x for x in v if x > 0) / lost:.2f}" if lost else f"{name} plan: no losing trade yet")
    return "\n".join(out)


def main() -> int:
    p = argparse.ArgumentParser(description="Old intraday plan on paper, next to the current one. Read only.")
    p.add_argument("--scan-dir", type=Path, default=ROOT / "logs")
    p.add_argument("--out", type=Path, default=ROOT / "database" / "old_plan_paper.csv")
    p.add_argument("--state", type=Path, default=ROOT / "logs" / "intraday_trade_state.json")
    p.add_argument("--report", action="store_true")
    args = p.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    rows, now = rec.load(args.out), datetime.now()
    if not args.report:
        if now.time() < time_type(15, 30):
            print("Run after 15:30: today's prices are not complete yet.")
            return 1
        if any(r["date"] == f"{now:%Y-%m-%d}" for r in rows):
            print("Today is already recorded.")
        else:
            kite = provider.get_kite_client()
            if kite is None:
                print("No Kite login: nothing recorded.")
                return 1
            instruments, prices = provider.get_nfo_instruments(kite), rec.KitePrices(kite)
            # One quote call gives every share's token and official previous close, instead of 218 requests.
            keys = sorted({"NSE:" + i["name"] for i in instruments if i.get("segment") == "NFO-FUT"})
            for key, q in kite.quote(keys).items():
                prices.tokens[key], prices.cache[key, now.date(), "close"] = q["instrument_token"], float(q["ohlc"]["close"])
            rows += run_day(now.date(), instruments, prices, args.scan_dir)
            rec.save(args.out, rows, FIELDS)
    print(report(rows, current_plan(args.state)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
