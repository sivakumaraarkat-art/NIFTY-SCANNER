"""BTST replay on 5 years of real Kite 1-minute stock candles (Dec-2021..Dec-2026).

    python btst_multi_year.py <hist_data_dir> <1y_data_dir> <out_dir> [period-prefix,...]

Replays run_btst_options_scan_powerful_sl.py's live-movers path at 15:00 and the next session:
  * movers: up/down >= 1.2%, in the top/bottom 25% of the day's range, volume >= 200k, LTP >= 80;
    score = min(95, 70 + 5 x |move| + 5 if volume >= 500k); score >= 86; top 6 per side.
  * option: ATM on the nearest monthly expiry >= 3 calendar days away; premium floor Rs5 (Rs4 in expiry
    week; Rs3.50/2.50 for lots >= 1500 with score >= 85); theta <= 15% of premium per day;
    BTST powerful stop (12-15%); lots = rules.btst_lots (40% gap, 2% of Rs5L); 0 lots = skipped.
  * selection: up to 4 stock contracts (2 CE + 2 PE first when PE is allowed) + 1 NIFTY slot.
  * NIFTY: strategy_rules.index_btst_direction at 15:00, weekly expiry >= 3 days, IV = India VIX.
  * exits: stocks at the next 09:15 open (live) or managed to 11:00 (old: stop, half at T1 then
    breakeven, rest at T2, gap through the stop fills at the open); NIFTY always managed to 11:00.
Premiums are MODELLED with Black-Scholes (IV = 20-day realised vol x 1.0, floor 18%), priced with two
time-decay clocks: calendar time (weekends and holidays decay fully) and trading-session time.
News candidates (the other half of the live input) cannot be replayed.
"""
import json
import math
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import sim_intraday as S  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.scanners import strategy_rules as R  # noqa: E402

ACCOUNT = 500000.0
SCAN_M = 345                      # 15:00 = minute 345 after 09:15
EXIT_M = 105                      # 11:00
NIFTY_LOT = 65


@dataclass(frozen=True)
class BRules:
    name: str = "live"
    stock_pe: bool = False        # BTST_STOCK_PE_ALLOWED
    stock_exit_open: bool = True  # BTST_STOCK_EXIT_AT_OPEN
    include_index: bool = True
    clock: str = "calendar"       # calendar | session
    slippage_pct: float = 0.5
    risk_pct: float = R.BTST_RISK_PCT_OF_ACCOUNT
    gap_pct: float = R.BTST_GAP_LOSS_PCT
    min_score: int = 86
    iv_mult: float = 1.0
    # Real-candle calibration (btst_calibrate.py, 64 contracts, Nov-Dec 2026): next-09:15 option prices
    # were above the calendar-decay model by a median 1.8% after one night and 6.6% after a weekend/holiday.
    adj_1night: float = 0.018
    adj_weekend: float = 0.066


@dataclass
class BTrade:
    day: date
    nxt: date
    sym: str
    opt: str
    kind: str                     # stock | index
    entry: float
    exit: float
    qty: int
    reason: str
    score: int
    hold_days: int
    gross: float = 0.0
    chg: float = 0.0
    net: float = 0.0


def holidays_from_data(root: Path, start: date, end: date) -> set:
    d = pd.read_csv(root / "day" / "NIFTY_50.csv.gz")
    traded = set(pd.to_datetime(d["date"]).dt.date)
    last = max(traded)
    out, day = set(), start
    while day <= min(end, last):
        if day.weekday() < 5 and day not in traded:
            out.add(day)
        day += timedelta(days=1)
    return out


def nifty_weekly_expiries(holidays, start: date, end: date) -> list:
    out, d = [], start
    while d <= end:
        wd = 1 if d >= date(2025, 9, 1) else 3          # Tue from Sep-2025, Thu before
        if d.weekday() == wd:
            e = d
            while e in holidays or e.weekday() >= 5:
                e -= timedelta(days=1)
            out.append(e)
        d += timedelta(days=1)
    return sorted(set(out))


class Clock:
    """Time to expiry in 'days' for Black-Scholes (365-day basis), on a calendar or trading-session clock."""

    def __init__(self, holidays, kind):
        self.hol, self.kind = holidays, kind

    def sessions_left(self, day, minute, expiry):
        n, d = 0, day
        while d <= expiry:
            if d.weekday() < 5 and d not in self.hol:
                n += 1
            d += timedelta(days=1)
        return max(n - minute / 375.0, 15.0 / 375.0)

    def t(self, day, minute, expiry):
        if self.kind == "session":
            return self.sessions_left(day, minute, expiry) * 365.0 / 252.0
        return S.t_days_at(day, minute, expiry)


