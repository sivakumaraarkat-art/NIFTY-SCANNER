"""Which time of day is good for intraday stock-option entries? 5 years, each 30-minute scan slot.

    python slot_study.py <hist_data_dir> <1y_data_dir> <out_dir>

1. Model-free (stock candles only):
   - typical size of a stock's move in each 30-minute window (median |return|, share of moves > 1%);
   - follow-through: stocks passing the live mover filter at each slot, their move in the signal direction
     from the next bar's open to the 15:25 close, and the best move within 90 minutes.
2. Option replay with the live rules (T2 exit, VWAP check, 90-min time stop, 15:25 square-off):
   - every slot alone (no morning quota, so the slots don't take each other's trades);
   - realistic schedules sharing the daily caps: live 10:20-12:50, extended to 13:50, to 14:50, afternoon only.
"""
import json
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import sim_intraday as S  # noqa: E402
from multi_year import LIVE, PERIODS, holidays_from_data  # noqa: E402

SLOTS = tuple(range(35, 336, 30))              # 09:50, 10:20, ..., 14:50 (minutes after 09:15)
LIVE_SLOTS = tuple(m for m in SLOTS if 65 <= m <= 215)


def hm(m):
    t = 555 + m
    return f"{t // 60:02d}:{t % 60:02d}"


BASE = replace(LIVE, skip_first_scan=False)
VARIANTS = {f"slot {hm(m)} alone": replace(BASE, scan_minutes=(m,), morning_cap=99) for m in SLOTS}
VARIANTS.update({
    "SCHEDULE live 10:20-12:50": replace(BASE, scan_minutes=LIVE_SLOTS),
    "SCHEDULE 10:20-13:50": replace(BASE, scan_minutes=LIVE_SLOTS + (245, 275)),
    "SCHEDULE 10:20-14:50": replace(BASE, scan_minutes=LIVE_SLOTS + (245, 275, 305, 335)),
    "SCHEDULE afternoon only 12:20-14:50": replace(BASE, scan_minutes=(185, 215, 245, 275, 305, 335), morning_cap=99),
})


def model_free(mk):
    win = defaultdict(list)                     # 30-min window -> |return| %
    ft = defaultdict(lambda: {"to_close": [], "best90": []})
    for day in mk.days:
        A = mk.arr[day]
        cl = A[:, :, 3]
        for w0 in range(0, 360, 30):           # 09:15-09:45 ... 15:15-15:25
            a, b = cl[:, w0], cl[:, min(w0 + 29, 369)]
            ok = ~np.isnan(a) & ~np.isnan(b) & (a > 0)
            win[hm(w0)] += list(np.abs(b[ok] / a[ok] - 1) * 100)
        for m in SLOTS:
            for i, s in enumerate(mk.syms):
                pc = mk.prev_close.get(s, {}).get(day)
                c = cl[i, :m]
                v = ~np.isnan(c)
                if not pc or not v.any() or np.isnan(A[i, m, 0]):
                    continue
                ltp = float(c[v][-1])
                vol = float(np.nansum(A[i, :m, 4]))
                if ltp < 40 or vol < 30000:
                    continue
                hi, lo = np.nanmax(A[i, :m, 1]), np.nanmin(A[i, :m, 2])
                pct = (ltp - pc) / pc * 100
                rpos = (ltp - lo) / (hi - lo) * 100 if hi > lo else 50
                if pct >= 0.3 and rpos >= 60:
                    sign = 1
                elif pct <= -0.3 and rpos <= 40:
                    sign = -1
                else:
                    continue
                if min(96, 70 + abs(pct) * 5 + (5 if vol >= 500000 else 0)) < 90:
                    continue
                entry = float(A[i, m, 0])
                end = A[i, m:S.SQUARE_OFF_M + 1, 3]
                end = end[~np.isnan(end)]
                if not len(end):
                    continue
                ft[hm(m)]["to_close"].append(sign * (end[-1] / entry - 1) * 100)
                seg = A[i, m:min(m + 90, S.SQUARE_OFF_M) + 1]
                best = np.nanmax(seg[:, 1]) / entry - 1 if sign > 0 else 1 - np.nanmin(seg[:, 2]) / entry
                ft[hm(m)]["best90"].append(best * 100)
    out_w = {k: dict(median_abs=round(float(np.median(v)), 3), pct_over_1=round(float(np.mean(np.array(v) > 1) * 100), 1))
             for k, v in win.items() if v}
    out_f = {k: dict(n=len(v["to_close"]), mean_to_close=round(float(np.mean(v["to_close"])), 3),
                     pct_right=round(float(np.mean(np.array(v["to_close"]) > 0) * 100), 1),
                     median_best90=round(float(np.median(v["best90"])), 3))
             for k, v in ft.items() if v["to_close"]}
    return out_w, out_f


def run_period(args):
    label, start, end, root = args
    root = Path(root)
    t0 = time.time()
    hol = holidays_from_data(root, start - timedelta(days=40), end + timedelta(days=60))
    hol |= {date(2026, 12, 25)} if end.year == 2026 else set()
    exp = S.monthly_expiries(hol, years=tuple(range(start.year, end.year + 2)))
    mk = S.Market(root, start, end)
    out = {"period": label, "res": {}, "by_slot_in_schedule": {}}
    for name, rules in VARIANTS.items():
        tr = S.run(mk, rules, exp)
        out["res"][name] = S.summarize(tr)
        if name.startswith("SCHEDULE"):
            g = defaultdict(list)
            for t in tr:
                g[hm(t.scan_m)].append(t)
            out["by_slot_in_schedule"][name] = {k: S.summarize(v) for k, v in sorted(g.items())}
    out["windows"], out["follow_through"] = model_free(mk)
    out["run_s"] = round(time.time() - t0)
    return out


def main():
    hist, one_y, out_dir = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = [(lab, a, b, str(hist if src == "hist" else one_y)) for lab, a, b, src in PERIODS]
    with ProcessPoolExecutor(max_workers=len(jobs)) as ex:
        results = list(ex.map(run_period, jobs))
    (out_dir / "slot_study_results.json").write_text(json.dumps(results, indent=1, default=str))
    for r in results:
        print(f"\n=== {r['period']} ({r['run_s']} s)")
        for name, s in r["res"].items():
            print(f"  {name:38} trades {s.get('trades', 0):5}  win {s.get('win%', 0):5}%  net {s.get('net', 0):>10,}  PF {s.get('pf')}")


if __name__ == "__main__":
    main()
