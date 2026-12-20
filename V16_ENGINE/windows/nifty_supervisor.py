#!/usr/bin/env python3
"""Windows watchdog for the NIFTY V14.9 paper-trading engine.

Started by Task Scheduler (see install_task.ps1). On every trading day it:

  * loads .env so the engine and this watchdog can reach Telegram,
  * checks the Kite session before starting and every few minutes after,
  * starts the engine at 08:55 IST and restarts it if it stops or goes silent,
  * sends a Telegram alert for every start, stop, restart, lost session,
    network outage and end of day.

It changes no engine code. It places no orders; the engine is paper-only.

Manual use:
    python nifty_supervisor.py --status       show what is running
    python nifty_supervisor.py --test-alert   send one test Telegram message
    python nifty_supervisor.py                run in the foreground
"""
import argparse
import collections
import json
import logging
import logging.handlers
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
PROJECT = Path(__file__).resolve().parents[2]
SCRIPTS = PROJECT / "scripts"
ENGINE = SCRIPTS / "NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py"
KITE_CHECK = Path(__file__).resolve().parent / "kite_check.py"
AUTO_LOGIN = SCRIPTS / "auto_kite_auth.py"
LOG_DIR = PROJECT / "logs"
LOCK_PATH = LOG_DIR / "supervisor.lock"
STATE_PATH = LOG_DIR / "supervisor_state.json"
HOLIDAYS_PATH = PROJECT / "market_holidays.json"

# ---- schedule and limits (IST) ------------------------------------------------
START_AT = (8, 55)          # engine start
LAST_START = (15, 20)       # no start or restart after this (engine entry cutoff)
CUTOFF = (15, 25)           # engine force-exit time; it normally exits just after
OVERRUN_AT = (15, 45)       # still running now => stop it
QUIET_FROM = (9, 20)        # silence is only a fault inside QUIET_FROM..CUTOFF
STALL_SECONDS = 300         # no engine output for this long => restart
KITE_CHECK_SECONDS = 300    # session check interval while healthy
KITE_RECHECK_SECONDS = 60   # session check interval while waiting for a login
LOGIN_REMINDER_SECONDS = 1800
MAX_RESTARTS = 6            # crash/stall restarts per day
BACKOFF_SECONDS = (20, 40, 80, 160, 300, 300)
AUTO_LOGIN_MAX_PER_DAY = 3
TAG = "[PC watchdog]"

log = logging.getLogger("supervisor")
_clock_offset = timedelta(0)
_dry_alerts = False
_pending_alerts = collections.deque(maxlen=50)
_current_engine = None


# ---- small helpers ------------------------------------------------------------
def now():
    return datetime.now(IST) + _clock_offset


def hm(moment=None):
    moment = moment or now()
    return (moment.hour, moment.minute)


def child_python():
    """python.exe next to the running interpreter (pythonw.exe has no console)."""
    exe = Path(sys.executable)
    candidate = exe.with_name("python.exe")
    return str(candidate if candidate.exists() else exe)


def no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "supervisor.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(fmt)
    log.addHandler(handler)
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        stream = logging.StreamHandler(sys.stdout)
        stream.setFormatter(fmt)
        log.addHandler(stream)


def load_env_file():
    """Put KEY=VALUE lines from .env into this process (and so the engine)."""
    env_path = PROJECT / ".env"
    loaded = []
    if env_path.exists():
        for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key.lower().startswith("export "):
                key = key[7:].strip()
            value = value.strip().strip('"').strip("'")
            if key and value and not os.environ.get(key):
                os.environ[key] = value
                loaded.append(key)
    # The engine reads the API key from the environment or .credentials.json,
    # never from .kite_api_key, so bridge that file here.
    key_file = PROJECT / ".kite_api_key"
    if not os.environ.get("KITE_API_KEY") and key_file.exists():
        value = key_file.read_text(encoding="utf-8", errors="replace").strip()
        if value:
            os.environ["KITE_API_KEY"] = value
            loaded.append("KITE_API_KEY (from .kite_api_key)")
    log.info("Environment loaded: %s", ", ".join(loaded) if loaded else "nothing new")


def telegram_credentials():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chats = os.environ.get("TELEGRAM_CHAT_IDS") or os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chats:
        try:
            data = json.loads((PROJECT / ".credentials.json").read_text(encoding="utf-8"))
            section = data.get("telegram", {}) if isinstance(data, dict) else {}
            token = token or section.get("bot_token")
            chats = chats or section.get("chat_ids") or section.get("chat_id")
        except Exception:
            pass
    if isinstance(chats, (list, tuple)):
        chat_list = [str(c).strip() for c in chats if str(c).strip()]
    else:
        chat_list = [c.strip() for c in str(chats or "").replace(";", ",").split(",") if c.strip()]
    return (token or "").strip(), chat_list


