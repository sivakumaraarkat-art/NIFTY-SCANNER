"""Run the 1-year intraday stock-options backtest: live rules, diagnostics, pre-set variants, OOS check."""
import json
import pickle
import sys
import time
from collections import defaultdict
from dataclasses import replace, asdict
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import sim_intraday as S  # noqa: E402

DATA = Path(sys.argv[1])
OUT = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
START, END = date(2025, 12, 1), date(2026, 12, 18)
IS_END = date(2026, 7, 31)          # tune on Dec-2025..Jul-2026, check on Aug..Dec-2026

hol = set()
hj = json.loads(Path(r"D:/NiftyScanner/STOCK_SWING_V1_updated/trader-in/holidays.json").read_text())
for x in hj.get("holidays") or {}:
    hol.add(date.fromisoformat(str(x)[:10]))
hol |= {date(2025, 12, 25)}
EXP = S.monthly_expiries(hol)

pk = OUT / "market.pkl"
t0 = time.time()
if pk.exists():
    mk = pickle.loads(pk.read_bytes())
else:
    mk = S.Market(DATA, START, END)
    pk.write_bytes(pickle.dumps(mk, protocol=pickle.HIGHEST_PROTOCOL))
print(f"market: {len(mk.days)} days {mk.days[0]}..{mk.days[-1]}, {len(mk.syms)} stocks, {time.time()-t0:.0f}s", flush=True)

days_is = [d for d in mk.days if d <= IS_END]
days_oos = [d for d in mk.days if d > IS_END]
IV_MULT = float(sys.argv[3]) if len(sys.argv) > 3 else 1.15
BASE = S.Rules(iv_mult=IV_MULT)


def row(trades, label):
    s = S.summarize(trades, label)
    return s