def btst_sl(entry, delta, iv, theta, vega):
    """options_data_provider.calculate_powerful_sl_engine, BTST branch (12-15% of premium)."""
    buf = entry * abs(delta) * 0.15 + (((iv / 0.20) * entry * 0.08) if iv > 0.20 else 0.0) + abs(theta) * 2.5 + abs(vega) * 7.5
    buf = max(entry * 0.12, min(buf, entry * 0.15))
    return round(entry - buf, 2)


def opt_px(spot, strike, tdays, iv, opt):
    return float(S.bs(spot, strike, tdays, iv, opt))


def managed_exit(path, strike, iv, opt, entry, sl, t1, t2, clock, nday, expiry, mult=1.0):
    """Next session 09:15-11:00: gap through stop fills at the open; stop; half at T1 then breakeven; T2; else 11:00.
    path: [minutes, 5] stock OHLCV for the next day. Returns (average exit price, reason)."""
    o0 = path[0, 0]
    if np.isnan(o0):
        ok = np.where(~np.isnan(path[:, 0]))[0]
        if not len(ok):
            return None, "NO_DATA"
        o0 = path[ok[0], 0]
    open_px = opt_px(o0, strike, clock.t(nday, 0, expiry), iv, opt) * mult
    if open_px <= sl:
        return open_px, "GAP_THROUGH_SL"
    if open_px >= t2:
        return open_px, "GAP_ABOVE_T2"
    half, stop, first = False, sl, None
    last = open_px
    for m in range(0, EXIT_M):
        o, h, l, c = path[m, 0], path[m, 1], path[m, 2], path[m, 3]
        if np.isnan(c):
            continue
        td = clock.t(nday, m, expiry)
        hi = opt_px(h if opt == "CE" else l, strike, td, iv, opt) * mult
        lo = opt_px(l if opt == "CE" else h, strike, td, iv, opt) * mult
        last = opt_px(c, strike, td, iv, opt) * mult
        if lo <= stop:
            px = stop
            return ((first + px) / 2, "T1_THEN_BE") if half else (px, "SL_HIT")
        if not half and hi >= t1:
            half, first, stop = True, t1, entry
        if half and hi >= t2:
            return (first + t2) / 2, "T1_T2"
    return ((first + last) / 2, "T1_THEN_1100") if half else (last, "EXIT_1100")