def _telegram_post(text):
    token, chats = telegram_credentials()
    if not token or not chats:
        log.error("Telegram is not configured (no bot token or chat id); alert not sent")
        return True  # nothing to retry
    ok = True
    for chat in chats:
        body = urllib.parse.urlencode(
            {"chat_id": chat, "text": text[:3900], "disable_web_page_preview": "true"}
        ).encode("utf-8")
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage", data=body, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                response.read()
        except urllib.error.HTTPError as exc:
            log.error("Telegram rejected the alert: HTTP %s", exc.code)
            # 4xx will not succeed on retry; 5xx / 429 might.
            ok = ok and exc.code < 500 and exc.code != 429
        except Exception as exc:
            log.error("Telegram send failed: %s", type(exc).__name__)
            ok = False
    return ok


def alert(text):
    """Send now; keep it for retry if the network is down."""
    message = f"{TAG} {text}"
    log.info("ALERT: %s", message.replace("\n", " | "))
    if _dry_alerts:
        return
    if not _telegram_post(message):
        _pending_alerts.append((now().strftime("%H:%M"), message))


def flush_pending_alerts():
    while _pending_alerts:
        stamp, message = _pending_alerts[0]
        if not _telegram_post(f"{message}\n(delayed: first tried at {stamp})"):
            return
        _pending_alerts.popleft()


def load_holidays():
    try:
        payload = json.loads(HOLIDAYS_PATH.read_text(encoding="utf-8"))
        items = payload.get("holidays", []) if isinstance(payload, dict) else []
        return {str(item.get("date")): str(item.get("name", "holiday")) for item in items if isinstance(item, dict)}
    except Exception as exc:
        log.error("Could not read %s: %s", HOLIDAYS_PATH.name, type(exc).__name__)
        return {}


def read_state():
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(state, dict) and state.get("date") == now().date().isoformat():
            return state
    except Exception:
        pass
    return {"date": now().date().isoformat(), "restarts": 0, "auto_logins": 0, "done": None, "engine_pid": None}


def write_state(state):
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, STATE_PATH)
    except Exception as exc:
        log.error("Could not write state file: %s", type(exc).__name__)


def acquire_single_instance_lock():
    """Return an open handle while this is the only watchdog, else None."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handle = open(LOCK_PATH, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


def sleep_until(target_hm):
    while hm() < target_hm:
        time.sleep(20)
        flush_pending_alerts()


# ---- Kite session ---------------------------------------------------------------
def sync_token_file():
    """The project's login scripts save the token one folder above the project
    on this PC, but the engine prefers a token file inside the project. Copy the
    newer one in so the engine never reads yesterday's token."""
    shared = PROJECT.parent / ".kite_access_token"
    local = PROJECT / ".kite_access_token"
    try:
        if shared.exists() and shared.stat().st_size > 0 and (
            not local.exists() or shared.stat().st_mtime > local.stat().st_mtime + 1
        ):
            shutil.copy2(shared, local)
            log.info("Copied newer Kite token file from %s into the project", shared.parent)
    except Exception as exc:
        log.error("Token file sync failed: %s", type(exc).__name__)


