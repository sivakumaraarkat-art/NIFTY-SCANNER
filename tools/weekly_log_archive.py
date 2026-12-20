#!/usr/bin/env python3
"""Weekly log archive for the Oracle VM (added 20-Dec-2026).

Runs Saturday 00:30 IST, after Friday's last job (the 00:00 MCX crude day summary).

All logs end up in one common folder, one sub-folder per week, one archive per log type:

    ~/NiftyScanner/archives/weekly_logs/
        README.txt                         what each archive holds
        2026-W51_14Dec-18Dec/
            INDEX.txt                      every file in every archive (name, size, date)
            intraday_options.7z            intraday scans, trade state, monitor, 4 PM summary
            btst.7z                        BTST scans, alert batches, 11:45 result
            hero_zero.7z                   NIFTY / SENSEX Hero-Zero scans and 15:50 summary
            crude_oil.7z                   MCX crude runs, alert log, day summaries
            news.7z                        news scanner runs
            v16_engine.7z                  V16 engine day logs, stage10 output, replay captures
            portfolio_guard.7z             08:45 news and 09:10 summary
            gtt_sentinel.7z                GTT fill / OCO sentinel
            swing.7z                       weekly swing scans, breakout scan, swing audit
            weekly_reports.7z              weekly trade audit + weekend backtest (xlsx + logs)
            system.7z                      Kite login, maintenance
            other.7z                       anything not matched above

Rules:
- Every log written since the last weekly run goes in. The first run also takes the backlog.
- Logs that keep growing (cron_*.log and the like) are emptied once they are safely archived.
  Dated files (scan JSON, V16 day logs) stay live for 14 days, then are deleted (already archived).
- Weekly report spreadsheets in the project folder move into the archive once they are a week old.
- Each archive is checked with "7z t" before anything is emptied or deleted.
- Week folders older than 60 days are deleted. V16 trading data goes to archives/v16_trading_data/
  (<week>_v16_engine.7z) and is never deleted automatically.
- A short Telegram note is sent: done, or what failed.

Usage:  weekly_log_archive.py [--dry-run] [--base DIR] [--no-telegram]
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
KEEP_LIVE_DAYS = 14
RETENTION_DAYS = 60
# V16 trading data (engine day logs, stage10 output, replay captures) feeds the V16 real-replay
# backtests, so it is kept with no time limit in its own folder (user's choice, 20-Dec-2026).
LONG_TERM = {"v16_engine": "v16_trading_data"}

CATEGORIES = [   # (archive name, filename regex), first match wins
    ("v16_engine", r"^cron_v14_9_|^cron_v16|^stage10_output_|^health_check|^nightly_compare|\.jsonl$"),
    ("crude_oil", r"crude"),
    ("hero_zero", r"hero_zero|_hz\.log$"),
    ("btst", r"btst"),
    ("intraday_options", r"intraday"),
    ("portfolio_guard", r"portfolio"),
    ("news", r"news|nse_results_calendar"),
    ("gtt_sentinel", r"gtt"),
    ("swing", r"swing|weekly_breakout|breakout_scan"),
    ("weekly_reports", r"^Weekly_Trade_Audit_|^Weekend_Backtest_|weekly_audit|weekend_backtest"),
    ("system", r"auth|maintenance|weekly_archive"),
]
DESCRIPTIONS = {
    "intraday_options": "intraday option scans, trade state, 2-minute monitor, 4 PM summary",
    "btst": "BTST 15:00 scans, alert batches, 11:45 next-day result",
    "hero_zero": "NIFTY / SENSEX Hero-Zero expiry scans and the 15:50 summary",
    "crude_oil": "MCX crude runs (10:00, 17:30, 19:30, 21:00), alert log, 00:00 day summary",
    "news": "news scanner runs (08:30, 09:45-14:45)",
    "v16_engine": "V16 paper engine: day logs, stage10 output, replay captures, health check, nightly compare",
    "portfolio_guard": "portfolio guard 08:45 news and 09:10 summary",
    "gtt_sentinel": "GTT fill / OCO sentinel",
    "swing": "Monday swing scan, weekly 10% breakout scan, Friday swing exit + audit",
    "weekly_reports": "Friday weekly trade audit and Saturday weekend backtest (spreadsheets + logs)",
    "system": "Kite auto-login and daily maintenance",
    "other": "anything not matched above",
}
# never archived or deleted: live state the jobs read every day
NEVER_TOUCH = re.compile(r"^(intraday_trade_state\.json|latest_news_sentiment\.(json|xlsx))$")
SKIP = re.compile(r"^nfo_instruments_\d+\.json$")           # instrument caches: rebuilt daily, not archived
GROWING = re.compile(r"^(cron_(?!v14_9_)[a-z0-9_]+\.log|auto_auth_cron\.log|health_check\.log|nightly_compare\.log)$")
REPORT = re.compile(r"^(Weekly_Trade_Audit_|Weekend_Backtest_|Weekly_Swing_Audit_)[\d-]+\.xlsx$")


def category(name: str) -> str:
    for cat, rx in CATEGORIES:
        if re.search(rx, name, re.I):
            return cat
    return "other"


def sources(base: Path):
    """(path, kind) for every candidate file; kind = growing | dated | report."""
    sw = base / "STOCK_SWING_V1_updated"
    dirs = [base / "cron_logs", base / "logs", sw / "logs", base / "PORTFOLIO_PEAK_EXIT_GUARD" / "logs",
            base / "v16_stage_20261218" / "logs"]
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file() or NEVER_TOUCH.match(p.name) or SKIP.match(p.name):
                continue
            if p.suffix.lower() not in (".log", ".json", ".jsonl", ".txt", ".csv", ".xlsx"):
                continue
            yield p, ("growing" if GROWING.match(p.name) else "dated")
    if sw.is_dir():
        for p in sorted(sw.glob("*.xlsx")):
            if REPORT.match(p.name):
                yield p, "report"


def week_label(now: datetime) -> str:
    """Mon-Fri of the week that just ended (run on Saturday; any day maps to its own week)."""
    friday = (now - timedelta(days=(now.weekday() - 4) % 7)).date()
    monday = friday - timedelta(days=4)
    year, week, _ = friday.isocalendar()
    return f"{year}-W{week:02d}_{monday:%d%b}-{friday:%d%b}"


def run_7z(*args) -> bool:
    return subprocess.run(["7z", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def send_telegram(base: Path, text: str) -> None:
    sw = base / "STOCK_SWING_V1_updated"
    sys.path.insert(0, str(sw))
    try:
        from telegram_alerts import tg_ui as ui
        from telegram_alerts.options_alert_sender import _get_credentials
        tok, chat = _get_credentials()
        ui.send(tok, chat, text, silent=True)
    except Exception as exc:                                      # noqa: BLE001
        print(f"Telegram note not sent ({type(exc).__name__})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=str(Path.home() / "NiftyScanner"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-telegram", action="store_true")
    args = ap.parse_args()
    base = Path(args.base)
    root = base / "archives" / "weekly_logs"
    state_file = root / ".last_run.json"
    now = datetime.now(IST)
    label = week_label(now)
    week_dir = root / label
    last_run = json.loads(state_file.read_text())["ts"] if state_file.exists() else 0.0
    cutoff_live = time.time() - KEEP_LIVE_DAYS * 86400
    first_run = last_run == 0.0

    picked: dict[str, list[tuple[Path, str]]] = {}
    for p, kind in sources(base):
        st = p.stat()
        if st.st_mtime <= last_run or st.st_size == 0:
            continue
        picked.setdefault(category(p.name), []).append((p, kind))

    print(f"[{now:%Y-%m-%d %H:%M} IST] weekly log archive -> {week_dir}"
          + (" (first run: includes the backlog)" if first_run else ""))
    failures, made, total_bytes = [], [], 0
    if not args.dry_run:
        week_dir.mkdir(parents=True, exist_ok=True)
    index_lines = [f"Week {label} · archived {now:%d %b %Y %H:%M} IST"
                   + (" · first run: also holds older files" if first_run else ""), ""]
    for cat in sorted(picked):
        files = picked[cat]
        if cat in LONG_TERM:
            ldir = base / "archives" / LONG_TERM[cat]
            if not args.dry_run:
                ldir.mkdir(parents=True, exist_ok=True)
            arch = ldir / f"{label}_{cat}.7z"
            if arch.exists():
                arch = ldir / f"{label}_{cat}_rerun_{now:%d%b_%H%M}.7z"
        else:
            arch = week_dir / f"{cat}.7z"
            if arch.exists():                     # second run in the same week: never overwrite the first
                arch = week_dir / f"{cat}_rerun_{now:%d%b_%H%M}.7z"
        size = sum(p.stat().st_size for p, _ in files)
        print(f"  {cat:<17} {len(files):>4} file(s) {size / 1e6:8.1f} MB -> {arch.name}")
        where = arch.name if arch.parent == week_dir else f"../../{arch.parent.name}/{arch.name} (kept with no time limit)"
        index_lines.append(f"== {where} · {DESCRIPTIONS.get(cat, '')}")
        for p, kind in files:
            st = p.stat()
            index_lines.append(f"   {p.relative_to(base)}  {st.st_size / 1e3:,.0f} KB  "
                               f"last write {datetime.fromtimestamp(st.st_mtime, IST):%d %b %H:%M}")
        index_lines.append("")
        if args.dry_run:
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".lst", delete=False) as lst:
            lst.write("\n".join(str(p.relative_to(base)) for p, _ in files))
        # relative paths from the list keep the folder path inside the archive
        ok = subprocess.run(["7z", "a", "-mx=7", str(arch), f"@{lst.name}"], cwd=base,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0 and run_7z("t", str(arch))
        Path(lst.name).unlink(missing_ok=True)
        if not ok:
            failures.append(f"{cat}: 7z failed, originals kept")
            continue
        made.append(cat)
        total_bytes += arch.stat().st_size
        for p, kind in files:                       # only after a tested archive
            if kind == "growing":
                with p.open("w"):
                    pass                            # empty it; the week's lines are in the archive
            elif kind == "report" and p.stat().st_mtime < time.time() - 7 * 86400:
                p.unlink()
            elif kind == "dated" and p.stat().st_mtime < cutoff_live:
                p.unlink()

    # dated files older than 14 days that an earlier weekly run already archived
    removed_old = 0
    if not args.dry_run and not first_run:
        for p, kind in sources(base):
            if kind == "dated" and p.stat().st_mtime < min(cutoff_live, last_run):
                p.unlink()
                removed_old += 1

    # retention: week folders older than 60 days
    purged = []
    for d in sorted(root.glob("20*-W*_*")) if root.exists() else []:
        if d.is_dir() and d.stat().st_mtime < time.time() - RETENTION_DAYS * 86400:
            purged.append(d.name)
            if not args.dry_run:
                shutil.rmtree(d)

    if args.dry_run:
        print("\n".join(index_lines))
        return 0
    if failures:
        print("FAILED: " + "; ".join(failures))
    else:
        state_file.write_text(json.dumps({"ts": now.timestamp(), "label": label}))
    if picked:                                   # a re-run adds to the week's index, never blanks it
        idx = week_dir / "INDEX.txt"
        prev = idx.read_text(encoding="utf-8") + "\n\n" if idx.exists() else ""
        idx.write_text(prev + "\n".join(index_lines), encoding="utf-8")
    (root / "README.txt").write_text(
        "Weekly log archive (one folder per trading week, Mon-Fri). Kept 60 days.\n"
        "Each week folder: INDEX.txt lists every file; one .7z per log type:\n\n"
        + "\n".join(f"  {k + '.7z':<22} {v}" for k, v in DESCRIPTIONS.items())
        + "\n\nV16 trading data is NOT here: archives/v16_trading_data/<week>_v16_engine.7z, kept with no time limit."
        + "\n\nOpen:  7z x <file>.7z   (or 7z l <file>.7z to list)\n", encoding="utf-8")
    weeks = sorted(d.name for d in root.glob("20*-W*_*") if d.is_dir())
    total_mb = sum(f.stat().st_size for f in root.rglob("*.7z")) / 1e6
    v16_dir = base / "archives" / "v16_trading_data"
    v16_weeks = len(list(v16_dir.glob("*.7z"))) if v16_dir.exists() else 0
    print(f"done: {len(made)} archives, {total_bytes / 1e6:.1f} MB this week; removed {removed_old} old live files; "
          f"purged {len(purged)} week(s); {len(weeks)} week(s) kept, {total_mb:.0f} MB total")
    if not args.no_telegram:
        if failures:
            send_telegram(base, "⚠️ <b>WEEKLY LOG ARCHIVE PROBLEM</b>\n📅 " + label + "\n" + "━" * 18 + "\n"
                          + "\n".join(f"▫️ {f}" for f in failures) + "\n<i>Originals were kept.</i>")
        else:
            send_telegram(base, f"🗄️ <b>WEEKLY LOG ARCHIVE</b>\n📅 {label}\n" + "━" * 18 + "\n"
                          f"▫️ Archives  <b>{len(made)}</b>  ({total_bytes / 1e6:.1f} MB)\n"
                          f"▫️ Kept  <b>{len(weeks)} week(s)</b> · {total_mb:.0f} MB · 60-day limit\n"
                          + f"▫️ V16 data  <b>{v16_weeks} week(s)</b> · no time limit\n"
                          + (f"▫️ Purged  <b>{', '.join(purged)}</b>\n" if purged else "")
                          + f"<i>~/NiftyScanner/archives/weekly_logs/{label}/</i>")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