def run_period(args):
    label, start, end, root, variants = args
    root = Path(root)
    t0 = time.time()
    hol = holidays_from_data(root, start - timedelta(days=40), end + timedelta(days=70))
    for y in range(start.year, end.year + 2):              # data can end before the last expiries
        if date(y, 12, 25).weekday() < 5:
            hol.add(date(y, 12, 25))
    m_exp = S.monthly_expiries(hol, years=tuple(range(start.year, end.year + 2)))
    w_exp = nifty_weekly_expiries(hol, start, end + timedelta(days=40))
    mk = S.Market(root, start, end + timedelta(days=10))
    days = [d for d in mk.days if start <= d <= end]
    nxt_of = {d: mk.days[i + 1] for i, d in enumerate(mk.days[:-1])}
    out = {"period": label, "days": len(days), "res": {}, "splits": {}, "load_s": round(time.time() - t0)}
    for vname, rules in variants.items():
        clock = Clock(hol, rules.clock)
        budget_rules = dict(account_size=ACCOUNT, gap_loss_pct=rules.gap_pct, risk_pct=rules.risk_pct)
        trades = []
        for day in days:
            nday = nxt_of.get(day)
            if nday is None or nday not in mk.arr:
                continue
            A, AN = mk.arr[day], mk.arr[nday]
            bars = A[:, :SCAN_M, :]
            cands = []
            for i, s in enumerate(mk.syms):
                c = bars[i, :, 3]
                ok = ~np.isnan(c)
                if not ok.any():
                    continue
                pc = mk.prev_close.get(s, {}).get(day)
                if not pc or pc <= 0:
                    continue
                ltp = float(c[ok][-1])
                vol = float(np.nansum(bars[i, :, 4]))
                if ltp < 80 or vol < 200000:
                    continue
                hi, lo = float(np.nanmax(bars[i, :, 1])), float(np.nanmin(bars[i, :, 2]))
                pct = (ltp - pc) / pc * 100
                rpos = (ltp - lo) / (hi - lo) * 100 if hi > lo else 50.0
                vb = 5 if vol >= 500000 else 0
                if pct >= 1.2 and rpos >= 75:
                    cands.append((s, "CE", int(min(95, 70 + pct * 5 + vb)), pct, ltp, i))
                elif pct <= -1.2 and rpos <= 25:
                    cands.append((s, "PE", int(min(95, 70 + abs(pct) * 5 + vb)), pct, ltp, i))
            ce = sorted([x for x in cands if x[1] == "CE"], key=lambda x: (x[2], abs(x[3])), reverse=True)[:6]
            pe = sorted([x for x in cands if x[1] == "PE"], key=lambda x: (x[2], abs(x[3])), reverse=True)[:6]
            resolved = []
            for s, opt, score, pct, ltp, i in ce + pe:
                if opt == "PE" and not rules.stock_pe:
                    continue
                if score < rules.min_score:
                    continue
                exp = next((e for e in m_exp if (e - day).days >= 3), None)
                if exp is None:
                    continue
                rv = mk.rv20.get(s, {}).get(day)
                if rv is None or (isinstance(rv, float) and math.isnan(rv)):
                    continue
                iv = max(18.0, rv * rules.iv_mult) / 100
                spot = float(A[i, SCAN_M, 0]) if not np.isnan(A[i, SCAN_M, 0]) else ltp
                strike = round(spot / S.strike_step(spot)) * S.strike_step(spot)
                td = clock.t(day, SCAN_M, exp)
                prem = opt_px(spot, strike, td, iv, opt)
                lot = mk.lot.get(s) or 1
                dte = (exp - day).days
                big = lot >= 1500 and score >= 85
                floor = (2.50 if big else 4.00) if dte <= 3 else (3.50 if big else 5.00)
                if prem < floor:
                    continue
                dlt, th, vg = S.greeks(spot, strike, td, iv, opt)
                if prem <= 0 or abs(th) / prem > 0.15:
                    continue
                sl = btst_sl(prem, dlt, iv, th, vg)
                lots = R.btst_lots(prem, lot, sl_risk=prem - sl, **budget_rules)
                if lots <= 0:
                    continue
                t1, t2 = R.btst_targets(prem, sl)
                resolved.append(dict(sym=s, opt=opt, score=score, pct=pct, i=i, strike=strike, iv=iv, exp=exp,
                                     prem=prem, sl=sl, t1=t1, t2=t2, qty=lots * lot))
            resolved.sort(key=lambda c: (c["score"], abs(c["pct"])), reverse=True)
            sel = [c for c in resolved if c["opt"] == "CE"][:2] + [c for c in resolved if c["opt"] == "PE"][:2]
            sel += [c for c in resolved if c not in sel][:4 - len(sel)]
            picks = [("stock", c) for c in sel]
            # NIFTY slot
            if rules.include_index:
                N = mk.nifty.get(day)
                n_prev = mk.prev_close.get("NIFTY 50", {}).get(day)
                if N is not None and n_prev:
                    nc = N[:SCAN_M, 3]
                    nok = ~np.isnan(nc)
                    if nok.any():
                        n_ltp, n_open = float(nc[nok][-1]), float(N[0, 0])
                        direction = R.index_btst_direction((n_ltp - n_prev) / n_prev * 100, n_ltp, n_open)
                        V = mk.vix.get(day)
                        vix = None
                        if V is not None:
                            vv = V[:SCAN_M, 3]
                            vv = vv[~np.isnan(vv)]
                            vix = float(vv[-1]) if len(vv) else None
                        exp = next((e for e in w_exp if (e - day).days >= 3), None)
                        if direction and vix and exp:
                            opt = "CE" if direction == "BULLISH" else "PE"
                            iv = max(vix, 10.0) / 100
                            strike = round(n_ltp / 50) * 50
                            td = clock.t(day, SCAN_M, exp)
                            prem = opt_px(n_ltp, strike, td, iv, opt)
                            dlt, th, vg = S.greeks(n_ltp, strike, td, iv, opt)
                            if prem > 0 and abs(th) / prem <= 0.15:
                                sl = btst_sl(prem, dlt, iv, th, vg)
                                lots = R.btst_lots(prem, NIFTY_LOT, sl_risk=prem - sl, **budget_rules)
                                if lots > 0:
                                    t1, t2 = R.btst_targets(prem, sl)
                                    picks.append(("index", dict(sym="NIFTY", opt=opt, score=90, pct=0, strike=strike, iv=iv,
                                                                exp=exp, prem=prem, sl=sl, t1=t1, t2=t2, qty=lots * NIFTY_LOT)))
            mult = math.exp(rules.adj_1night if (nday - day).days == 1 else rules.adj_weekend)
            for kind, c in picks:
                path = AN[c["i"]] if kind == "stock" else mk.nifty.get(nday)
                if path is None:
                    continue
                if kind == "stock" and rules.stock_exit_open:
                    o0 = path[0, 0]
                    if np.isnan(o0):
                        okk = np.where(~np.isnan(path[:, 0]))[0]
                        if not len(okk):
                            continue
                        o0 = path[okk[0], 0]
                    px, why = opt_px(o0, c["strike"], clock.t(nday, 0, c["exp"]), c["iv"], c["opt"]) * mult, "EXIT_AT_OPEN"
                else:
                    px, why = managed_exit(path, c["strike"], c["iv"], c["opt"], c["prem"], c["sl"], c["t1"], c["t2"],
                                           clock, nday, c["exp"], mult)
                    if px is None:
                        continue
                slip = rules.slippage_pct / 100
                buy, sell = c["prem"] * (1 + slip), px * (1 - slip)
                tr = BTrade(day, nday, c["sym"], c["opt"], kind, c["prem"], px, c["qty"], why, c["score"], (nday - day).days)
                tr.gross = (sell - buy) * tr.qty
                tr.chg = S.charges(buy, sell, tr.qty)
                tr.net = tr.gross - tr.chg
                trades.append(tr)
        out["res"][vname] = S.summarize(trades)
        sp = {}
        for key, sel_fn in (("stock CE", lambda t: t.kind == "stock" and t.opt == "CE"),
                            ("stock PE", lambda t: t.kind == "stock" and t.opt == "PE"),
                            ("index", lambda t: t.kind == "index"),
                            ("overnight (1 day)", lambda t: t.hold_days == 1),
                            ("weekend/holiday (2+ days)", lambda t: t.hold_days >= 2)):
            sp[key] = S.summarize([t for t in trades if sel_fn(t)])
        g = defaultdict(float)
        for t in trades:
            g[f"{t.day:%Y-%m}"] += t.net
        sp["months_positive"] = f"{sum(v > 0 for v in g.values())}/{len(g)}"
        sp["worst_month"] = round(min(g.values())) if g else 0
        sp["exits"] = {r: sum(1 for t in trades if t.reason == r) for r in sorted({t.reason for t in trades})}
        out["splits"][vname] = sp
    out["run_s"] = round(time.time() - t0)
    return out


