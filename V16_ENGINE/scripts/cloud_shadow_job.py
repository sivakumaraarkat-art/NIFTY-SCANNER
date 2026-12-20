"""VM-native, date-scoped capture checks; never starts or modifies trading."""
import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import time
from html import escape
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
IST = ZoneInfo("Asia/Kolkata")
DAY = "2026-10-21"


def telegram_summary(report):
    title = {"health": "LOGGING CHECK", "compare": "THREE-WAY SHADOW COMPARISON",
             "auth": "KITE AUTHENTICATION ALERT", "startup": "ENGINE / LOGGING STARTUP ALERT",
             "observer": "TEST SHADOW OBSERVER ALERT"}.get(report["mode"], "VM ALERT")
    lines = [f"October 21 — {title}", report.get("time", ""),
             "Data quality: " + report["verdict"]]
    warnings = list(report.get("issues", []))
    for session in report.get("sessions", []):
        warnings.extend(session.get("issues", []))
        for kind, stats in session.get("cadence", {}).items():
            lines.append(f"{kind}: {stats['count']} samples; median {stats['median_seconds']}s; max {stats['maximum_seconds']}s; gaps {stats['gaps_above_limit']}")
    for result in report.get("results", []):
        lines.append(f"{result['policy']}: {result['trades']} trades; {result['points']:+.2f} gross premium points")
        for field in ("unresolved", "entries_without_structure", "missing_or_stale_quote_reads"):
            if result.get(field):
                warnings.append(f"{result['policy']}: {field}={result[field]}")
        for field, value in result.get("capture_issues", {}).items():
            if value:
                warnings.append(f"{result['policy']}: {field}={value}")
    startup = report.get("startup_report", {})
    warnings.extend("Startup: " + x for x in startup.get("issues", []))
    for session in startup.get("sessions", []):
        warnings.extend("Startup: " + x for x in session.get("issues", []))
    if warnings:
        lines.append("WARNINGS: " + "; ".join(sorted(set(warnings))))
    if report["mode"] == "compare" and not report.get("results"):
        lines.append("Comparison not completed; no filter ranking.")
    lines.append("Shadow estimates only. Live strategy unchanged. No automatic promotion.")
    lines.append("Full report: " + report.get("report_path", "docs/" + ("capture_health" if report["mode"] == "health" else "shadow_comparison") + "_20261021.md"))
    return "<pre>" + escape("\n".join(lines)[:3000]) + "</pre>"


def notify(report, target):
    """Deliver from this cron process; save per-destination status without secrets."""
    from telegram_gui import get_telegram_gui
    import requests
    gui = get_telegram_gui()
    status_path = target.with_suffix(".telegram.json")
    status = json.loads(status_path.read_text()) if status_path.exists() else {}
    if not gui.configured:
        status["error"] = "Existing Telegram connection not configured"
        status_path.write_text(json.dumps(status))
        return False
    message = telegram_summary(report)
    for index, chat_id in enumerate(gui.chat_ids):
        key = str(index)
        if status.get(key) == "delivered":
            continue
        for attempt in range(3):
            try:
                response = requests.post(
                    f"https://api.telegram.org/bot{gui.bot_token}/sendMessage",
                    json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"},
                    timeout=20)
                if response.ok and response.json().get("ok"):
                    status[key] = "delivered"
                    break
                status[key] = "delivery_failed"
            except Exception:
                status[key] = "delivery_failed"
            if attempt < 2:
                time.sleep(3)
        status_path.write_text(json.dumps(status), encoding="utf-8")
    return all(status.get(str(i)) == "delivered" for i in range(len(gui.chat_ids)))


