import pickle, sys
from datetime import date
from sim_hz import *
D, E = pickle.load(open("market.pkl", "rb"))
IV = {"NIFTY": 1.25, "SENSEX": 1.6}
SPLIT = date(2026, 8, 1)
def sc(ix, cfg):
    out = []
    for which in ("tune", "held"):
        ds = [d for d in E[ix] if (d < SPLIT) == (which == "tune")]
        out.append([stats(run(D[ix], ds, replace(cfg, iv_mult=IV[ix] * k))) for k in (0.85, 1.0, 1.15)])
    return out
ix = sys.argv[1]
base = NIFTY_LIVE if ix == "NIFTY" else SENSEX_LIVE
scan_opts = [("14:30",), ("14:55",), ("15:00",), ("15:10",)] if ix == "NIFTY" else [("14:00",), ("14:55",), ("15:05",), ("14:30", "14:55")]
tests = [("scans", v) for v in scan_opts] + [("target_x", 1.5), ("target_x", 3.0), ("sl_frac", 0.4), ("sl_frac", 0.6), ("sl_frac", 1.0),
         ("runner", True), ("entry", "market"), ("side_rule", "momo30"), ("side_rule", "both"), ("side_rule", "range" if ix == "NIFTY" else "open"),
         ("min_move_pct", 0.2), ("min_move_pct", 0.4), ("time_exit", "15:20"), ("otm_steps", 1), ("oco_lag", 0), ("one_trade_per_day", True)]
b = sc(ix, base)
fmt = lambda r: " ".join(f"{x['net']:>7}" for x in r)
print(f"{'LIVE':28} tune {fmt(b[0])} | held {fmt(b[1])}  trades {b[0][1]['trades']}/{b[1][1]['trades']}")
for kn, v in tests:
    s = sc(ix, replace(base, **{kn: v}))
    both = all(s[h][i]["net"] > b[h][i]["net"] for h in (0, 1) for i in range(3))
    print(f"{kn+'='+str(v):28} tune {fmt(s[0])} | held {fmt(s[1])}  trades {s[0][1]['trades']}/{s[1][1]['trades']}{'   <== better in BOTH halves, all IV' if both else ''}", flush=True)