LIVE = BRules()
VARIANTS = {
    "LIVE (CE only, sell at open)": LIVE,
    "live, raw calendar decay": replace(LIVE, adj_1night=0.0, adj_weekend=0.0),
    "live + stock PE allowed": replace(LIVE, stock_pe=True),
    "live but stocks held to 11:00": replace(LIVE, stock_exit_open=False),
    "OLD (CE+PE, held to 11:00)": replace(LIVE, stock_pe=True, stock_exit_open=False),
    "live, 1% risk": replace(LIVE, risk_pct=1.0),
    "live, 1% slippage": replace(LIVE, slippage_pct=1.0),
    "live, stocks only (no NIFTY)": replace(LIVE, include_index=False),
}
PERIODS = [
    ("Dec21-Nov22", date(2021, 12, 1), date(2022, 11, 30), "hist"),
    ("Dec22-Nov23", date(2022, 12, 1), date(2023, 11, 30), "hist"),
    ("Dec23-Nov24", date(2023, 12, 1), date(2024, 11, 30), "hist"),
    ("Dec24-Nov25", date(2024, 12, 1), date(2025, 11, 28), "hist"),
    ("Dec25-Dec26", date(2025, 12, 1), date(2026, 12, 17), "1y"),
]


def main():
    hist, one_y, out_dir = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    only = sys.argv[4].split(",") if len(sys.argv) > 4 else None
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = [(lab, a, b, str(hist if src == "hist" else one_y), VARIANTS) for lab, a, b, src in PERIODS
            if not only or any(lab.startswith(o) for o in only)]
    with ProcessPoolExecutor(max_workers=len(jobs)) as ex:
        results = list(ex.map(run_period, jobs))
    (out_dir / "btst_multi_year_results.json").write_text(json.dumps(results, indent=1, default=str))
    for r in results:
        print(f"\n=== {r['period']}  ({r['days']} days, {r['run_s']} s)")
        for name, s in r["res"].items():
            sp = r["splits"][name]
            if s.get("trades"):
                print(f"  {name:32} trades {s['trades']:4}  win {s['win%']:5}%  net {s['net']:>9,}  PF {s['pf']}  "
                      f"maxDD {s['max_dd']:>8,}  months+ {sp['months_positive']}")
            else:
                print(f"  {name:32} no trades")


if __name__ == "__main__":
    main()
