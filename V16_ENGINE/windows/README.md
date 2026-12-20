# Running the paper engine unattended on this Windows PC

A watchdog (`nifty_supervisor.py`) started by Windows Task Scheduler. It does not
change the engine and places no orders: the engine stays paper-only.

## What it does each weekday

| Time (IST) | Action |
|---|---|
| 08:50 | Task Scheduler starts the watchdog (and every 10 min until 15:50, ignored while it runs) |
| 08:55 | Checks the Kite session with one market-data call, then starts the engine |
| all day | Restarts the engine if it exits or prints nothing for 5 min (09:20–15:25), up to 6 times, waiting 20 s → 5 min between tries |
| every 5 min | Checks the Kite session; alerts if the token is rejected or Kite is unreachable, and restarts the engine once a new token appears |
| 15:25+ | Engine force-closes and exits by itself; the watchdog reports "finished" |
| 15:45 | Stops the engine if it is still running |

Weekends and the dates in `market_holidays.json` are skipped. The file currently
has 2026 dates only; the watchdog warns in the start alert when the year is missing.

Every alert starts with `[PC watchdog]`, so you can tell it apart from the
engine's own trade messages. Alerts that fail to send (no internet) are retried
and marked "delayed".

## Before the first run

1. **Kite API key**: put it in `.kite_api_key` (one line) or in `.credentials.json`
   under `zerodha.api_key`. The watchdog passes `.kite_api_key` to the engine as
   `KITE_API_KEY`; the engine itself does not read that file.
2. **Daily Kite login**: the access token in `.kite_access_token` expires every
   morning. Either log in yourself (`scripts/kite_auth_flow.py`), or install with
   `-AutoLogin` so the watchdog runs `scripts/auto_kite_auth.py` (needs the user
   id, password, API secret and TOTP secret in `.credentials.json`). Tokens saved
   one folder up (`D:\Hero-Zero\.kite_access_token`) are copied into the project
   automatically.
3. **One machine per Kite API key.** A new Kite login replaces the previous
   token, so the Oracle VM and this PC cannot both run on the same key: whichever
   logs in second knocks the other out. Turn the VM's cron jobs off first, or use
   a separate Kite app key here.
4. **Telegram**: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`. The
   watchdog loads `.env` and hands it to the engine.

## Commands (run from the project folder)

```powershell
.\.venv-win\Scripts\python.exe ops\windows\nifty_supervisor.py --status
```

```powershell
.\.venv-win\Scripts\python.exe ops\windows\nifty_supervisor.py --test-alert
```

```powershell
powershell -ExecutionPolicy Bypass -File ops\windows\install_task.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File ops\windows\uninstall_task.ps1 -StopOnly
```

```powershell
powershell -ExecutionPolicy Bypass -File ops\windows\uninstall_task.ps1
```

`install_task.ps1 -AutoLogin` turns on automatic Kite login. `-StopOnly` stops
today's run but keeps the schedule.

## Limits

- The task runs only while you are signed in to Windows. The PC must be on,
  awake and online; Windows updates that reboot the PC during market hours will
  stop the engine until you sign in again.
- A restart mid-trade relies on the engine's own open-position recovery from the
  day's CSV journal. Between the crash and the restart, nothing watches the stop.
- The watchdog cannot see inside the engine: an engine that keeps printing but
  has stopped evaluating trades is not detected.

## Files

| File | Purpose |
|---|---|
| `nifty_supervisor.py` | the watchdog |
| `kite_check.py` | one-shot Kite session check (prints status only, never credentials) |
| `install_task.ps1` / `uninstall_task.ps1` | add / remove the scheduled task |
| `logs/supervisor.log` | watchdog log (rotates at 1 MB, 3 kept) |
| `logs/supervisor_state.json` | today's restart count and engine PID |
| `.venv-win/` | Windows Python environment (kiteconnect, pandas, requests, pyotp, tzdata) |
