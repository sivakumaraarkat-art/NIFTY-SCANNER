"""Nightly shadow comparison: replay today's V16 session through the current rules and
candidate rule sets, keep a running total, and send the comparison to Telegram.

Paper/replay only: nothing here changes the live engine or its rules.

The replay uses the engine's own capture (logs/replay/*.jsonl: NIFTY every 2 s, options
every 4 s), so it sees what live saw. The current rules must reproduce the trades live
really took; a day that does not is reported but kept out of the running total. Days
without a capture fall back to the 30-second text log, are marked approximate and are
not counted either.

    python v16_nightly_compare.py                 # today's session (cron, after the close)
    python v16_nightly_compare.py --day 20261218  # any recorded day
    python v16_nightly_compare.py --dry-run       # print instead of sending / saving
    python v16_nightly_compare.py --no-telegram   # save the result without sending it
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

# Replay-only option (not a v16_rules parameter); it needs the 2-second capture.
OVEREXTENDED = "OVEREXTENDED_BLOCK_MINUTES"
# Replay-only option: moves only the stop (and emergency stop) this many times further away.
# Target, profit locks, trail and stagnation stay as live. 4/3 = 12% stop, 5/3 = 15% (live 9%).
STOP_WIDTH = "STOP_WIDTH"

# name -> v16_rules overrides. "current" must stay empty: it is the live rule set.
VARIANTS = {
    "current": {},
    "cand_A_stop9": {"STAGNATION_MINUTES": 10 ** 6, "TRAIL_DISTANCE_R": 0.6, "TIER1_R": 1.3,
                     "TARGET_R": 3.0, "STRONG_TARGET_R": 3.4},
    "cand_B_stag30": {"STAGNATION_MINUTES": 30, "TRAIL_DISTANCE_R": 0.6},
    "cand_C_over60": {OVEREXTENDED: 60},
    "cand_D_no_lock2": {"TIER2_R": 99.0},
    "cand_E_stop12": {STOP_WIDTH: 4 / 3},
    "cand_F_stop15": {STOP_WIDTH: 5 / 3},
}
LABELS = {"current": "Current V16", "cand_A_stop9": "Cand A (no stagnation, lock 1.3R, 3.4R target)",
          "cand_B_stag30": "Cand B (30-min stagnation, 0.6R trail)",
          "cand_C_over60": "Cand C (overextended block ends after 60 min)",
          "cand_D_no_lock2": "Cand D (no second profit lock)",
          "cand_E_stop12": "Cand E (12% stop, rest as live)",
          "cand_F_stop15": "Cand F (15% stop, rest as live)"}


def lot_qty() -> int:
    try:
        return int(json.loads((STAGE / "production_config.json").read_text())["trading"]["lot_size"])
    except (OSError, ValueError, KeyError):
        return 65


def charges(e: float, x: float, q: int) -> float:
    import NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT as engine
    return float(engine.option_round_trip_charges(e, x, q))


def widen_stop(rules, times: float):
    """Replay only: the next reload of v16_rules puts the live stop back."""
    live_setup = rules.setup_risk

    def setup_risk(paper, option_ltp, report):
        live_setup(paper, option_ltp, report)
        distance = paper.v14_initial_risk_points * times
        paper.stop_loss = float(option_ltp) - distance
        paper.v14_emergency_sl = float(option_ltp) - distance * rules.EMERGENCY_R

    rules.setup_risk = setup_risk


def apply_rules(overrides: dict):
    """Live v16_rules parameters plus the variant's overrides."""
    import v16_rules
    importlib.reload(v16_rules)                      # back to the live parameters
    for key, value in overrides.items():
        if key == STOP_WIDTH:
            widen_stop(v16_rules, value)
            continue
        if not hasattr(v16_rules, key):
            raise KeyError(f"v16_rules has no parameter {key}")
        setattr(v16_rules, key, value)


def replay_capture_day(events: list[dict], overrides: dict) -> list[dict]:
    """Exact replay of the recorded session; raises if a trade could not be closed."""
    import v16_capture_replay as vcr
    overrides = dict(overrides)
    minutes = overrides.pop(OVEREXTENDED, None)
    apply_rules(overrides)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            result = vcr.replay_events(events, Path(tmp) / "r", overextended_minutes=minutes)
    finally:
        apply_rules({})
    if result["unresolved"]:
        raise RuntimeError(f"trade {result['unresolved']} still open at the end of the capture")
    return result["trades"]


def replay_day(log: Path, overrides: dict) -> list[dict]:
    """Approximate replay from the 30-second text log (only when no capture exists)."""
    import backtest_production_replay as bpr
    from backtest_entry_filters import parse_log
    apply_rules(overrides)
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
    apply_rules({})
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
    ap.add_argument("--no-telegram", action="store_true", help="save, but do not send")
    ap.add_argument("--log", help="testing: replay this text log instead of the capture")
    args = ap.parse_args()
    day = args.day or datetime.now(IST).strftime("%Y%m%d")
    log = Path(args.log) if args.log else LOG_DIR / f"stage10_output_{day}.log"
    if not log.exists() or log.stat().st_size < 500_000:
        print(f"{day}: no full V16 session log ({log.name}); nothing to compare")
        return 0
    qty = lot_qty()
    import v16_capture_replay as vcr
    captures = [] if args.log else vcr.find_captures(LOG_DIR / "replay", day)
    live = vcr.live_trades(STAGE / "csv" / f"stage10_paper_trades_{day}.csv")
    if captures:
        events, quality = vcr.load_events(captures)
        runs = {name: replay_capture_day(events, ov) for name, ov in VARIANTS.items()}
        problem = ("no live trade file to check against" if live is None
                   else vcr.mismatch(live, runs["current"]))
        if problem and quality["files"] > 1:
            problem += f" (engine restarted, {quality['files']} captures)"
    else:
        runs = {name: replay_day(log, ov) for name, ov in VARIANTS.items()
                if OVEREXTENDED not in ov}
        problem = "no tick capture; approximate replay from the 30-second log"
    today = {name: summarise(trades, qty) for name, trades in runs.items()}

    history = [r for r in load_history() if r["day"] != day]
    if problem is None:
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
    if live is not None:
        s = summarise(live, qty)
        lines.append(f"• Live engine: <code>{s['trades']}</code> trades, "
                     f"<code>₹{s['net']:+,.0f}</code>")
    for n in today:
        s = today[n]
        lines.append(f"• {LABELS[n]}: <code>{s['trades']}</code> trades, "
                     f"<code>₹{s['net']:+,.0f}</code>")
    lines.append("✅ Replay matches the live trades." if problem is None
                 else f"⚠️ Not counted: {problem}.")
    since = f" since {datetime.strptime(days[0], '%Y%m%d'):%d %b %Y}" if days else ""
    lines += ["", f"<b>Running total</b> ({len(days)} session{'s' if len(days) != 1 else ''}{since})"]
    best = max(total, key=total.get)
    for n in VARIANTS:
        mark = " ⭐" if n == best and total[n] > total["current"] else ""
        lines.append(f"• {LABELS[n]}: <code>₹{total[n]:+,.0f}</code> ({trades_total[n]} trades){mark}")
    lines += ["", "<i>Live engine keeps the current rules. Decide on a switch only after 40+ sessions.</i>"]
    text = "\n".join(lines)
    if args.dry_run:
        print(text)
        return 0
    if args.no_telegram:
        print(text)
        return 0
    from telegram_gui import get_telegram_gui
    ok = get_telegram_gui().send_sync(text)
    print(text)
    print("telegram sent:", ok)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
