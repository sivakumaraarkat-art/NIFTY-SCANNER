"""October 21 journal-following shadow workers and separate Telegram relay.

Workers have broker/network calls blocked by run_shadow. Only the parent relay
sends messages. Neither component starts or modifies the production engine.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
IST = ZoneInfo("Asia/Kolkata")
DAY = "2026-10-21"
POLICIES = ("continuation", "continuation_ema9_5")
SOURCES = ("NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py", "nifty_contract_selector.py",
           "production_config.json", "market_holidays.json", "replay_capture.py",
           "shadow_continuation.py", "backtest_production_replay.py")


def verify_sources(first):
    if first.get("kind") != "session_start" or first.get("initial_position"):
        raise ValueError("Missing clean session start or recovered initial position")
    for name in SOURCES:
        path = ROOT / name if name.endswith(".json") else ROOT / "scripts" / name
        if first.get("hashes", {}).get(name) != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError("Capture source mismatch: " + name)


class JournalTail:
    """Stream the full session once, preserving state and complete line boundaries."""
    def __init__(self, path, progress=None):
        self.path = path
        self.progress = progress
        with path.open(encoding="utf-8") as handle:
            self.first = json.loads(handle.readline())
        verify_sources(self.first)
        self.current = None

    def __getitem__(self, index):
        if index != 0:
            raise IndexError(index)
        return self.first

    def __iter__(self):
        previous = None
        last_samples = {}
        checked = time.monotonic()
        with self.path.open(encoding="utf-8") as handle:
            while True:
                offset = handle.tell()
                line = handle.readline()
                now = datetime.now(IST)
                if now.date().isoformat() != DAY or now.hour >= 16:
                    raise ValueError("Session completion not observed before monitoring deadline")
                if time.monotonic() - checked > 60:
                    verify_sources(self.first)
                    if len(list(self.path.parent.glob("20261021T*.jsonl"))) != 1:
                        raise ValueError("Multiple capture sessions; state continuity is uncertain")
                    checked = time.monotonic()
                if not line or not line.endswith("\n"):
                    handle.seek(offset)
                    if (9, 16) <= (now.hour, now.minute) < (15, 25):
                        for kind in ("spot_sample", "option_sample"):
                            stamp = last_samples.get(kind)
                            if not stamp or (now-stamp).total_seconds() > 45:
                                raise ValueError(kind + " missing/stale; shadow signals stopped")
                    if previous and (now.hour, now.minute) >= (9, 16) and (now-datetime.fromisoformat(previous["received_at"])).total_seconds() > 90:
                        raise ValueError("Capture stopped updating")
                    time.sleep(.5)
                    continue
                event = json.loads(line)
                stamp = datetime.fromisoformat(event["received_at"])
                if (event.get("schema") != 1 or event["seq"] != (previous["seq"] + 1 if previous else 1)
                        or event.get("dropped") or event.get("writer_errors")):
                    raise ValueError("Capture discontinuity or lost events")
                if previous and (event["monotonic_ns"] < previous["monotonic_ns"] or
                                 stamp < datetime.fromisoformat(previous["received_at"])):
                    raise ValueError("Capture clock moved backwards")
                kind = event["kind"]
                if kind in ("spot_sample", "option_sample"):
                    old = last_samples.get(kind)
                    if old and old.astimezone(IST).hour >= 9 and old.astimezone(IST).time() >= datetime.strptime("09:15", "%H:%M").time():
                        if (stamp-old).total_seconds() > 30:
                            raise ValueError(kind + " gap over 30 seconds; state may be unreliable")
                    last_samples[kind] = stamp
                previous = self.current = event
                yield event
                if self.progress and kind in ('stage9_complete', 'session_end'):
                    self.progress.write_text(json.dumps(dict(seq=event['seq'],
                        received_at=event['received_at'], checked_at=datetime.now(IST).isoformat())))
                if kind == "session_end":
                    return


def format_signal(event):
    label = "CONTINUATION" if event["policy"] == "continuation" else "CONTINUATION + EMA9 ≥5"
    title = f"🧪 TEST / SHADOW ONLY — {label}"
    if event["event"] in ("halted", "complete"):
        return f"{title}\n{event['detail']}\nCurrent trading strategy is unaffected."
    stamp = datetime.fromisoformat(event["observed_at"]).astimezone(IST).strftime("%H:%M:%S IST")
    lines = [title, f"Observed: {stamp}", f"Test ID: {event['policy']}/{event['id']}",
             f"NIFTY {event['strike']} {event['kind']}"]
    if event["event"] == "entry":
        lines.extend([f"SIMULATED ENTRY: ₹{event['entry']:.2f}",
                      f"Expiry: {event['expiry']} | Mode: {event['mode']}",
                      f"Initial protective SL: ₹{event['stop']:.2f} | Target: ₹{event['target']:.2f}",
                      "Exit follows production stop/structure checks; SL is not a guaranteed fill."])
        if not event.get("structure_available"):
            lines.append("⚠ DATA LIMITED: entry structure unavailable; comparison is diagnostic only.")
        if event.get("missing_quote_reads"):
            lines.append("⚠ Earlier missing/stale quote reads; review coverage.")
    else:
        lines.extend([f"SIMULATED EXIT: ₹{event['exit']:.2f}",
                      f"Entry: ₹{event['entry']:.2f} | Gross points: {event['pnl']:+.2f}",
                      f"Reason: {event['reason']}"])
    lines.extend(["Recorded-quote estimate, delayed from the production decision.",
                  "NOT a live-strategy trade or execution instruction. No order placed."])
    if any(event.get("capture_issues", {}).values()):
        lines.append("⚠ Capture warnings: " + json.dumps(event["capture_issues"], sort_keys=True))
    return "\n".join(lines)


def send_once(text, key, ledger):
    """Persist attempts before sending: uncertain delivery never triggers duplicates."""
    from telegram_gui import get_telegram_gui
    import requests
    bot = get_telegram_gui()
    if not bot.configured:
        raise RuntimeError("Existing Telegram bot is not configured")
    status = json.loads(ledger.read_text()) if ledger.exists() else {}
    for index, chat in enumerate(bot.chat_ids):
        item = key + ":" + str(index)
        if item in status:
            continue
        status[item] = "attempted"
        ledger.write_text(json.dumps(status), encoding="utf-8")
        try:
            response = requests.post(f"https://api.telegram.org/bot{bot.bot_token}/sendMessage",
                                     json={"chat_id": chat, "text": text[:3900]}, timeout=20)
            status[item] = "delivered" if response.ok and response.json().get("ok") else "failed"
        except Exception:
            status[item] = "delivery_uncertain"
        ledger.write_text(json.dumps(status), encoding="utf-8")


def worker(path, policy, work):
    import shadow_continuation as shadow
    outbox = work / (policy + ".outbox.jsonl")
    with outbox.open("x", encoding="utf-8", buffering=1) as sink:
        def emit(event):
            sink.write(json.dumps(event, default=str, allow_nan=False) + "\n")
        try:
            tail = JournalTail(path, work / (policy + '.progress.json'))
            result = shadow.run_shadow(tail, policy, work / policy, observer=emit)
            emit(dict(event="complete", policy=policy, detail=(
                f"Shadow session ended. Trades: {result['trades']}; gross points: {result['points']:+.2f}. "
                f"Unresolved position: {result['unresolved']}. Final data-quality review pending.")))
        except BaseException as exc:
            # Do not disclose exception messages that could contain credentials.
            emit(dict(event="halted", policy=policy,
                      detail="⚠ Shadow worker stopped: " + type(exc).__name__ +
                      ". Data continuity/source/worker check failed. No further test signals; inspect VM logs."))
            raise


def historical_recovery_event(event, cutoff):
    return (cutoff is not None and event.get('event') in ('entry', 'exit')
            and datetime.fromisoformat(event['observed_at']) <= cutoff)


def supervise(recover=False):
    work = ROOT / "docs/live_shadow_20261021"
    cutoff = datetime.now(IST) if recover else None
    if recover:
        # The caller holds the existing supervisor flock. Never reset unknown
        # prior trades: this recovery is restricted to the verified no-trade halt.
        paths = list((ROOT / 'logs/replay').glob('20261021T*.jsonl'))
        if len(paths) != 1:
            raise ValueError('Recovery requires exactly one journal')
        JournalTail(paths[0])
        for policy in POLICIES:
            events = [json.loads(line) for line in
                      (work / (policy + '.outbox.jsonl')).read_text().splitlines()]
            if not events or any(e['event'] != 'halted' for e in events):
                raise ValueError('Recovery requires a halted observer with no prior trades')
        ledger_bytes = (work / 'delivery.json').read_bytes()
        archive = work.with_name(work.name + '_before_recovery_' + cutoff.strftime('%H%M%S'))
        if archive.exists():
            raise ValueError('Recovery archive already exists')
        work.rename(archive)
        work.mkdir()
        (work / 'delivery.json').write_bytes(ledger_bytes)
        (work / 'recovery.json').write_text(json.dumps(dict(
            cutoff=cutoff.isoformat(), archive=str(archive), journal=str(paths[0]))))
    work.mkdir(exist_ok=True)
    ledger = work / "delivery.json"
    # A restarted supervisor must not silently reset simulated positions/risk.
    if (work / "started.json").exists():
        send_once("🧪 TEST SHADOW WARNING: restart refused to protect session state. Current strategy unaffected.",
                  "restart_refused", ledger)
        return
    deadline = datetime(2026, 10, 21, 9, 25, tzinfo=IST)
    path = paths[0] if recover else None
    while datetime.now(IST) < deadline:
        paths = list((ROOT / "logs/replay").glob("20261021T*.jsonl"))
        if len(paths) > 1:
            raise ValueError("Multiple journals; cannot initialize continuous shadow state")
        if paths:
            path = paths[0]
            break
        time.sleep(5)
    if path is None:
        raise ValueError("No capture journal by 09:25")
    tail = JournalTail(path)
    (work / "started.json").write_text(json.dumps(dict(journal=str(path), hashes=tail.first["hashes"],
        relay_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())))
    children = []
    handles = []
    offsets = {p: 0 for p in POLICIES}
    try:
        for policy in POLICIES:
            log = (work / (policy + ".worker.log")).open("x")
            handles.append(log)
            children.append(subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--worker", policy,
                 "--journal", str(path), "--work", str(work)],
                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT))
        send_once("🧪 TEST / SHADOW ONLY\nContinuation and EMA9 ≥5 test observers started on the cloud VM."
                  "\nThey read the capture journal, place no orders, and do not change current trades."
                  "\nEntries/exits are delayed simulations. Data-quality warnings may stop signals.",
                  "started", ledger)
        ended = set()
        drained_after_exit = False
        while True:
            for policy, child in zip(POLICIES, children):
                outbox = work / (policy + ".outbox.jsonl")
                if outbox.exists():
                    with outbox.open(encoding="utf-8") as source:
                        source.seek(offsets[policy])
                        while True:
                            line = source.readline()
                            if not line or not line.endswith("\n"):
                                break
                            event = json.loads(line)
                            offset = source.tell()
                            key = ('recovery:' + cutoff.isoformat() + ':' if recover else '') + policy + ":" + str(offset)
                            if historical_recovery_event(event, cutoff):
                                status = json.loads(ledger.read_text())
                                status[key] = 'historical_replay_suppressed'
                                ledger.write_text(json.dumps(status))
                                offsets[policy] = offset
                                continue
                            if event["event"] in ("entry", "exit"):
                                age = (datetime.now(IST)-datetime.fromisoformat(event["observed_at"])).total_seconds()
                                if age < 0 or age > 45:
                                    send_once("🧪 TEST SHADOW WARNING: delayed " + policy +
                                              " event withheld (>45 seconds or clock mismatch). See VM outbox; not a fresh signal.",
                                              key, ledger)
                                else:
                                    send_once(format_signal(event), key, ledger)
                            else:
                                send_once(format_signal(event), key, ledger)
                            offsets[policy] = offset
                if child.poll() is not None and policy not in ended:
                    ended.add(policy)
                    if child.returncode:
                        send_once("🧪 TEST SHADOW WARNING: " + policy +
                                  " worker exited with an error. Current strategy unaffected.",
                                  policy + ":process_failed", ledger)
            if len(ended) == len(children):
                if drained_after_exit:
                    break
                drained_after_exit = True
            if datetime.now(IST).hour >= 16:
                raise TimeoutError("Shadow observation deadline exceeded")
            time.sleep(.5)
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        for handle in handles:
            handle.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", choices=POLICIES)
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--work", type=Path)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    if args.check_only:
        import shadow_continuation
        assert all(p in shadow_continuation.POLICIES for p in POLICIES)
        print("Live shadow imports OK; no workers, messages or engine started.")
        return
    if datetime.now(IST).date().isoformat() != DAY:
        return
    if args.worker:
        worker(args.journal, args.worker, args.work)
    else:
        try:
            supervise(recover=args.recover)
        except Exception as exc:
            work = ROOT / "docs/live_shadow_20261021"
            work.mkdir(exist_ok=True)
            send_once("🧪 TEST SHADOW ALERT: observers could not continue (" + type(exc).__name__ +
                      "). No reliable live test signals. Current strategy unaffected.",
                      "supervisor_failed", work / "delivery.json")
            raise


if __name__ == "__main__":
    main()
