"""V16 paper engine health check: Telegram alert if the engine is not running properly.

Cron (Mon-Fri): 09:05, 09:20, then hourly 10:00-15:00. Silent on weekends and NSE holidays.
Each problem is reported once per day when it appears and once when it clears; at 09:20 one
"healthy" message confirms the morning start.

Checks
  * engine process is running (until 15:25)
  * today's stage10 log exists and was written in the last LOG_MAX_AGE_S seconds
  * Kite connected (Stage 8 printed "Status  : CONNECTED" today)
  * from 09:16: option-chain table printed recently and not mostly rejected by the data guard

    python v16_health_check.py [--now "2026-12-22 09:20"] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date, datetime, time as time_type
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
STAGE = Path(__file__).resolve().parents[1]
LOG_DIR = STAGE / "logs"
STATE_DIR = LOG_DIR / "health"
ENGINE_PATTERN = f"{STAGE}/scripts/NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py"
LOG_MAX_AGE_S = 300
CHAIN_RECENT_BYTES = 400_000        # ~ last 4-5 minutes of the stage10 log
TABLE_MARKER = "OPTION OI / PRICE ACTION"
REJECT_MARKER = "OPTION CHAIN REJECTED"
ENGINE_START, CHAIN_START, ENGINE_STOP = time_type(9, 5), time_type(9, 16), time_type(15, 25)


def is_trading_day(day: date) -> bool:
    if day.weekday() >= 5:
        return False
    try:
        data = json.loads((STAGE / "market_holidays.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True                    # unknown calendar: check anyway rather than stay silent
    items = data.get("holidays", data) if isinstance(data, dict) else data
    days = set()
    for item in items or []:
        value = item.get("date") if isinstance(item, dict) else item
        if value:
            days.add(str(value)[:10])
    return day.isoformat() not in days


def engine_running() -> bool:
    out = subprocess.run(["pgrep", "-f", ENGINE_PATTERN], capture_output=True, text=True)
    return out.returncode == 0 and bool(out.stdout.strip())


def tail_text(path: Path, nbytes: int) -> str:
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - nbytes))
        return fh.read().decode("utf-8", errors="ignore")


def run_checks(now: datetime, running: bool) -> list[str]:
    problems = []
    t = now.time()
    log = LOG_DIR / f"stage10_output_{now:%Y%m%d}.log"
    if t < ENGINE_STOP and not running:
        problems.append("V16 engine is NOT running")
    if not log.exists():
        problems.append(f"No log for today ({log.name}): the 09:00 start did not happen")
        return problems
    age = now.timestamp() - log.stat().st_mtime
    if t < ENGINE_STOP and age > LOG_MAX_AGE_S:
        problems.append(f"Engine log not updated for {age / 60:.0f} min (engine stuck?)")
    head = log.open("rb").read(200_000).decode("utf-8", errors="ignore")
    if "Status  : CONNECTED" not in head:
        problems.append("Kite not connected (login failed or token missing)")
    if CHAIN_START <= t < ENGINE_STOP:
        recent = tail_text(log, CHAIN_RECENT_BYTES)
        tables, rejects = recent.count(TABLE_MARKER), recent.count(REJECT_MARKER)
        if tables == 0 and rejects == 0:
            problems.append("No option-chain data in the last few minutes")
        elif rejects >= max(3, tables):
            problems.append(f"Option-chain data rejected {rejects}x recently (stale/incomplete quotes): no new entries")
    return problems


def load_state(day: date) -> dict:
    p = STATE_DIR / f"health_{day:%Y%m%d}.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {"open": [], "healthy_sent": False}


def save_state(day: date, state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / f"health_{day:%Y%m%d}.json").write_text(json.dumps(state))


def send(text: str, dry_run: bool) -> bool:
    if dry_run:
        print("TELEGRAM:", text.replace("\n", " | "))
        return True
    sys.path.insert(0, str(STAGE / "scripts"))
    from telegram_gui import get_telegram_gui
    return get_telegram_gui().send_sync(text)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", help="override time, 'YYYY-MM-DD HH:MM' IST (testing)")
    ap.add_argument("--dry-run", action="store_true", help="print messages instead of sending")
    ap.add_argument("--assume-running", choices=("yes", "no"), help="testing: skip the process check")
    args = ap.parse_args()
    now = (datetime.strptime(args.now, "%Y-%m-%d %H:%M").replace(tzinfo=IST) if args.now
           else datetime.now(IST))
    if not is_trading_day(now.date()) or now.time() < ENGINE_START:
        print(f"{now:%Y-%m-%d %H:%M} not a check time (weekend/holiday/before 09:05)")
        return 0
    running = engine_running() if args.assume_running is None else args.assume_running == "yes"
    problems = run_checks(now, running)
    state = load_state(now.date())
    stamp = f"{now:%d %b %H:%M} IST"
    new = [p for p in problems if p not in state["open"]]
    cleared = [p for p in state["open"] if p not in problems]
    if new:
        send("🚨 <b>V16 HEALTH ALERT</b> (" + stamp + ")\n" + "\n".join(f"• {p}" for p in new)
             + "\n\nCheck the VM: v16_stage_20261218/logs", args.dry_run)
    if cleared:
        send("✅ <b>V16 recovered</b> (" + stamp + ")\n" + "\n".join(f"• fixed: {p}" for p in cleared),
             args.dry_run)
    if not problems and not state["healthy_sent"] and now.time() >= CHAIN_START:
        send("✅ <b>V16 healthy</b> (" + stamp + ")\nEngine running, Kite connected, option-chain data fresh.",
             args.dry_run)
        state["healthy_sent"] = True
    state["open"] = problems
    save_state(now.date(), state)
    print(f"{now:%Y-%m-%d %H:%M} problems={problems or 'none'}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
