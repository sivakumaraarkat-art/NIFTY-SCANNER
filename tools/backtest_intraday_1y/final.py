import pickle, sys, json
from collections import defaultdict
from dataclasses import replace
from datetime import date
from pathlib import Path
sys.path.insert(0, ".")
import sim_intraday as S
OUT = Path("D:/NiftyScanner/backtest_data_local/results_1y")
mk = pickle.loads((OUT / "market.pkl").read_bytes())
hol = {date.fromisoformat(x) for x in json.loads(Path("D:/NiftyScanner/STOCK_SWING_V1_updated/trader-in/holidays.json").read_text())["holidays"]} | {date(2025,12,25)}
EXP = S.monthly_expiries(hol)
cut = date(2026, 7, 31)
L = S.Rules(iv_mult=1.0)
N = replace(L, exit_at="T2", skip_first_scan=True, vwap_confirm=True)
res = {}
for nm, r in (("live", L), ("new", N)):
    tr = S.run(mk, r, EXP)
    res[nm] = tr
    for lab, sel in (("full", tr), ("tuning", [t for t in tr if t.day <= cut]), ("heldout", [t for t in tr if t.day > cut])):
        print(nm, lab, S.summarize(sel))
print("monthly new:")
g = defaultdict(list)
for t in res["new"]:
    g[f"{t.day:%Y-%m}"].append(t)
for k in sorted(g):
    s = S.summarize(g[k]); print(k, s["trades"], s["win%"], s["net"], s["pf"])
gl = defaultdict(list)
for t in res["live"]:
    gl[f"{t.day:%Y-%m}"].append(t)
print("monthly live:", {k: S.summarize(v)["net"] for k, v in sorted(gl.items())})
print("sides new:", {o: S.summarize([t for t in res["new"] if t.opt == o])["net"] for o in ("CE", "PE")})
print("exits new:", {r: len([t for t in res["new"] if t.reason == r]) for r in ("T2_HIT", "SL_HIT", "TIME_STOP", "EOD_SQUARE_OFF")})
for slip in (1.0,):
    print("slip1", S.summarize(S.run(mk, replace(N, slippage_pct=slip), EXP)))
for ivm in (0.85, 1.15):
    print("iv", ivm, S.summarize(S.run(mk, replace(N, iv_mult=ivm), EXP)))
# model optimism haircut: recorded vs model gross 124,940 / 164,306
h = 124940 / 164306
s = S.summarize(res["new"]); print("haircut net", round(s["gross"] * h - s["charges"]))
with open(OUT / "trades_new_rules.csv", "w") as fh:
    fh.write("day,sym,opt,scan_min,strike,expiry,iv,entry,sl,t1,t2,qty,score,pct,regime,exit,reason,gross,charges,net\n")
    for t in res["new"]:
        fh.write(f"{t.day},{t.sym},{t.opt},{t.scan_m},{t.strike},{t.expiry},{t.iv:.3f},{t.entry:.2f},{t.sl:.2f},{t.t1:.2f},{t.t2:.2f},{t.qty},{t.score},{t.pct:.2f},{t.regime},{t.exit:.2f},{t.reason},{t.gross:.0f},{t.chg:.0f},{t.net:.0f}\n")
