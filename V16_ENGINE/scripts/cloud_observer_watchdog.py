"""Independent, date-scoped process watchdog. Never restarts any process."""
import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from cloud_shadow_job import ROOT, IST, DAY, notify

POLICIES = ("continuation", "continuation_ema9_5")


def process_counts(proc=Path("/proc")):
    counts = dict(supervisor=0, continuation=0, continuation_ema9_5=0)
    script = str(ROOT / "scripts/live_shadow_signals.py")
    for directory in proc.iterdir():
        if not directory.name.isdigit():
            continue
        try:
            args = directory.joinpath("cmdline").read_bytes().decode().split("\0")
            state = directory.joinpath("stat").read_text().rsplit(") ", 1)[1].split()[0]
        except (OSError, UnicodeError, IndexError):
            continue  # process exited or belongs to another user
        if script not in args or state in ("Z", "X") or "--check-only" in args:
            continue
        # flock/nice launchers also contain the script in their arguments.
        # Count only Python interpreters, including versioned venv executables.
        if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", Path(args[0]).name):
            continue
        if "--worker" in args:
            index = args.index("--worker") + 1
            if index < len(args) and args[index] in POLICIES:
                counts[args[index]] += 1
        else:
            counts["supervisor"] += 1
    return counts


def active(now):
    return now.date().isoformat() == DAY and (9, 12) <= (now.hour, now.minute) < (15, 25)


def assess(counts):
    return [f"{component}: expected one running process, found {count}. "
            + ("Failed to start or stopped; test signals unavailable." if count == 0 else
               "Duplicate observer processes; test signals may be duplicated.")
            for component, count in counts.items() if count != 1]


def check(now, counts, directory):
    directory.mkdir(parents=True, exist_ok=True)
    state_path = directory / "state.json"
    previous = json.loads(state_path.read_text()) if state_path.exists() else {}
    issues = assess(counts)
    signature = json.dumps(issues)
    incident = previous.get("incident", 0)
    if signature != previous.get("signature") and issues:
        incident += 1
    state = dict(time=now.isoformat(), counts=counts, signature=signature, incident=incident)
    temp = directory / "state.tmp"
    temp.write_text(json.dumps(state, indent=2))
    temp.replace(state_path)
    if not issues:
        print("Both observers and relay present; no alert.")
        return
    target = directory / f"incident_{incident}"
    report = dict(mode="observer", time=now.isoformat(), verdict="TEST_SIGNALS_UNAVAILABLE_OR_UNRELIABLE",
                  issues=issues + ["No engine or observer was restarted. Current trades and live strategy unchanged.",
                                   "Check docs/live_shadow_20261021 worker logs and outboxes."],
                  report_path=str(target.with_suffix(".json")))
    if not target.with_suffix(".json").exists():
        target.with_suffix(".json").write_text(json.dumps(report, indent=2))
    # notify remembers confirmed delivery per incident/destination; retries failures.
    print("Observer alert delivered:", notify(report, target))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if args.check_only:
        process_counts()
        print("Observer watchdog process inspection OK; no messages or restarts.")
        return
    now = datetime.now(IST)
    if active(now):
        check(now, process_counts(), ROOT / "docs/observer_watchdog_20261021")


if __name__ == "__main__":
    main()