def fmt(rows, title):
    out = [f"\n### {title}\n", "| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg ₹ | PF | Max DD ₹ | Losing days |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in rows:
        if not s.get("trades"):
            out.append(f"| {s['label']} | 0 | | | | | | | | |")
            continue
        out.append(f"| {s['label']} | {s['trades']} | {s['win%']} | {s['gross']:,} | {s['charges']:,} | {s['net']:,} | {s['avg']:,} | "
                   f"{s['pf']} | {s['max_dd']:,} | {s['losing_days']}/{s['days']} |")
    return "\n".join(out)


def bucket(trades, key, title):
    g = defaultdict(list)
    for t in trades:
        g[key(t)].append(t)
    return fmt([row(v, str(k)) for k, v in sorted(g.items(), key=lambda kv: str(kv[0]))], title)


report = [f"# 1-year intraday stock-options backtest ({mk.days[0]} to {mk.days[-1]})",
          f"{len(mk.syms)} F&O stocks, real Kite 1-minute candles; modelled ATM premiums (IV = {IV_MULT} x RV20, floor 18%), "
          f"0.5% slippage per fill, Zerodha charges. Tuning period {days_is[0]}..{days_is[-1]} ({len(days_is)} days), "
          f"held-out check {days_oos[0]}..{days_oos[-1]} ({len(days_oos)} days)."]

phase = sys.argv[4] if len(sys.argv) > 4 else "all"

base_all = S.run(mk, BASE, EXP)
base_is = [t for t in base_all if t.day <= IS_END]
base_oos = [t for t in base_all if t.day > IS_END]
report.append(fmt([row(base_all, "Live rules, full year"), row(base_is, "Live rules, tuning period"),
                   row(base_oos, "Live rules, held-out period")], "Live rules"))
report.append(bucket(base_all, lambda t: f"{t.day:%Y-%m}", "Live rules by month"))
report.append(bucket(base_all, lambda t: t.opt, "Live rules: CE vs PE"))
report.append(bucket(base_all, lambda t: f"{t.opt} in {t.regime} NIFTY", "Live rules: side vs NIFTY regime"))
report.append(bucket(base_all, lambda t: f"{(555 + t.scan_m)//60:02d}:{(555 + t.scan_m)%60:02d}", "Live rules by scan time"))
report.append(bucket(base_all, lambda t: ("<2%" if abs(t.pct) < 2 else "2-3%" if abs(t.pct) < 3 else "3-4%" if abs(t.pct) < 4 else "4-6%" if abs(t.pct) < 6 else "6%+"), "Live rules by stock move at entry"))
report.append(bucket(base_all, lambda t: ("DTE<=3" if (t.expiry - t.day).days <= 3 else "DTE 4-10" if (t.expiry - t.day).days <= 10 else "DTE 11+"), "Live rules by days to expiry"))
report.append(bucket(base_all, lambda t: t.reason, "Live rules by exit"))
(OUT / "report_base.md").write_text("\n".join(report), encoding="utf-8")
print("\n".join(report), flush=True)
if phase == "base":
    raise SystemExit

VARIANTS = {
    "sides=aligned": dict(sides="aligned"),
    "sides=CE": dict(sides="CE"),
    "vwap_confirm": dict(vwap_confirm=True),
    "rel_strength": dict(rel_strength=True),
    "max_pct=6": dict(max_pct=6.0),
    "skip_first_scan": dict(skip_first_scan=True),
    "trail_be_at=8": dict(trail_be_at=8.0),
    "exit_at=T2": dict(exit_at="T2"),
    "t1 1.0R/10%": dict(t1_r=1.0, t1_min_pct=10.0),
    "time_stop off": dict(time_stop_min=0),
    "time_stop 60": dict(time_stop_min=60),
    "min_dte=5": dict(min_dte=5),
    "min_score=85": dict(min_score=85),
    "min_score=95": dict(min_score=95),
}
rows = [row(base_is, "Live rules")]
res = {}
for name, kw in VARIANTS.items():
    tr = S.run(mk, replace(BASE, name=name, **kw), EXP, days=days_is)
    res[name] = S.summarize(tr, name)
    rows.append(res[name])
    print(name, res[name], flush=True)
report.append(fmt(rows, "One change at a time, tuning period only"))

# greedy combination on the tuning period: keep a change only if it raises net AND profit factor
base_s = S.summarize(base_is)
order = sorted(VARIANTS, key=lambda k: res[k].get("net", -1e18), reverse=True)
kept = {}
cur = base_s
steps = [row(base_is, "Live rules")]
for name in order:
    s = res[name]
    if not s.get("trades") or s["net"] <= base_s["net"]:
        continue
    trial = {**kept, **VARIANTS[name]}
    tr = S.run(mk, replace(BASE, **trial), EXP, days=days_is)
    ts = S.summarize(tr, "+ " + name)
    if ts["trades"] >= 100 and ts["net"] > cur["net"] and (ts["pf"] or 0) >= (cur.get("pf") or 0):
        kept = trial
        cur = ts
        steps.append(ts)
        print("kept", name, ts, flush=True)
report.append(fmt(steps, "Greedy combination (tuning period): keep a change only if net and profit factor both rise"))
final = replace(BASE, name="improved", **kept)
(OUT / "final_rules.json").write_text(json.dumps({k: v for k, v in asdict(final).items()}, indent=1, default=str))

fin_is = S.run(mk, final, EXP, days=days_is)
fin_oos = S.run(mk, final, EXP, days=days_oos)
report.append(fmt([row(base_oos, "Live rules, held-out"), row(fin_oos, "Improved rules, held-out"),
                   row(base_is, "Live rules, tuning"), row(fin_is, "Improved rules, tuning")],
                  "Held-out check (Aug-Dec 2026, never used for tuning)"))
fin_all = fin_is + fin_oos
report.append(bucket(fin_all, lambda t: f"{t.day:%Y-%m}", "Improved rules by month"))
for slip in (0.25, 1.0):
    tr = S.run(mk, replace(final, slippage_pct=slip), EXP)
    report.append(fmt([row(tr, f"Improved rules, full year, slippage {slip}%/fill")], f"Slippage {slip}%"))
for ivm in (IV_MULT * 0.85, IV_MULT * 1.15):
    tr = S.run(mk, replace(final, iv_mult=ivm), EXP)
    tb = S.run(mk, replace(BASE, iv_mult=ivm), EXP)
    report.append(fmt([row(tb, f"Live, IV x{ivm:.2f}"), row(tr, f"Improved, IV x{ivm:.2f}")], f"IV model sensitivity x{ivm:.2f}"))
(OUT / "report.md").write_text("\n".join(report), encoding="utf-8")
with open(OUT / "trades_improved.csv", "w", encoding="utf-8") as fh:
    fh.write("day,sym,opt,scan,strike,expiry,iv,entry,sl,t1,qty,score,pct,regime,exit,reason,gross,charges,net\n")
    for t in fin_all:
        fh.write(f"{t.day},{t.sym},{t.opt},{t.scan_m},{t.strike},{t.expiry},{t.iv:.3f},{t.entry:.2f},{t.sl:.2f},{t.t1:.2f},{t.qty},"
                 f"{t.score},{t.pct:.2f},{t.regime},{t.exit:.2f},{t.reason},{t.gross:.0f},{t.chg:.0f},{t.net:.0f}\n")
print("\n".join(report[-8:]))
