"""Independent October 21 watchdog; read-only broker check, no engine start."""
import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path
import requests
from cloud_shadow_job import ROOT, IST, DAY, notify


def auth_issues():
    from NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT import resolve_zerodha_credentials
    key, token = resolve_zerodha_credentials()
    if not key or not token:
        return ["Kite credentials or access token missing; logging may not start."]
    try:
        response = requests.get("https://api.kite.trade/user/profile",
                                headers={"X-Kite-Version": "3", "Authorization": f"token {key}:{token}"},
                                timeout=20)
        if response.status_code in (401, 403):
            return ["Kite rejected authentication; refresh authentication before startup."]
        if response.status_code != 200 or response.json().get("status") != "success":
            return ["Kite authentication could not be verified; broker response unsuccessful."]
    except Exception:
        return ["Kite authentication could not be verified because of a network/response error."]
    return []


def startup_issues(now):
    issues = []
    result = subprocess.run(["pgrep", "-f", "[N]IFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py"],
                            capture_output=True, text=True, timeout=10)
    count = len(result.stdout.splitlines())
    if count != 1:
        issues.append(f"Expected one engine process; found {count}.")
    journals = sorted((ROOT / "logs/replay").glob("20261021T*.jsonl"))
    if not journals:
        return issues + ["No October 21 capture journal: logging has not started."]
    latest = max(journals, key=lambda p: p.stat().st_mtime)
    kinds = {}
    with latest.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.endswith("\n"):
                continue
            event = json.loads(line)
            kinds[event["kind"]] = event
    if "session_start" not in kinds:
        issues.append("Capture session start missing.")
    if "session_end" in kinds:
        issues.append("Latest capture session has already ended.")
    if (now.hour, now.minute) >= (9, 20):
        for kind in ("spot_sample", "option_sample"):
            event = kinds.get(kind)
            if not event or (now-datetime.fromisoformat(event["received_at"])).total_seconds() > 60:
                issues.append(f"{kind} missing or stale for over 60 seconds after market open.")
    return issues


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("auth", "startup"))
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if args.check_only:
        print("Watchdog imports OK; no broker request, engine start or Telegram message.")
        return
    now = datetime.now(IST)
    if str(now.date()) != DAY:
        return
    target = ROOT / "docs" / f"watchdog_{args.mode}_20261021_{now:%H%M}"
    target.parent.mkdir(exist_ok=True)
    try:
        issues = auth_issues() if args.mode == "auth" else startup_issues(now)
    except Exception as exc:
        issues = ["Watchdog could not verify health: " + type(exc).__name__]
    report = dict(mode=args.mode, time=now.isoformat(), issues=issues,
                  verdict="ACTION_REQUIRED" if issues else "CHECK_PASSED",
                  report_path=str(target.with_suffix(".json")))
    target.with_suffix(".json").write_text(json.dumps(report, indent=2))
    if issues:
        print("Failure alert delivered:", notify(report, target))
    else:
        print("Check passed; no failure alert needed.")


if __name__ == "__main__":
    main()
