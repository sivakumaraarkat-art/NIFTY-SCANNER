"""Nightly shadow comparison: replay today's V16 session through the current rules and
candidate rule sets, keep a running total, and send the comparison to Telegram.

Paper/replay only: nothing here changes the live engine or its rules.

    python v16_nightly_compare.py                 # today's session (cron, after the close)
    python v16_nightly_compare.py --day 20261218  # any recorded day
    python v16_nightly_compare.py --dry-run       # print instead of sending / saving
"""
from __future__ import annotations

import argparse
import csv
import importlib
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SCRIPTS = Path(__file__).resolve().parent
STAGE = SCRIPTS.parent
LOG_DIR = STAGE / "logs"
HISTORY = LOG_DIR / "compare" / "compare_history.csv"
sys.path.insert(0, str(SCRIPTS))

# name -> v16_rules overrides. "current" must stay empty: it is the live rule set.
VARIANTS = {
    "current": {},
    "cand_A_stop9": {"STAGNATION_MINUTES": 10 ** 6, "TRAIL_DISTANCE_R": 0.6, "TIER1_R": 1.3,
                     "TARGET_R": 3.0, "STRONG_TARGET_R": 3.4},
    "cand_B_stag30": {"STAGNATION_MINUTES": 30, "TRAIL_DISTANCE_R": 0.6},
}
LABELS = {"current": "Current V16", "cand_A_stop9": "Cand A (no stagnation, lock 1.3R, 3.4R target)",
          "cand_B_stag30": "Cand B (30-min stagnation, 0.6R trail)"}


def lot_qty() -> int:
    try:
        return int(json.loads((STAGE / "production_config.json").read_text())["trading"]["lot_size"])
    except (OSError, ValueError, KeyError):
        return 65


def charges(e: float, x: float, q: int) -> float:
    import NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT as engine
    return float(engine.option_round_trip_charges(e, x, q))


def replay_day(log: Path, overrides: dict) -> list[dict]:
    import backtest_production_replay as bpr
    from backtest_entry_filters import parse_log
    import v16_rules
    importlib.reload(v16_rules)                      # back to the live parameters
    for key, value in overrides.items():
        if not hasattr(v16_rules, key):
            raise KeyError(f"v16_rules has no parameter {key}")
        setattr(v16_rules, key, value)
    snaps, _, _ = parse_log(log)
    trades = []
    for day in sorted({s["time"].date() for s in snaps}):
        session = [s for s in snaps if s["time"].date() == day]
        if len(session) < 100:
            continue
        out = Path(tempfile.mkdtemp()) / "r"
        bpr.replay(session, "strict", "monitor_first", out, rules_version="v16")
        f = out / "trades.csv"
        if f.exists():
            trades += list(csv.DictReader(f.open()))
    importlib.reload(v16_rules)
    return trades


def summarise(trades: list[dict], qty: int) -> dict:
    nets = []
    for t in trades:
        e, x = float(t["entry"]), float(t["exit"])
        nets.append((x - e) * qty - charges(e, x, qty))
    return {"trades": len(nets), "wins": sum(n > 0 for n in nets), "net": round(sum(nets), 2)}


def load_history() -> list[dict]:
    if not HISTORY.exists():
        return []
    return list(csv.DictReader(HISTORY.open()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", help="YYYYMMDD (default: today IST)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--log", help="testing: replay this log file instead of today's V16 log")
    args = ap.parse_args()
    day = args.day or datetime.now(IST).strftime("%Y%m%d")
    log = Path(args.log) if args.log else LOG_DIR / f"stage10_output_{day}.log"
    if not log.exists() or log.stat().st_size < 500_000:
        print(f"{day}: no full V16 session log ({log.name}); nothing to compare")
        return 0
    qty = lot_qty()
    today = {name: summarise(replay_day(log, ov), qty) for name, ov in VARIANTS.items()}

    history = [r for r in load_history() if r["day"] != day]
    for name, s in today.items():
        history.append({"day": day, "variant": name, "qty": qty, **s})
    if not args.dry_run:
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        with HISTORY.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["day", "variant", "qty", "trades", "wins", "net"])
            w.writeheader()
            w.writerows(history)
    days = sorted({r["day"] for r in history})
    total = {n: sum(float(r["net"]) for r in history if r["variant"] == n) for n in VARIANTS}
    trades_total = {n: sum(int(r["trades"]) for r in history if r["variant"] == n) for n in VARIANTS}

    lines = [f"📊 <b>V16 nightly rule comparison</b> — {datetime.strptime(day, '%Y%m%d'):%d %b %Y}",
             f"Replay of today's session, qty {qty}, after charges. Paper only.", "",
             "<b>Today</b>"]
    for n in VARIANTS:
        s = today[n]
        lines.append(f"• {LABELS[n]}: <code>{s['trades']}</code> trades, "
                     f"<code>₹{s['net']:+,.0f}</code>")
    lines += ["", f"<b>Running total</b> ({len(days)} session{'s' if len(days) != 1 else ''} since {datetime.strptime(days[0], '%Y%m%d'):%d %b %Y})"]
    best = max(total, key=total.get)
    for n in VARIANTS:
        mark = " ⭐" if n == best and total[n] > total["current"] else ""
        lines.append(f"• {LABELS[n]}: <code>₹{total[n]:+,.0f}</code> ({trades_total[n]} trades){mark}")
    lines += ["", "<i>Live engine keeps the current rules. Decide on a switch only after 40+ sessions.</i>"]
    text = "\n".join(lines)
    if args.dry_run:
        print(text)
        return 0
    from telegram_gui import get_telegram_gui
    ok = get_telegram_gui().send_sync(text)
    print(text)
    print("telegram sent:", ok)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
