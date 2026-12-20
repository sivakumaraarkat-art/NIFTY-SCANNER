"""Out-of-sample check of the intraday stock-options rules on years the rules never saw.

    python multi_year.py <hist_data_dir> <1y_data_dir> <out_dir>

hist_data_dir: Dec-2021..Nov-2025 (fetch_intraday_1y.py --start 2021-12-01 --end 2025-11-30).
1y_data_dir:   Dec-2025..Dec-2026, the period the Dec-2026 rule changes were tuned and held out on.
Market holidays are taken from the data (weekdays NIFTY did not trade), so no holiday file is needed.
One process per period; each runs the old rules, the live rules and checks on the live rules.
"""
import gzip
import json
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import sim_intraday as S  # noqa: E402

OLD = S.Rules(name="old", iv_mult=1.0)
LIVE = replace(OLD, name="live", exit_at="T2", skip_first_scan=True, vwap_confirm=True)
VARIANTS = {
    "old (before 20-Dec)": OLD,
    "LIVE (T2 + 10:00 + VWAP)": LIVE,
    "live without T2 exit": replace(LIVE, exit_at="T1"),
    "live without 10:00 start": replace(LIVE, skip_first_scan=False),
    "live without VWAP check": replace(LIVE, vwap_confirm=False),
    "live, 1% slippage": replace(LIVE, slippage_pct=1.0),
    "live, PE only": replace(LIVE, sides="PE"),
    "live, CE only": replace(LIVE, sides="CE"),
}
PERIODS = [
    ("Dec21-Nov22", date(2021, 12, 1), date(2022, 11, 30), "hist"),
    ("Dec22-Nov23", date(2022, 12, 1), date(2023, 11, 30), "hist"),
    ("Dec23-Nov24", date(2023, 12, 1), date(2024, 11, 30), "hist"),
    ("Dec24-Nov25", date(2024, 12, 1), date(2025, 11, 30), "hist"),
    ("Dec25-Dec26 (tuned)", date(2025, 12, 1), date(2026, 12, 18), "1y"),
]


def holidays_from_data(root: Path, start: date, end: date) -> set:
    d = pd.read_csv(root / "day" / "NIFTY_50.csv.gz")
    traded = set(pd.to_datetime(d["date"]).dt.date)
    out, day = set(), start
    while day <= end:
        if day.weekday() < 5 and day not in traded:
            out.add(day)
        day += timedelta(days=1)
    return out


def run_period(args):
    label, start, end, root = args
    root = Path(root)
    t0 = time.time()
    hol = holidays_from_data(root, start - timedelta(days=40), end + timedelta(days=60))
    hol |= {date(2026, 12, 25)} if end.year == 2026 else set()
    exp = S.monthly_expiries(hol, years=tuple(range(start.year, end.year + 2)))
    mk = S.Market(root, start, end)
    out = {"period": label, "days": len(mk.days), "stocks": len(mk.syms),
           "stocks_with_data": int(np.logical_or.reduce([~np.isnan(mk.arr[d][:, :, 3]).all(axis=1) for d in mk.days]).sum()),
           "load_s": round(time.time() - t0), "res": {}, "monthly": {}, "exits": {}, "sides": {}}
    for name, rules in VARIANTS.items():
        tr = S.run(mk, rules, exp)
        out["res"][name] = S.summarize(tr)
        if name.startswith("LIVE") or name.startswith("old"):
            g = defaultdict(list)
            for t in tr:
                g[f"{t.day:%Y-%m}"].append(t.net)
            out["monthly"][name] = {k: round(sum(v)) for k, v in sorted(g.items())}
            out["exits"][name] = {r: sum(1 for t in tr if t.reason == r) for r in sorted({t.reason for t in tr})}
            out["sides"][name] = {o: S.summarize([t for t in tr if t.opt == o]) for o in ("CE", "PE")}
    out["run_s"] = round(time.time() - t0)
    return out


def main():
    hist, one_y, out_dir = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    out_dir.mkdir(parents=True, exist_ok=True)
    only = sys.argv[4].split(",") if len(sys.argv) > 4 else None      # optional: run only these period labels
    jobs = [(lab, a, b, str(hist if src == "hist" else one_y)) for lab, a, b, src in PERIODS
            if not only or any(lab.startswith(o) for o in only)]
    with ProcessPoolExecutor(max_workers=len(jobs)) as ex:
        results = list(ex.map(run_period, jobs))
    (out_dir / "multi_year_results.json").write_text(json.dumps(results, indent=1, default=str))
    for r in results:
        print(f"\n=== {r['period']}  ({r['days']} days, {r['stocks_with_data']}/{r['stocks']} stocks with data, {r['run_s']} s)")
        for name, s in r["res"].items():
            if s.get("trades"):
                print(f"  {name:28} trades {s['trades']:5}  win {s['win%']:5}%  net {s['net']:>10,}  PF {s['pf']}  maxDD {s['max_dd']:>9,}")
            else:
                print(f"  {name:28} no trades")


if __name__ == "__main__":
    main()
