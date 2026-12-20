import pickle, sys
from datetime import date
from sim_hz import *
D, E = pickle.load(open("market.pkl", "rb"))
IV = {"NIFTY": 1.25, "SENSEX": 1.6}
SPLIT = date(2026, 8, 1)
def part(ix, which):
    return [d for d in E[ix] if (d < SPLIT) == (which == "tune")]
def score(ix, cfg, which):
    res = []
    for k in (0.85, 1.0, 1.15):
        res.append(stats(run(D[ix], part(ix, which), replace(cfg, iv_mult=IV[ix] * k))))
    return res
ix = sys.argv[1]
base = NIFTY_LIVE if ix == "NIFTY" else SENSEX_LIVE
scan_opts = [("14:30",), ("14:55",), ("15:00",), ("15:10",), ("14:30", "14:55")] if ix == "NIFTY" else [("14:00",), ("14:30",), ("14:55",), ("15:05",)]
knobs = {
    "scans": scan_opts,
    "target_x": [1.5, 2.0, 2.5, 3.0],
    "sl_frac": [0.3, 0.4, 0.5, 0.6, 1.0],
    "runner": [False, True],
    "entry": ["gtt", "market"],
    "side_rule": ["open", "momo30", "both", "range"],
    "min_move_pct": [0.0, 0.2, 0.4],
    "time_exit": ["", "15:15", "15:20"],
    "otm_steps": [0, 1],
    "oco_lag": [2, 0],
}
def key(r):  # net summed over IV levels; PF at mid IV
    return sum(x["net"] for x in r), r[1]["pf"]
cur = base
cur_s = score(ix, cur, "tune")
print("LIVE tune", [(x["trades"], x["net"], x["pf"]) for x in cur_s])
print("LIVE held", [(x["trades"], x["net"], x["pf"]) for x in score(ix, cur, "held")])
for rnd in range(2):
    for kn, opts in knobs.items():
        for v in opts:
            if getattr(cur, kn) == v:
                continue
            c = replace(cur, **{kn: v})
            s = score(ix, c, "tune")
            better = all(s[i]["net"] > cur_s[i]["net"] for i in range(3)) and s[1]["pf"] > cur_s[1]["pf"] and s[1]["trades"] >= 10
            print(f"  {kn}={v}: {[(x['trades'], x['net'], x['pf']) for x in s]}{'  <-- keep' if better else ''}", flush=True)
            if better:
                cur, cur_s = c, s
print("FINAL", {k: getattr(cur, k) for k in knobs})
print("FINAL tune", [(x["trades"], x["net"], x["pf"], x["dd"]) for x in cur_s])
print("FINAL held", [(x["trades"], x["net"], x["pf"], x["dd"]) for x in score(ix, cur, "held")])
pickle.dump(cur, open(f"best_{ix}.pkl", "wb"))
