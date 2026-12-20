"""Replay backtest: V14.9 rules vs V16 rules on the same recorded sessions.

Each recorded Stage 10 log (30-second Stage 8/9 snapshots with the option
chain) is replayed through the real PaperTradeManager, once per rule set, using
backtest_production_replay.replay(). No broker, network or credentials are used.

Usage:
  python backtest_v16.py --output <new folder> [--logs <log files>] [--variants v16]
With no --logs, every stage10_output_YYYYMMDD.log in logs/ and
Backup/runtime_archive/logs/ is used (one per date, newest copy wins).
"""
import argparse
import csv
import json
import re
from pathlib import Path

import backtest_production_replay as bpr
from backtest_entry_filters import parse_log

ROOT = Path(__file__).resolve().parent.parent
VARIANTS = ("v14_9", "v16")


def find_logs():
    found = {}
    for folder in (ROOT / "Backup/runtime_archive/logs", ROOT / "logs"):
        for path in sorted(folder.glob("stage10_output_2*.log")):
            m = re.search(r"(\d{8})", path.name)
            if m and path.stat().st_size > 500_000:
                found[m[1]] = path
    return [found[k] for k in sorted(found)]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--logs", nargs="*", type=Path)
    ap.add_argument("--variants", nargs="*", default=list(VARIANTS), choices=VARIANTS)
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows, days = [], []
    for path in args.logs or find_logs():
        snapshots, _, _ = parse_log(path)
        for day in sorted({s["time"].date() for s in snapshots}):
            session = [s for s in snapshots if s["time"].date() == day]
            if len(session) < 100:
                continue
            for name in args.variants:
                out = args.output / f"{day}_{name}"
                summary = bpr.replay(session, "strict", "monitor_first", out, rules_version=name)
                days.append(dict(day=str(day), variant=name, trades=summary["trades"],
                                 points=summary["points"], snapshots=len(session),
                                 unresolved=bool(summary["unresolved"])))
                trades_csv = out / "trades.csv"
                if trades_csv.exists():
                    with trades_csv.open(encoding="utf-8") as fh:
                        for t in csv.DictReader(fh):
                            t["variant"], t["day"] = name, str(day)
                            rows.append(t)
            print(day, {d["variant"]: (d["trades"], round(d["points"], 2))
                        for d in days if d["day"] == str(day)}, flush=True)
    with (args.output / "all_trades.csv").open("w", newline="", encoding="utf-8") as fh:
        if rows:
            w = csv.DictWriter(fh, fieldnames=sorted({k for r in rows for k in r}))
            w.writeheader()
            w.writerows(rows)
    (args.output / "days.json").write_text(json.dumps(days, indent=1), encoding="utf-8")
    print("DONE", len(days), "runs,", len(rows), "trades")


if __name__ == "__main__":
    main()