def inspect(path, complete=False, now=None):
    now = now or datetime.now(IST)
    issues, times, kinds = [], {"spot_sample": [], "option_sample": []}, {}
    first = last = None
    previous = 0
    start = datetime.fromisoformat(DAY + "T09:15:00").replace(tzinfo=IST)
    end = min(now, datetime.fromisoformat(DAY + "T15:25:00").replace(tzinfo=IST))
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.endswith("\n") and not complete:
                issues.append("Active trailing partial line excluded")
                break
            try:
                event = json.loads(line)
                stamp = datetime.fromisoformat(event["received_at"]).astimezone(IST)
                if event.get("schema") != 1 or event["seq"] != previous + 1:
                    issues.append("Schema or sequence discontinuity")
                if event.get("dropped") or event.get("writer_errors"):
                    issues.append("Dropped events or writer errors")
                if last and (event["monotonic_ns"] < last["monotonic_ns"] or
                             stamp < datetime.fromisoformat(last["received_at"]).astimezone(IST)):
                    issues.append("Clock moved backwards")
                previous = event["seq"]
                first = first or event
                last = event
                kind = event["kind"]
                kinds[kind] = kinds.get(kind, 0) + 1
                if start <= stamp <= end:
                    if kind in times:
                        times[kind].append(stamp)
                    if kind in ("quote_error", "capture_gap"):
                        issues.append(kind)
            except (ValueError, KeyError, TypeError):
                issues.append("Malformed journal event")
                break
    if not first or first.get("kind") != "session_start":
        issues.append("Missing session start")
    else:
        if first.get("initial_position"):
            issues.append("Recovered initial position")
        expected = ("NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py", "nifty_contract_selector.py",
                    "production_config.json", "market_holidays.json", "replay_capture.py",
                    "shadow_continuation.py", "backtest_production_replay.py")
        for name in expected:
            source = ROOT / name if name.endswith(".json") else ROOT / "scripts" / name
            if not source.exists() or first.get("hashes", {}).get(name) != hashlib.sha256(source.read_bytes()).hexdigest():
                issues.append("Source mismatch: " + name)
    if complete and (not last or last.get("kind") != "session_end"):
        issues.append("Missing session end")
    for kind in ("instrument_cache", "stage9_complete"):
        if not kinds.get(kind):
            issues.append("Missing " + kind)
    cadence = {}
    for kind, stamps in times.items():
        limit = 3 if kind == "spot_sample" else 6
        gaps = [(b-a).total_seconds() for a, b in zip(stamps, stamps[1:])]
        cadence[kind] = dict(count=len(stamps), median_seconds=statistics.median(gaps) if gaps else None,
                            maximum_seconds=max(gaps, default=None),
                            gaps_above_limit=sum(g > limit for g in gaps),
                            first=stamps[0].isoformat() if stamps else None,
                            last=stamps[-1].isoformat() if stamps else None)
        if not stamps or (stamps[0]-start).total_seconds() > 60 or (end-stamps[-1]).total_seconds() > 60:
            issues.append("Missing market boundary coverage: " + kind)
        if any(g > limit for g in gaps):
            issues.append("Cadence gaps: " + kind)
    return dict(journal=str(path), issues=sorted(set(issues)), cadence=cadence, event_counts=kinds)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("health", "compare"))
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if args.check_only:
        assert (ROOT / "scripts/shadow_continuation.py").exists()
        print("Job configuration OK; no capture or trading process started.")
        return
    now = datetime.now(IST)
    if str(now.date()) != DAY:
        print("Date guard: no work outside October 21, 2026.")
        return
    docs = ROOT / "docs"
    docs.mkdir(exist_ok=True)
    health = docs / "capture_health_20261021.json"
    prefix = "capture_health" if args.mode == "health" else "shadow_comparison"
    target = docs / (prefix + "_20261021")
    if target.with_suffix(".json").exists():
        print("Existing report preserved; retrying undelivered notifications only.")
        notify(json.loads(target.with_suffix(".json").read_text()), target)
        return
    report = dict(time=now.isoformat(), mode=args.mode, repairs=[],
                  repair_policy="No unattended code edits or engine restarts. Preserve originals and report required intervention.",
                  issues=[], sessions=[])
    paths = sorted((ROOT / "logs/replay").glob("20261021T*.jsonl"))
    if len(paths) != 1:
        report["issues"].append("Expected one continuous session; found " + str(len(paths)))
    if args.mode == "compare":
        if not health.exists():
            report["issues"].append("Startup health report missing")
        else:
            report["startup_report"] = json.loads(health.read_text())
            if report["startup_report"].get("issues") or any(s["issues"] for s in report["startup_report"].get("sessions", [])):
                report["issues"].append("Startup issues require review; no automatic ranking")
    for path in paths:
        try:
            session = inspect(path, args.mode == "compare", now)
        except Exception as exc:
            session = dict(journal=str(path), issues=["Inspection failed: " + type(exc).__name__])
        report["sessions"].append(session)
    unreliable = report["issues"] or any(s["issues"] for s in report["sessions"])
    report["verdict"] = "UNSUITABLE_PENDING_REVIEW" if unreliable else "HEALTHY_SO_FAR"
    if args.mode == "compare" and not unreliable:
        output = docs / ("shadow_20261021_cloud_" + now.strftime("%H%M%S"))
        result = subprocess.run([sys.executable, str(ROOT / "scripts/shadow_continuation.py"),
                                 "--journal", str(paths[0]), "--output", str(output)],
                                cwd=ROOT, capture_output=True, text=True, timeout=3600)
        report["output"] = str(output)
        report["returncode"] = result.returncode
        report["verdict"] = "UNSUITABLE_PENDING_REVIEW"
        (docs / "shadow_comparison_20261021_runner.log").write_text(result.stdout + result.stderr)
        if result.returncode == 0:
            results = json.loads((output / "comparison.json").read_text())
            report["results"] = results
            bad = any(r.get("unresolved") or r.get("entries_without_structure") or
                      r.get("missing_or_stale_quote_reads") or any(r.get("capture_issues", {}).values()) for r in results)
            report["verdict"] = "DIAGNOSTIC_ONLY" if bad else "VALID_RECORDED_COMPARISON_NOT_PROOF_OF_SUPERIORITY"
    target.with_suffix(".json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    target.with_suffix(".md").write_text(
        "# October 21 cloud " + args.mode + "\n\n" + report["verdict"] +
        "\n\nOriginal journals and live strategy are unchanged. Any gaps require review; no automatic promotion.\n\n```json\n" +
        json.dumps(report, indent=2) + "\n```\n", encoding="utf-8")
    print(report["verdict"], target.with_suffix(".md"))
    print("Telegram delivered:", notify(report, target))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if str(datetime.now(IST).date()) == DAY and "--check-only" not in sys.argv:
            mode = "health" if "health" in sys.argv else "compare"
            failure = dict(mode=mode, time=datetime.now(IST).isoformat(),
                           verdict="JOB_FAILED_NO_RELIABLE_CONCLUSION",
                           issues=["Job failed: " + type(exc).__name__])
            target = ROOT / "docs" / ("cloud_shadow_" + mode + "_failure_20261021")
            target.parent.mkdir(exist_ok=True)
            target.with_suffix(".json").write_text(json.dumps(failure))
            try:
                notify(failure, target)
            except Exception:
                print("Telegram failure notification could not be delivered")
        raise
