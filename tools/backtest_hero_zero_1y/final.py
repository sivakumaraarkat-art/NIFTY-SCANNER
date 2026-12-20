"""Round 2: live rules vs the changed code (NIFTY no stop), full year / tuning / held-out, stress tests."""
import pickle
from datetime import date
from sim_hz import *
D, E = pickle.load(open("market.pkl", "rb"))
SPLIT = date(2026, 8, 1)
IV = {"NIFTY": 1.25, "SENSEX": 1.6}
NEW = {"NIFTY": replace(NIFTY_LIVE, sl_frac=1.0), "SENSEX": SENSEX_LIVE}
OLD = {"NIFTY": NIFTY_LIVE, "SENSEX": SENSEX_LIVE}
out = []
def line(s): print(s); out.append(s)
for ix in ("NIFTY", "SENSEX"):
    line(f"\n## {ix}  ({len(E[ix])} expiry days)")
    line("| Rules | Period | Trades | Net | PF | Win % | Max DD | Avg/trade |")
    line("|---|---|---|---|---|---|---|---|")
    for name, cfgs in (("Live (stop -50%)", OLD), ("New", NEW)):
        for per, ds in (("Full year", E[ix]), ("Tuning Dec-Jul", [d for d in E[ix] if d < SPLIT]), ("Held-out Aug-Dec", [d for d in E[ix] if d >= SPLIT])):
            s = stats(run(D[ix], ds, replace(cfgs[ix], iv_mult=IV[ix])))
            line(f"| {name} | {per} | {s['trades']} | {s['net']:,} | {s['pf']} | {s['win']} | {s['dd']:,} | {s['avg']:,} |")
    line("\nStress (full year, new rules):")
    for lab, kw in (("IV x0.85", dict(iv_mult=IV[ix]*0.85)), ("IV x1.15", dict(iv_mult=IV[ix]*1.15)), ("slippage 2%/fill", dict(iv_mult=IV[ix], slip=0.02)),
                    ("slippage 3%/fill", dict(iv_mult=IV[ix], slip=0.03)), ("one trade/day", dict(iv_mult=IV[ix], one_trade_per_day=True))):
        s = stats(run(D[ix], E[ix], replace(NEW[ix], **kw))); o = stats(run(D[ix], E[ix], replace(OLD[ix], **kw)))
        line(f"- {lab}: new {s['net']:,} (PF {s['pf']}, DD {s['dd']:,}) vs live {o['net']:,} (PF {o['pf']})")
    t = run(D[ix], E[ix], replace(NEW[ix], iv_mult=IV[ix])); t = t[t.filled]
    t.to_csv(f"trades_new_{ix}.csv", index=False)
    line(f"\nExits (new): {t.exit.value_counts().to_dict()} | worst 5: {sorted(t.pnl.round().tolist())[:5]} | best 5: {sorted(t.pnl.round().tolist())[-5:]}")
    w = t.groupby("day").pnl.sum()
    line(f"Worst expiry day: {w.min():,.0f} ({w.idxmin()}) | losing days {int((w<0).sum())}/{len(w)}")
open("results_round2.md", "w", encoding="utf-8").write("\n".join(out))
