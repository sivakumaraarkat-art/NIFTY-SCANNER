import pickle, sys, json
from dataclasses import replace
from datetime import date
from pathlib import Path
sys.path.insert(0, ".")
import sim_intraday as S
OUT = Path("D:/NiftyScanner/backtest_data_local/results_1y")
mk = pickle.loads((OUT / "market.pkl").read_bytes())
hol = {date.fromisoformat(x) for x in json.loads(Path("D:/NiftyScanner/STOCK_SWING_V1_updated/trader-in/holidays.json").read_text())["holidays"]} | {date(2025,12,25)}
EXP = S.monthly_expiries(hol)
oos = [d for d in mk.days if d > date(2026, 7, 31)]
F = S.Rules(iv_mult=1.0, exit_at="T2", time_stop_min=0, skip_first_scan=True, vwap_confirm=True)
drops = {"all four": {}, "without T2 exit (T1)": dict(exit_at="T1"), "without dropping time stop (90m)": dict(time_stop_min=90),
         "without skipping 09:50": dict(skip_first_scan=False), "without VWAP": dict(vwap_confirm=False),
         "all four + PE only": dict(sides="PE_only")}
for name, kw in drops.items():
    if kw.get("sides") == "PE_only":
        continue
    for lab, days in (("held-out", oos), ("full year", None)):
        s = S.summarize(S.run(mk, replace(F, **kw), EXP, days=days), name)
        print(f"{lab:9s} | {name:34s} | n={s['trades']} win={s['win%']} net={s['net']:,} pf={s['pf']} dd={s['max_dd']:,}", flush=True)
