"""15:45: how today's hourly stock watch picks actually did, plus the running score. Telegram only, no orders.

Separate from the 4 PM summary, which covers the paper option trades of the 10:20 and 10:50 scans.
A stock counts once a day, from the first hour it was picked: the price shown in that alert against the last price
before 15:25, in the direction of the pick. Share price moves before costs, not option profit.

    python src/scanners/stock_watch_results.py              # send and save
    python src/scanners/stock_watch_results.py --dry-run    # print only
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from datetime import datetime, time as time_type, timedelta
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.scanners import options_data_provider as provider  # noqa: E402
from src.scanners import run_options_intraday_scan_powerful_sl as scan  # noqa: E402
from telegram_alerts import tg_ui as ui  # noqa: E402

LAST_PRICE_BEFORE = time_type(15, 25)
ENOUGH_PICKS = 40


def read_rows(path: Path) -> list[dict]:
    rows = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                rows.append(json.loads(line))
    return rows


def first_picks(runs: list[dict]) -> list[dict]:
    """Each stock once, from its first alert of the day."""
    first: dict[str, dict] = {}
    for run in sorted(runs, key=lambda r: r["time"]):
        for c in run.get("picks", []):
            first.setdefault(c["symbol"], {"symbol": c["symbol"], "side": c["side"], "score": c["score"], "time": run["time"],
                                           "price": float(c["ltp"]), "reasons": c.get("reasons", [])})
    return list(first.values())


def grade(pick: dict, candles: list[dict]) -> Optional[dict]:
    """Result in % in the pick's direction (+ = right way), or None without prices after the alert."""
    start = datetime.fromisoformat(pick["time"])
    after = [c for c in candles if c["date"].replace(tzinfo=None) >= start.replace(second=0, microsecond=0) + timedelta(minutes=1)
             and c["date"].date() == start.date() and c["date"].time() < LAST_PRICE_BEFORE]
    if not after or pick["price"] <= 0:
        return None
    sign = 1 if pick["side"] == "UP" else -1
    move = lambda price: (price / pick["price"] - 1) * 100 * sign  # noqa: E731
    best = max(move(c["high"] if sign > 0 else c["low"]) for c in after)
    return dict(pick, last=after[-1]["close"], result_pct=round(move(after[-1]["close"]), 2), best_pct=round(max(best, 0.0), 2))


def candles_for(kite: Any, picks: list[dict], now: datetime) -> dict[str, list[dict]]:
    quotes = kite.quote([f"NSE:{p['symbol']}" for p in picks])
    found: dict[str, list[dict]] = {}
    for p in picks:
        token = (quotes.get(f"NSE:{p['symbol']}") or {}).get("instrument_token")
        for wait in (0.4, 1.5, 3.0):
            if not token:
                break
            time.sleep(wait)
            with contextlib.suppress(Exception):
                found[p["symbol"]] = kite.historical_data(token, now.replace(hour=9, minute=15, second=0, microsecond=0), now, "minute")
                break
    return found


def score_line(rows: list[dict]) -> str:
    right = sum(r["result_pct"] > 0 for r in rows)
    return f"{right} of {len(rows)} right ({100 * right / len(rows):.0f}%), average {sum(r['result_pct'] for r in rows) / len(rows):+.2f}%"


def render(today: list[dict], missing: list[str], total: list[dict], runs: int, now: datetime, problem: str = "") -> str:
    blocks = [ui.header("📋", "Stock watch · results", f"{now:%a %d %b %Y} · {runs} of 6 scans ran")]
    if problem:
        blocks.append(f"⚠️ {ui.esc(problem)}")
    elif not today and not missing:
        blocks.append("No stock was picked today." if runs else "⚠️ No hourly scan ran today: please check the VM.")
    if today:
        blocks.append(f"\n<b>Today:</b> {ui.esc(score_line(today))}\n")
        for r in today:
            blocks.append(f"{'✅' if r['result_pct'] > 0 else '❌'} <b>{ui.esc(r['symbol'])}</b> {'▲' if r['side'] == 'UP' else '▼'} "
                          f"{r['time'][11:16]} · {ui.rupees(r['price'])} → {ui.rupees(r['last'])} · <b>{r['result_pct']:+.2f}%</b> "
                          f"<i>(best {r['best_pct']:+.1f}%)</i>")
    if missing:
        blocks.append(f"⚪ No prices for: {ui.esc(', '.join(missing))}")
    if total:
        days = len({r["time"][:10] for r in total})
        blocks.append(f"\n<b>So far, {ui.plural(days, 'day')}:</b> {ui.esc(score_line(total))}")
        if len(total) < ENOUGH_PICKS:
            blocks.append(ui.note(f"Too few to judge yet: {len(total)} of {ENOUGH_PICKS} picks."))
    blocks.append("\n" + ui.note("+ means the share moved the way of the pick, from the alert to 15:25. Before costs; not option profit. "
                                 "Paper option trades are in the 4 PM summary."))
    return ui.join(*blocks)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the message; send and save nothing")
    args = ap.parse_args()
    now = scan.now_ist()
    if not scan.is_trading_day():
        print("Not a trading day.")
        return 0
    if not args.dry_run and now.time() < time_type(15, 30):
        print("Too early: the results are ready after 15:30.")
        return 0

    log_dir = ROOT / "logs"
    runs = read_rows(log_dir / f"watch_only_{now:%Y%m%d}.jsonl")
    picks, today, missing, problem = first_picks(runs), [], [], ""
    if picks:
        try:
            kite = provider.get_kite_client()
            if kite is None:
                raise ConnectionError("no Kite login")
            candles = candles_for(kite, picks, now)
            for p in picks:
                r = grade(p, candles.get(p["symbol"], []))
                today.append(r) if r else missing.append(p["symbol"])
        except Exception as e:
            print(f"Results failed: {type(e).__name__}: {e}")
            today, missing, problem = [], [], f"Prices could not be read, so today's {len(picks)} picks are not graded."

    store = ROOT / "data" / "stock_watch_score.jsonl"      # not in logs/: the Saturday archive empties that folder
    total = [r for r in read_rows(store) if r["time"][:10] != f"{now:%Y-%m-%d}"] + today      # a second run replaces today's rows
    text = render(today, missing, total, len(runs), now, problem)
    print(ui.strip_html(text))
    if args.dry_run:
        return 0
    if today:
        store.parent.mkdir(exist_ok=True)
        fresh = store.with_suffix(".tmp")
        fresh.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in total), encoding="utf-8")
        fresh.replace(store)
    from telegram_alerts.options_alert_sender import _send_tg
    sent = _send_tg(text)
    print("Telegram sent." if sent else "Telegram NOT sent.")
    return 0 if sent else 1


if __name__ == "__main__":
    raise SystemExit(main())