def kite_status(skip=False):
    if skip:
        return {"status": "ok", "detail": "check skipped"}
    sync_token_file()
    try:
        result = subprocess.run(
            [child_python(), "-B", str(KITE_CHECK)],
            cwd=str(PROJECT), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=90, creationflags=no_window(), stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {"status": "network", "detail": "Kite check timed out"}
    except Exception as exc:
        return {"status": "error", "detail": f"could not run Kite check: {type(exc).__name__}"}
    for line in reversed((result.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {"status": "error", "detail": f"Kite check gave no result (exit {result.returncode})"}


LOGIN_HELP = {
    "no_api_key": "The Kite API key is missing on this PC. Put it in the .kite_api_key file (or .credentials.json), then log in.",
    "no_token": "There is no Kite access token on this PC. Log in to Kite to create today's token.",
    "token_invalid": "Kite rejected the access token (expired, or replaced by a login from another machine). Log in to Kite again.",
}


def try_auto_login(state):
    """Run the project's own auto_kite_auth.py. Only used with --auto-login."""
    if state.get("auto_logins", 0) >= AUTO_LOGIN_MAX_PER_DAY or not AUTO_LOGIN.exists():
        return False
    state["auto_logins"] = state.get("auto_logins", 0) + 1
    write_state(state)
    log.info("Running auto_kite_auth.py (attempt %s today)", state["auto_logins"])
    try:
        result = subprocess.run(
            [child_python(), "-B", str(AUTO_LOGIN)],
            cwd=str(PROJECT), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180, creationflags=no_window(), stdin=subprocess.DEVNULL,
        )
        log.info("auto_kite_auth.py exit code %s", result.returncode)
        return result.returncode == 0
    except Exception as exc:
        log.error("auto_kite_auth.py failed to run: %s", type(exc).__name__)
        return False


def wait_for_kite(state, args):
    """Block until the Kite session works. Returns False if the day ran out."""
    first_alert_at = None
    last_alert_at = 0.0
    last_status = None
    while True:
        result = kite_status(skip=args.skip_kite_check)
        status = result.get("status")
        if status == "ok":
            if first_alert_at is not None:
                alert(f"Kite session is working again at {now():%H:%M}.")
            return True
        if hm() >= LAST_START:
            alert(
                f"No working Kite session by {now():%H:%M} ({status}). "
                "The engine will not run today."
            )
            return False
        if status in LOGIN_HELP and args.auto_login and try_auto_login(state):
            continue
        due = time.monotonic() - last_alert_at >= LOGIN_REMINDER_SECONDS
        if status != last_status or due:
            if status in LOGIN_HELP:
                text = f"Kite login needed. {LOGIN_HELP[status]}"
            elif status == "network":
                text = f"Cannot reach Kite ({result.get('detail', '')}). Check this PC's internet connection."
            else:
                text = f"Kite check problem: {result.get('detail', status)}"
            alert(f"{text}\nThe engine is NOT running. It starts by itself once the session works. Checked {now():%H:%M}.")
            first_alert_at = first_alert_at or time.monotonic()
            last_alert_at = time.monotonic()
            last_status = status
        time.sleep(KITE_RECHECK_SECONDS)
        flush_pending_alerts()


# ---- engine process -------------------------------------------------------------
class Engine:
    def __init__(self, command):
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        flags = no_window() | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        self.tail = collections.deque(maxlen=12)
        self.last_output = time.monotonic()
        self.proc = subprocess.Popen(
            command, cwd=str(PROJECT), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=flags,
        )
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        # The engine keeps its own full daily log; only the last lines are kept here.
        try:
            for line in self.proc.stdout:
                text = line.strip()
                if text:
                    self.tail.append(text[:200])
                self.last_output = time.monotonic()
        except Exception:
            pass

    def silent_for(self):
        """Seconds without output, counted no earlier than QUIET_FROM minus 5 min
        so a quiet pre-market does not look like a stall at the open."""
        silent = time.monotonic() - self.last_output
        moment = now()
        window_start = moment.replace(hour=QUIET_FROM[0], minute=QUIET_FROM[1], second=0, microsecond=0) - timedelta(minutes=5)
        return max(0.0, min(silent, (moment - window_start).total_seconds()))

    def stop(self):
        """Stop the engine and the scanner processes it started."""
        if self.proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                    capture_output=True, timeout=30, creationflags=no_window(),
                )
            else:
                self.proc.terminate()
            self.proc.wait(timeout=20)
        except Exception as exc:
            log.error("Could not stop engine PID %s: %s", self.proc.pid, type(exc).__name__)

    def tail_text(self, lines=5):
        picked = list(self.tail)[-lines:]
        return "\n".join(picked) if picked else "(no output captured)"


def stop_orphan_engine(state):
    """If an earlier watchdog was ended abruptly its engine may still be running.
    Stop it (only if that PID really is this project's engine) before starting."""
    pid = state.get("engine_pid")
    if not pid or os.name != "nt":
        return
    try:
        query = (
            f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", query],
            capture_output=True, text=True, timeout=30, creationflags=no_window(),
        )
        command_line = (result.stdout or "").strip()
        if ENGINE.name in command_line:
            log.info("Stopping engine PID %s left over from an earlier watchdog", pid)
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                           capture_output=True, timeout=30, creationflags=no_window())
            time.sleep(2)
    except Exception as exc:
        log.error("Orphan engine check failed: %s", type(exc).__name__)
    state["engine_pid"] = None
    write_state(state)


def engine_command(args):
    if args.engine_cmd:
        return [child_python(), "-u", "-B", *args.engine_cmd]
    return [child_python(), "-u", str(ENGINE), "--config-path", str(PROJECT / "production_config.json")]


def monitor(engine, args):
    """Watch one engine run. Returns (outcome, detail)."""
    last_kite_check = time.monotonic()
    session_lost = False
    network_failures = 0
    network_alerted = False
    while True:
        time.sleep(args.poll_seconds)
        flush_pending_alerts()
        rc = engine.proc.poll()
        if rc is not None:
            time.sleep(0.5)  # let the reader thread collect the last lines
            return ("finished" if hm() >= CUTOFF else "crashed"), f"exit code {rc}"

        current = hm()
        if current >= OVERRUN_AT:
            engine.stop()
            return "overrun", "still running after 15:45"

        if QUIET_FROM <= current < CUTOFF and engine.silent_for() > args.stall_seconds:
            seconds = int(engine.silent_for())
            engine.stop()
            return "stalled", f"no output for {seconds // 60} min {seconds % 60} s"

        interval = KITE_RECHECK_SECONDS if (session_lost or network_failures) else KITE_CHECK_SECONDS
        if (9, 0) <= current < CUTOFF and time.monotonic() - last_kite_check >= interval:
            last_kite_check = time.monotonic()
            result = kite_status(skip=args.skip_kite_check)
            status = result.get("status")
            if status == "ok":
                if network_alerted:
                    alert(f"Kite is reachable again at {now():%H:%M}.")
                network_failures, network_alerted = 0, False
                if session_lost:
                    engine.stop()
                    return "session_restored", "new Kite token found"
            elif status in LOGIN_HELP:
                if not session_lost:
                    session_lost = True
                    alert(
                        f"Kite session lost at {now():%H:%M}. {LOGIN_HELP[status]}\n"
                        "The engine cannot see prices, so an open paper trade is NOT being monitored. "
                        "After you log in, the engine restarts by itself and picks the trade up again."
                    )
            elif status == "network":
                network_failures += 1
                if network_failures >= 2 and not network_alerted:
                    network_alerted = True
                    alert(
                        f"Cannot reach Kite since about {now() - timedelta(seconds=KITE_RECHECK_SECONDS):%H:%M}. "
                        "Prices are not arriving; an open paper trade is not being monitored. "
                        "Check this PC's internet connection."
                    )
            else:
                log.warning("Kite check: %s", result.get("detail", status))


def run_day(args):
    state = read_state()
    today = now().date()
    if state.get("done"):
        log.info("Today is already closed out (%s); nothing to do", state["done"])
        return 0

    holidays = load_holidays()
    if today.weekday() >= 5:
        log.info("Weekend; nothing to do")
        return 0
    if today.isoformat() in holidays:
        log.info("NSE holiday (%s); nothing to do", holidays[today.isoformat()])
        return 0
    if hm() >= LAST_START:
        log.info("After %02d:%02d; too late to start today", *LAST_START)
        return 0

    notes = []
    if not any(key.startswith(str(today.year)) for key in holidays):
        notes.append(f"market_holidays.json has no {today.year} dates, so holidays are not detected.")

    if hm() < START_AT:
        log.info("Waiting for %02d:%02d IST", *START_AT)
        sleep_until(START_AT)

    stop_orphan_engine(state)

    global _current_engine
    first_start = True
    while True:
        if not wait_for_kite(state, args):
            state["done"] = "no_kite_session"
            write_state(state)
            return 0

        engine = Engine(engine_command(args))
        _current_engine = engine
        state["engine_pid"] = engine.proc.pid
        write_state(state)
        log.info("Engine started, PID %s", engine.proc.pid)
        if first_start and state.get("restarts", 0) == 0:
            extra = ("\nNote: " + " ".join(notes)) if notes else ""
            alert(f"Engine started at {now():%H:%M} (paper trading). Kite session OK.{extra}")
        else:
            alert(f"Engine running again at {now():%H:%M}.")
        first_start = False

        outcome, detail = monitor(engine, args)
        _current_engine = None
        state["engine_pid"] = None
        write_state(state)
        log.info("Engine run ended: %s (%s)", outcome, detail)

        if outcome == "finished":
            alert(f"Engine finished for the day at {now():%H:%M} ({detail}). Restarts today: {state.get('restarts', 0)}.")
            state["done"] = "finished"
            write_state(state)
            return 0
        if outcome == "overrun":
            alert(f"Engine was still running at {now():%H:%M}, after the 15:25 cutoff. Stopped it. Check today's log.")
            state["done"] = "overrun"
            write_state(state)
            return 0
        if outcome == "session_restored":
            alert("New Kite token found. Restarting the engine now.")
            continue

        # crashed or stalled
        what = "stopped unexpectedly" if outcome == "crashed" else "went silent"
        if hm() >= LAST_START:
            alert(
                f"Engine {what} at {now():%H:%M} ({detail}). Too late to restart today.\n"
                f"Last output:\n{engine.tail_text()}"
            )
            state["done"] = f"{outcome}_late"
            write_state(state)
            return 0
        state["restarts"] = state.get("restarts", 0) + 1
        write_state(state)
        if state["restarts"] > MAX_RESTARTS:
            alert(
                f"Engine {what} at {now():%H:%M} ({detail}). Restart limit of {MAX_RESTARTS} reached; "
                f"NOT restarting again today. An open paper trade is not being monitored.\n"
                f"Last output:\n{engine.tail_text()}"
            )
            state["done"] = "gave_up"
            write_state(state)
            return 0
        delay = args.backoff if args.backoff is not None else BACKOFF_SECONDS[min(state["restarts"], len(BACKOFF_SECONDS)) - 1]
        alert(
            f"Engine {what} at {now():%H:%M} ({detail}). "
            f"Restart {state['restarts']} of {MAX_RESTARTS} in {delay}s.\n"
            f"Last output:\n{engine.tail_text()}"
        )
        time.sleep(delay)


def show_status():
    handle = acquire_single_instance_lock()
    running = handle is None
    if handle is not None:
        handle.close()
    print(f"Watchdog running : {'yes' if running else 'no'}")
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        state = None
    if state:
        print(f"Last state date  : {state.get('date')}")
        print(f"Engine PID       : {state.get('engine_pid') or '-'}")
        print(f"Restarts         : {state.get('restarts', 0)}")
        print(f"Day closed out   : {state.get('done') or 'no'}")
    else:
        print("No state file yet (the watchdog has not run).")
    token, chats = telegram_credentials()
    print(f"Telegram         : {'configured' if token and chats else 'NOT configured'}")
    result = kite_status()
    print(f"Kite session     : {result.get('status')} {result.get('detail', '')}".rstrip())
    print(f"Watchdog log     : {LOG_DIR / 'supervisor.log'}")


def main():
    global _clock_offset, _dry_alerts
    parser = argparse.ArgumentParser(description="Watchdog for the NIFTY V14.9 paper engine")
    parser.add_argument("--status", action="store_true", help="Show what is running and exit")
    parser.add_argument("--test-alert", action="store_true", help="Send one test Telegram message and exit")
    parser.add_argument("--auto-login", action="store_true",
                        help="Run scripts/auto_kite_auth.py when the Kite token is missing or rejected")
    # Testing aids
    parser.add_argument("--test-clock", help='Pretend it is this IST time, e.g. "2026-12-18 10:00"')
    parser.add_argument("--dry-alerts", action="store_true", help="Log alerts instead of sending them")
    parser.add_argument("--skip-kite-check", action="store_true", help="Treat the Kite session as working")
    parser.add_argument("--engine-cmd", nargs=argparse.REMAINDER, help="Run this Python script instead of the engine")
    parser.add_argument("--stall-seconds", type=int, default=STALL_SECONDS)
    parser.add_argument("--poll-seconds", type=float, default=5.0)
    parser.add_argument("--backoff", type=int, default=None, help="Fixed restart delay in seconds")
    args = parser.parse_args()

    setup_logging()
    load_env_file()
    if args.test_clock:
        wanted = datetime.strptime(args.test_clock, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        _clock_offset = wanted - datetime.now(IST)
    _dry_alerts = args.dry_alerts
    if args.test_clock or args.engine_cmd:
        # Test runs keep their own state so they never touch a real trading day.
        global STATE_PATH, LOCK_PATH
        STATE_PATH = LOG_DIR / "supervisor_state_test.json"
        LOCK_PATH = LOG_DIR / "supervisor_test.lock"

    if args.status:
        show_status()
        return 0
    if args.test_alert:
        alert(f"Test alert sent at {now():%Y-%m-%d %H:%M} IST. Alerts from this PC are working.")
        return 0

    lock = acquire_single_instance_lock()
    if lock is None:
        log.info("Another watchdog is already running; exiting")
        return 0
    try:
        log.info("Watchdog started (PID %s)", os.getpid())
        return run_day(args)
    except KeyboardInterrupt:
        log.info("Stopped by user")
        return 0
    except Exception as exc:
        log.error("Watchdog crashed:\n%s", traceback.format_exc())
        alert(f"The watchdog itself crashed at {now():%H:%M}: {type(exc).__name__}. Task Scheduler will start it again.")
        return 1
    finally:
        if _current_engine is not None:
            log.info("Watchdog is stopping; stopping the engine too")
            _current_engine.stop()
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
