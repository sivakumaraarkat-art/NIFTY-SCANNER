"""Possible swing-rule changes on the saved 09:32-style signals (run backtest.py NSE first). First half and second half shown apart."""
import contextlib, io, pickle, sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).parent))
import backtest as B

if __name__ == "__main__":
    with contextlib.redirect_stdout(io.StringIO()):
        from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector as sec
    F, N = B.load("NSE"), B.nifty_table()
    sig = pickle.load(open(B.DATA / "result_NSE.pkl", "rb"))["NSE", "live"]["sig"]
    cal = sorted(N); mon = np.array([d for d in cal if pd.Timestamp(d).weekday() == 0 and d > cal[60]])
    cl = pd.Series({d: N[d][3] for d in cal}); trend = {w: (cl > cl.rolling(w).mean()).shift(1) for w in (20, 50)}
    COST = B.CHARGES + .002                                    # charges + 0.2% slippage
    old = B.exit_trade

    def stopx(k):
        return {m: [(i, {**c, "stop_loss": c["entry"] - k * (c["entry"] - c["stop_loss"])}) for i, c in v] for m, v in sig.items()}

    def when(f):
        return {m: v for m, v in sig.items() if f(m)}

    def show(name, s=sig, hold=10, tmul=None, one=False, **k):
        B.HOLD = hold
        if tmul:
            B.exit_trade = lambda d, b, i, e, sl, t1, t2, tf=False: old(d, b, i, e, sl, e + tmul * (t1 - e), max(t2, e + tmul * (t1 - e)), tf)
        t = B.simulate(F, s, mon, N, sec, cost=COST, **k); B.HOLD, B.exit_trade = 10, old
        h = np.datetime64("2024-08-12"); a, b, c = (B.stats(x) for x in (t, [x for x in t if x["date"] < h], [x for x in t if x["date"] >= h]))
        yr = [round(sum(x["net"] for x in t if str(x["date"])[:4] == str(y)) / 1000, 1) for y in range(2022, 2027)]
        print(f"{name:34} n {a['n']:4} win {a['win']:3.0f}% PF {a['pf']:.2f} (half1 {b['pf']:.2f}, half2 {c['pf']:.2f}) net {a['net']:+8,.0f} fall {a['dd']:8,.0f} years(k) {yr}")
        return t

    show("OLD: weak-market rule broken", weak_rule=False)
    base = show("NOW: weak-market rule working")
    print("  picks per scan day:", pd.Series([x["date"] for x in base]).value_counts().describe()[["count", "mean", "max"]].round(1).to_dict(), "score", pd.Series([x["score"] for x in base]).value_counts().to_dict())
    for k in (.75, 1.25, 1.5, 2): show(f"stop x{k}", stopx(k))
    for k in (.75, 1.5, 2): show(f"target x{k}", tmul=k)
    for h in (5, 15, 20): show(f"hold {h} days", hold=h)
    for w in (20, 50): show(f"NIFTY above {w}-day average", when(lambda m: bool(trend[w].get(m, False))))
    for w in (20, 50): show(f"  same {w}-day, no 09:32 rule", when(lambda m: bool(trend[w].get(m, False))), weak_rule=False)
