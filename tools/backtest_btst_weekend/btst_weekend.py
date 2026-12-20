"""BTST over weekends and holidays: is a Friday / pre-holiday hold worse than a normal night?

Reuses the 10-year engine (src/scanners/backtest_underlying_10y.py) and its cached candles
(backtest_data/hist10y, no new Kite downloads). Live rules: stock BTST CE only, sold at the
09:15 open (variant NEW@OPEN); NIFTY with its trend rule and stop/T1/11:00 exit (variant NEW).

The 10-year engine counts option time in trading sessions, so a Friday->Monday hold loses
one session of time value, like any other night. Real options also decay over the weekend,
so the run is repeated with calendar time: a 3-day gap costs 3 days of time value.

Run on the VM from STOCK_SWING_V1_updated:  python tools/backtest_btst_weekend/btst_weekend.py
"""
from __future__ import annotations

import math
import statistics as st
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.scanners import backtest_underlying_10y as B  # noqa: E402
from src.scanners.options_data_provider import get_kite_client  # noqa: E402

SESSION_PRICE = B.Opt.price


def calendar_price(self, spot, ts):
    """Time value runs on calendar days (365/yr) instead of trading sessions."""
    if not hasattr(self, "entry_dt"):
        sessions = sorted(self.day_index, key=self.day_index.get)
        d0 = sessions[self.i0]
        mins = int(round(self.f0 * 375)) + 9 * 60 + 15
        self.entry_dt = datetime(d0.year, d0.month, d0.day, mins // 60, mins % 60)
        self.dte_cal = self.dte * 365.0 / 252.0
    elapsed = (ts - self.entry_dt).total_seconds() / 86400.0
    t = max(self.dte_cal - elapsed, 0.03) / 365.0
    return B.bs_price(spot, self.k, t, self.vol, self.opt)


def collect(kite, model: str) -> list[dict]:
    B.Opt.price = SESSION_PRICE if model == "session" else calendar_price
    fetch = B.Fetcher(kite, ROOT.parent / "backtest_data" / "hist10y")
    nse = {i["tradingsymbol"]: i["instrument_token"] for i in kite.instruments("NSE")}
    end = datetime(2026, 12, 18).date()
    start = end - timedelta(days=int(10 * 365.25))
    universe = [(s, nse[s], False) for s in B.STOCKS if s in nse] + [(n, t, True) for n, t in B.INDEX_TOKENS.items()]
    rows = []
    for name, token, is_index in universe:
        daily = fetch.bars(name, token, start - timedelta(days=60), end, "day")
        m15 = fetch.bars(name, token, start, end, "15minute")
        days = B.group_days(m15)
        if not days:
            continue
        closes = {b[0].date(): b[4] for b in daily}
        dlist = sorted(closes)
        prev_close, vol_of = {}, {}
        for i, d in enumerate(dlist):
            if i:
                prev_close[d] = closes[dlist[i - 1]]
            vol_of[d] = B.rv20([closes[x] for x in dlist[max(0, i - 21):i]])
        sessions = sorted(set(days) | set(dlist))
        order = sorted(days)
        prev_session = {order[i + 1]: order[i] for i in range(len(order) - 1)}
        dte = B.DTE_INDEX if is_index else B.DTE_STOCK
        for r in B.btst_trades(name, days, prev_close, vol_of, sessions, dte, is_index):
            live = (r["variant"] == "NEW" and is_index) or (r["variant"] == "NEW@OPEN" and not is_index and r["side"] == "CE")
            if not live:
                continue
            entry_day = prev_session[r["day"]]
            r["gap_days"] = (r["day"] - entry_day).days
            r["entry_dow"] = entry_day.strftime("%a")
            rows.append(r)
        print(f"  {model}: {name} done ({len(rows)} rows)", flush=True)
    return rows


def bucket(r) -> str:
    if r["gap_days"] == 1:
        return "1 night (Mon-Thu)"
    if r["gap_days"] == 3 and r["entry_dow"] == "Fri":
        return "Fri -> Mon (3 days)"
    return f"holiday gap ({r['gap_days']} days)" if r["gap_days"] <= 3 else "long holiday (4+ days)"


def stats(rows):
    n = len(rows)
    net = [r["net"] for r in rows]
    rets = [r["ret_pct"] for r in rows]
    wins = sum(1 for x in net if x > 0)
    gp = sum(x for x in net if x > 0)
    gl = -sum(x for x in net if x < 0)
    return {"n": n, "win": 100 * wins / n if n else 0, "avg_ret": st.mean(rets) if n else 0,
            "median_ret": st.median(rets) if n else 0, "avg_net": st.mean(net) if n else 0,
            "net": sum(net), "pf": gp / gl if gl else math.inf,
            "p5": sorted(rets)[max(0, int(0.05 * n) - 1)] if n else 0}


def table(title, rows):
    groups = defaultdict(list)
    for r in rows:
        groups[bucket(r)].append(r)
    out = [f"### {title}", "", "| Hold | Trades | Win % | Avg option return | Median | 5th pct | Avg net ₹ | Net ₹ | PF |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for k in ["1 night (Mon-Thu)", "Fri -> Mon (3 days)", "holiday gap (2 days)", "holiday gap (3 days)", "long holiday (4+ days)"]:
        if k in groups:
            s = stats(groups[k])
            out.append(f"| {k} | {s['n']:,} | {s['win']:.1f} | {s['avg_ret']:+.2f}% | {s['median_ret']:+.2f}% | "
                       f"{s['p5']:+.1f}% | {s['avg_net']:,.0f} | {s['net']:,.0f} | {s['pf']:.2f} |")
    return "\n".join(out) + "\n"


def main() -> int:
    kite = get_kite_client()
    if kite is None:
        print("No Kite session")
        return 1
    parts = ["# BTST weekend / holiday hold backtest", "",
             "10 years, cached 15-minute candles, live rules (stock CE sold at the open; NIFTY trend rule, stop/T1/11:00). "
             "Option prices are modelled (Black-Scholes, ATM, IV = 1.1 x 20-day realised vol), so absolute P&L is a proxy; "
             "the comparison between hold lengths is the point.", ""]
    for model, label in (("session", "Time value by trading session (the 10-year engine as is)"),
                         ("calendar", "Time value by calendar day (weekend decay charged)")):
        rows = collect(kite, model)
        parts.append(f"## {label}\n")
        parts.append(table("Stock BTST (CE, sold at the open)", [r for r in rows if not r["index"]]))
        parts.append(table("NIFTY BTST", [r for r in rows if r["index"]]))
    out = ROOT.parent / "backtest_runs" / f"btst_weekend_{datetime.now():%Y%m%d_%H%M}.md"
    out.write_text("\n".join(parts), encoding="utf-8")
    print("\n".join(parts))
    print(f"Report: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
