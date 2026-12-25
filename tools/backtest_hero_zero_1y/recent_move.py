"""NIFTY Hero-Zero: should the side also agree with the last N minutes?

Live rule (22-Dec-2026): side = spot vs day open, no stop, sell all at 2x or hold to expiry.
Variants: agreeN skips the scan when the last N minutes move against the day's direction;
flipN takes the recent move's side instead. Thresholds: the recent move must exceed X% to count.

Periods: the 1-year set used on 20-Dec (Dec-2025..Dec-2026, Tuesday expiries) plus 4 unseen years
(Dec-2021..Nov-2025; Thursday expiries until Aug-2025, Tuesday from Sep-2025).
Run from D:/NiftyScanner/backtest_data_local/results_hero_zero_1y.
"""
import pickle
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import sim_hz
from sim_hz import NIFTY_LIVE, replace, run, stats, to_days, load_min, expiry_days

IV = 1.25
LIVE = replace(NIFTY_LIVE, sl_frac=1.0, iv_mult=IV)

D1, E1 = pickle.load(open("market.pkl", "rb"))
D1, E1 = D1["NIFTY"], E1["NIFTY"]

sim_hz.DATA = Path("D:/NiftyScanner/backtest_data_local/intraday_hist")
Dh = to_days(load_min("NIFTY_50"), load_min("INDIA_VIX"))
trading = set(Dh)
thu = [d for d in expiry_days(trading, 3) if d < date(2025, 9, 1)]
tue = [d for d in expiry_days(trading, 1) if d >= date(2025, 9, 1)]
Eh = sorted(thu + tue)

PERIODS = [("Last year Dec25-Dec26", D1, E1)]
for y0 in (2021, 2022, 2023, 2024):
    lo, hi = date(y0, 12, 1), date(y0 + 1, 12, 1)
    PERIODS.append((f"Unseen Dec{str(y0)[2:]}-Nov{str(y0 + 1)[2:]}", Dh, [d for d in Eh if lo <= d < hi]))

VARIANTS = [("Live (day direction only)", LIVE)]
for n in (5, 10, 15, 20, 30):
    for th in (0.0, 0.05, 0.10):
        VARIANTS.append((f"Skip if last {n}m opposes (>{th}%)", replace(LIVE, side_rule=f"agree{n}", recent_min_pct=th)))
for n in (10, 15):
    for th in (0.0, 0.05):
        VARIANTS.append((f"Flip if last {n}m opposes (>{th}%)", replace(LIVE, side_rule=f"flip{n}", recent_min_pct=th)))

out = []


def line(s=""):
    print(s, flush=True)
    out.append(s)


line("# NIFTY Hero-Zero: recent-move check, backtest " + date.today().isoformat())
line(f"Expiries: last year {len(E1)}, unseen years {len(Eh)}. Premiums modelled (BS, IV {IV}x VIX), 1% slippage/fill, charges included, 2 lots of 65.")
line()
hdr = "| Rule | " + " | ".join(p[0] for p in PERIODS) + " | 4 unseen yrs | Yrs better than live |"
line(hdr)
line("|" + "---|" * (len(PERIODS) + 3))
rows = {}
for name, cfg in VARIANTS:
    res = [stats(run(Dd, Ee, cfg)) for _, Dd, Ee in PERIODS]
    rows[name] = res
for name, _ in VARIANTS:
    res = rows[name]
    live = rows["Live (day direction only)"]
    unseen = sum(r["net"] for r in res[1:])
    better = sum(1 for r, l in zip(res, live) if r["net"] > l["net"])
    cells = [f"{r['net']:+,} ({r['trades']}t, PF {r['pf']})" for r in res]
    line(f"| {name} | " + " | ".join(cells) + f" | {unseen:+,} | {better}/5 |")

# Drawdown and per-trade detail for live vs the best by unseen total
best = max((n for n, _ in VARIANTS[1:]), key=lambda n: sum(r["net"] for r in rows[n][1:]))
line()
line(f"Best by unseen-years total: **{best}**")
for n in ("Live (day direction only)", best):
    r = rows[n]
    line(f"- {n}: max DD per period {[x['dd'] for x in r]}, win% {[x['win'] for x in r]}")

# What the live rule did on scans where the last 15 minutes opposed the day
cfgA = replace(LIVE, side_rule="agree15")
for label, Dd, Ee in PERIODS:
    live_t = run(Dd, Ee, LIVE)
    keep = run(Dd, Ee, cfgA)
    if len(live_t) == 0:
        continue
    k = set(zip(keep.day, keep.scan)) if len(keep) else set()
    skipped = live_t[[(d, s) not in k for d, s in zip(live_t.day, live_t.scan)]]
    f = skipped[skipped.filled]
    line(f"- {label}: live scans the 15-min check would skip: {len(skipped)} alerts, {len(f)} filled, P&L of those {f.pnl.sum():+,.0f}")

Path("results_recent_move.md").write_text("\n".join(out), encoding="utf-8")
print("saved results_recent_move.md")
