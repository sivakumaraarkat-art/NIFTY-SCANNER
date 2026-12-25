"""1-year replay of the live intraday stock-options scanner on real Kite 1-minute stock candles.

Option premiums are MODELLED (Kite serves no candles for expired options): an ATM option on the
nearest monthly expiry (DTE >= 1), Black-Scholes with r = 7% and IV = iv_mult x the stock's 20-day
close-to-close realised volatility (floor iv_floor), held constant through the day. Each minute's
option high/low comes from the stock's high/low. Everything else follows the live code:

  scanner   run_options_intraday_scan_powerful_sl.py + options_data_provider.resolve_option_candidate
  monitor   intraday_trade_monitor.observe_trades (first threshold minute, SL first on a tie,
            90-min / +3% time stop, flat at 15:25)

The "news" candidate source cannot be replayed (headlines were not archived for a year); only the
live-movers path (73% of archived signals) is simulated.
"""
from __future__ import annotations

import gzip
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

R_RATE = 0.07
N_MIN = 375                     # 09:15 .. 15:29
SQUARE_OFF_M = 370              # 15:25 bar


def m_of(t: dtime) -> int:
    return (t.hour * 60 + t.minute) - (9 * 60 + 15)


# ──────────────────────────────────────────────────────────────
# Black-Scholes (same formulas as options_data_provider)
# ──────────────────────────────────────────────────────────────
def ncdf(x):
    """Standard normal CDF, vectorised (Abramowitz-Stegun 7.1.26, |error| < 1.5e-7)."""
    x = np.asarray(x, dtype=float)
    z = np.abs(x) / math.sqrt(2.0)
    t = 1.0 / (1.0 + 0.3275911 * z)
    y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-z * z)
    return 0.5 * (1.0 + np.sign(x) * y)


def bs(spot, strike, t_days, sigma, opt):
    spot = np.asarray(spot, dtype=float)
    t = np.maximum(np.asarray(t_days, dtype=float) / 365.0, (15.0 / 1440.0) / 365.0)
    sq = sigma * np.sqrt(t)
    d1 = (np.log(spot / strike) + (R_RATE + 0.5 * sigma ** 2) * t) / sq
    d2 = d1 - sq
    if opt == "CE":
        return spot * ncdf(d1) - strike * np.exp(-R_RATE * t) * ncdf(d2)
    return strike * np.exp(-R_RATE * t) * ncdf(-d2) - spot * ncdf(-d1)


def greeks(spot, strike, t_days, sigma, opt):
    T = max(t_days / 365.0, (15.0 / 1440.0) / 365.0)
    sigma = max(sigma, 0.05)
    d1 = (math.log(spot / strike) + (R_RATE + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
    N = lambda v: 0.5 * (1 + math.erf(v / math.sqrt(2)))
    if opt == "CE":
        delta = N(d1)
        theta = (-(spot * pdf * sigma) / (2 * math.sqrt(T)) - R_RATE * strike * math.exp(-R_RATE * T) * N(d2)) / 365.0
    else:
        delta = N(d1) - 1.0
        theta = (-(spot * pdf * sigma) / (2 * math.sqrt(T)) + R_RATE * strike * math.exp(-R_RATE * T) * N(-d2)) / 365.0
    vega = (spot * pdf * math.sqrt(T)) / 100.0
    return round(delta, 2), round(theta, 2), round(vega, 2)


def powerful_sl(entry, delta, iv_pct, theta, vega):
    """options_data_provider.calculate_powerful_sl_engine, intraday branch."""
    ivf = iv_pct / 100
    vol = "extreme" if ivf > 0.30 else ("volatile" if ivf > 0.20 else "normal")
    dm = 0.12 if vol == "normal" else (0.15 if vol == "volatile" else 0.18)
    tm = 1.0 if vol == "normal" else (1.2 if vol == "volatile" else 1.5)
    vm = 2.0 if vol != "extreme" else 3.0
    buf = entry * abs(delta) * dm + (((ivf / 0.20) * entry * 0.02) if ivf > 0.20 else 0.0) + abs(theta) * 0.25 * tm + abs(vega) * vm
    buf = max(entry * 0.08, min(buf, entry * 0.135))
    return round(entry - buf, 2)


# ──────────────────────────────────────────────────────────────
# Charges (strategy_rules.option_round_trip_charges, NSE)
# ──────────────────────────────────────────────────────────────
def charges(entry, exit_, qty):
    if qty <= 0 or entry <= 0:
        return 0.0
    buy, sell = entry * qty, max(exit_, 0) * qty
    brokerage = 40.0
    exch = (buy + sell) * 0.03503 / 100
    sebi = (buy + sell) * 10 / 1e7
    stt = sell * 0.15 / 100
    stamp = buy * 0.003 / 100
    gst = (brokerage + exch + sebi) * 0.18
    return round(brokerage + exch + sebi + stt + stamp + gst, 2)


# ──────────────────────────────────────────────────────────────
# Data
# ──────────────────────────────────────────────────────────────
def safe(sym):
    return sym.replace(" ", "_").replace("&", "AND")


def load_minutes(path_dir: Path, sym: str) -> pd.DataFrame:
    parts = sorted(path_dir.glob(f"{safe(sym)}_*.csv.gz"))
    parts = [p for p in parts if p.name[len(safe(sym)) + 1:len(safe(sym)) + 9].isdigit()]
    if not parts:
        return pd.DataFrame()
    df = pd.concat([pd.read_csv(p) for p in parts], ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    return df.drop_duplicates("date").sort_values("date")


class Market:
    """Per-day dense arrays [n_sym, 375] of open/high/low/close/volume (NaN where no trade)."""

    def __init__(self, root: Path, start: date, end: date, symbols=None):
        self.root = root
        uni = json.loads((root / "universe.json").read_text())
        stocks = [s for s in uni if s not in ("NIFTY 50", "INDIA VIX")]
        if symbols:
            stocks = [s for s in stocks if s in symbols]
        self.lot = {s: uni[s]["lot_size"] for s in stocks}
        self.syms = stocks
        self.idx = {s: i for i, s in enumerate(stocks)}
        days: dict[date, dict[str, np.ndarray]] = {}
        self.daily: dict[str, pd.DataFrame] = {}
        allsyms = stocks + ["NIFTY 50", "INDIA VIX"]
        for s in allsyms:
            dp = root / "day" / f"{safe(s)}.csv.gz"
            if dp.exists():
                d = pd.read_csv(dp)
                d["date"] = pd.to_datetime(d["date"]).dt.date
                self.daily[s] = d.set_index("date")
        n = len(stocks)
        self.arr: dict[date, np.ndarray] = {}
        self.nifty: dict[date, np.ndarray] = {}
        self.vix: dict[date, np.ndarray] = {}
        for k, s in enumerate(allsyms):
            df = load_minutes(root / "minute", s)
            if df.empty:
                continue
            df = df[(df["date"].dt.date >= start) & (df["date"].dt.date <= end)]
            mins = (df["date"].dt.hour * 60 + df["date"].dt.minute - 555).to_numpy()
            ok = (mins >= 0) & (mins < N_MIN)
            df, mins = df[ok], mins[ok]
            vals = df[["open", "high", "low", "close", "volume"]].to_numpy(dtype=np.float32)
            dts = df["date"].dt.date.to_numpy()
            for d in np.unique(dts):
                sel = dts == d
                if s == "NIFTY 50":
                    a = self.nifty.setdefault(d, np.full((N_MIN, 5), np.nan, np.float32)); a[mins[sel]] = vals[sel]
                elif s == "INDIA VIX":
                    a = self.vix.setdefault(d, np.full((N_MIN, 5), np.nan, np.float32)); a[mins[sel]] = vals[sel]
                else:
                    a = self.arr.get(d)
                    if a is None:
                        a = self.arr[d] = np.full((n, N_MIN, 5), np.nan, np.float32)
                    a[self.idx[s], mins[sel]] = vals[sel]
        self.days = sorted(d for d in self.arr if d in self.nifty)
        # previous close and 20-day close-to-close realised vol, per symbol per day
        self.prev_close = {}
        self.rv20 = {}
        for s, d in self.daily.items():
            c = d["close"].astype(float)
            lr = np.log(c / c.shift(1))
            rv = lr.rolling(20).std() * math.sqrt(252) * 100
            pc = c.shift(1)
            self.prev_close[s] = pc.to_dict()
            self.rv20[s] = rv.shift(1).to_dict()  # known before the session


# ──────────────────────────────────────────────────────────────
# Expiries: monthly stock options, last Tuesday (holiday -> previous trading day)
# ──────────────────────────────────────────────────────────────
def monthly_expiries(holidays: set[date], years=(2025, 2026, 2027)) -> list[date]:
    out = []
    for y in years:
        for mth in range(1, 13):
            nxt = date(y + (mth == 12), mth % 12 + 1, 1)
            d = nxt - timedelta(days=1)
            wd = 1 if date(y, mth, 1) >= date(2025, 9, 1) else 3   # Tue from Sep-2025, Thu before
            while d.weekday() != wd:
                d -= timedelta(days=1)
            while d in holidays or d.weekday() >= 5:
                d -= timedelta(days=1)
            out.append(d)
    return sorted(out)


def pick_expiry(expiries, today):
    for e in expiries:
        if (e - today).days >= 1:
            return e
    return expiries[-1]


def strike_step(spot):
    # NSE stock-option strike intervals, approximate by price band
    for lim, st in ((50, 1), (100, 2.5), (250, 5), (500, 10), (1000, 20), (2500, 50), (5000, 100), (1e9, 250)):
        if spot < lim:
            return st
    return 100


# ──────────────────────────────────────────────────────────────
# Rules (live defaults) + variants
# ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Rules:
    name: str = "live"
    scan_minutes: tuple = (35, 65, 95, 125, 155, 185, 215)     # 09:50 .. 12:50 (13:00 cutoff)
    min_score: int = 90
    top_n: int = 6
    mover_min_pct: float = 0.3
    mover_range_pos: float = 60.0
    min_vol: int = 30000
    min_ltp: float = 40.0
    min_spot: float = 60.0
    min_premium: float = 3.50
    max_per_scan: int = 2
    morning_cap: int = 5
    daily_cap: int = 10
    max_sl_per_day: int = 3
    count_lag_min: int = 0           # 2 = closes seen by the monitor run 2 min before the scan (live until 25-Dec-2026)
    t1_r: float = 1.35
    t1_min_pct: float = 14.0
    t2_r: float = 2.35
    t2_min_pct: float = 24.0
    exit_at: str = "T1"              # T1 = whole position at T1 (live monitor)
    time_stop_min: int = 90
    time_stop_gain: float = 3.0
    rv_max: float = 60.0
    iv_mult: float = 1.15
    iv_floor: float = 18.0
    slippage_pct: float = 0.5        # per fill, % of premium
    risk_budget: float = 5000.0
    liquidity_bonus: int = 0         # +2 when spread <= 1% (41% of archived candidates); unknown here
    # improvement knobs (off = live behaviour)
    sides: str = "both"              # both | CE | aligned (CE only in non-bearish, PE only in bearish NIFTY)
    vwap_confirm: bool = False       # CE needs ltp > session VWAP, PE ltp < VWAP
    max_pct: float = 99.0            # skip if |move| above this (chasing)
    min_dte: int = 1
    skip_first_scan: bool = False
    trail_be_at: float = 0.0         # move stop to entry once option is up this % (0 = off)
    nifty_align_score: int = 5       # regime ranking bonus
    rel_strength: bool = False       # CE needs stock move > NIFTY move (PE: < NIFTY)
    repeat_bonus: int = 8
    allow_refill: bool = True        # live "guarantee 2 strikes" refill


def time_adj(m: int):
    hm = 555 + m
    if hm <= 600:
        return 1.25, 0.5, "OPENING_VOLATILITY"
    if hm <= 690:
        return 1.0, 1.0, "NORMAL"
    if hm <= 750:
        return 1.1, 0.75, "PRE_LUNCH_LULL"
    if hm <= 870:
        return 1.0, 1.0, "AFTERNOON_TREND"
    return 0.8, 0.5, "LATE_SCALP"


@dataclass
class Trade:
    day: date
    sym: str
    opt: str
    scan_m: int
    strike: float
    expiry: date
    iv: float
    entry: float
    sl: float
    t1: float
    t2: float
    qty: int
    score: int
    pct: float
    regime: str
    exit: float = 0.0
    reason: str = ""
    exit_m: int = 0
    gross: float = 0.0
    chg: float = 0.0
    net: float = 0.0


def t_days_at(day: date, m: int, expiry: date) -> float:
    now = datetime.combine(day, dtime(9, 15)) + timedelta(minutes=m)
    secs = (datetime.combine(expiry, dtime(15, 30)) - now).total_seconds()
    return max(secs / 86400.0, 15.0 / 1440.0)


def simulate_exit(tr: Trade, a: np.ndarray, rules: Rules) -> None:
    """a: [375, 5] stock bars. Monitor starts at the bar after the signal minute."""
    start = tr.scan_m + 1
    ms = np.arange(start, N_MIN)
    hi, lo, cl = a[start:, 1].astype(float), a[start:, 2].astype(float), a[start:, 3].astype(float)
    ok = ~np.isnan(cl)
    ms, hi, lo, cl = ms[ok], hi[ok], lo[ok], cl[ok]
    if len(ms) == 0:
        tr.exit, tr.reason, tr.exit_m = tr.entry, "NO_DATA", tr.scan_m
        return
    td = np.array([t_days_at(tr.day, int(m), tr.expiry) for m in ms])
    p_hi_spot = hi if tr.opt == "CE" else lo
    p_lo_spot = lo if tr.opt == "CE" else hi
    o_hi = bs(p_hi_spot, tr.strike, td, tr.iv, tr.opt)
    o_lo = bs(p_lo_spot, tr.strike, td, tr.iv, tr.opt)
    o_cl = bs(cl, tr.strike, td, tr.iv, tr.opt)
    sl = tr.sl
    target = tr.t1 if rules.exit_at == "T1" else tr.t2
    ts_m = tr.scan_m + rules.time_stop_min        # first bar at/after start + N min (signal ~hh:mm:20)
    ts_done = rules.time_stop_min <= 0
    for i, m in enumerate(ms):
        if m > SQUARE_OFF_M:
            break
        stop = o_lo[i] <= sl
        tgt = o_hi[i] >= target
        if stop:
            tr.exit, tr.reason, tr.exit_m = sl, ("SL_HIT" if sl < tr.entry else "BE_STOP"), int(m)
            return
        if tgt:
            tr.exit, tr.reason, tr.exit_m = target, ("T1_HIT" if rules.exit_at == "T1" else "T2_HIT"), int(m)
            return
        if rules.trail_be_at > 0 and o_hi[i] >= tr.entry * (1 + rules.trail_be_at / 100) and sl < tr.entry:
            sl = tr.entry
        if not ts_done and m >= ts_m + 1:
            ts_done = True
            if (o_cl[i] - tr.entry) / tr.entry * 100 < rules.time_stop_gain:
                tr.exit, tr.reason, tr.exit_m = float(o_cl[i]), "TIME_STOP", int(m)
                return
    last = np.where(ms <= SQUARE_OFF_M)[0]
    j = last[-1] if len(last) else len(ms) - 1
    tr.exit, tr.reason, tr.exit_m = float(o_cl[j]), "EOD_SQUARE_OFF", int(ms[j])


def run(mk: Market, rules: Rules, expiries, days=None, record_candidates=False):
    trades: list[Trade] = []
    for day in (days or mk.days):
        A = mk.arr[day]
        N = mk.nifty[day]
        V = mk.vix.get(day)
        n_prev = mk.prev_close.get("NIFTY 50", {}).get(day)
        state = {"opts": set(), "under": set(), "success": set(), "loss": set(), "open": {}, "selected_syms": defaultdict(int)}
        day_trades: list[Trade] = []
        exp = pick_expiry([e for e in expiries if (e - day).days >= rules.min_dte] or expiries, day)
        for si, m in enumerate(rules.scan_minutes):
            if rules.skip_first_scan and si == 0:
                continue
            # trades closed before this scan update state
            seen = m - rules.count_lag_min
            n_sl = sum(1 for t in day_trades if t.reason == "SL_HIT" and t.exit_m < seen)
            open_now = {t.sym for t in day_trades if t.exit_m >= seen}
            open_opts = {f"{t.sym}{t.strike}{t.opt}" for t in day_trades if t.exit_m >= seen}
            success = {t.sym for t in day_trades if t.exit_m < seen and t.reason in ("T1_HIT", "T2_HIT")}
            loss = {t.sym for t in day_trades if t.exit_m < seen and t.reason == "SL_HIT"}
            loss_opts = {f"{t.sym}{t.strike}{t.opt}" for t in day_trades if t.exit_m < seen and t.reason == "SL_HIT"}
            count = len({f"{t.sym}{t.strike}{t.opt}" for t in day_trades})
            if n_sl >= rules.max_sl_per_day or count >= rules.daily_cap:
                continue
            morning = (555 + m) < 720
            if morning and count >= rules.morning_cap:
                continue
            quota = (rules.morning_cap if morning else rules.daily_cap) - count
            limit = min(rules.max_per_scan, quota)
            if limit <= 0:
                continue
            # NIFTY regime and VIX at scan time
            nb = N[:m]
            nl = nb[~np.isnan(nb[:, 3])]
            if len(nl) == 0 or not n_prev:
                continue
            n_ltp, n_open = float(nl[-1, 3]), float(nl[0, 0])
            n_pct = (n_ltp - n_prev) / n_prev * 100
            regime = "BULLISH" if (n_pct >= 0.3 and n_ltp >= n_open) else ("BEARISH" if (n_pct <= -0.3 and n_ltp <= n_open) else "NEUTRAL")
            vix = None
            if V is not None:
                vv = V[:m, 3]
                vv = vv[~np.isnan(vv)]
                vix = float(vv[-1]) if len(vv) else None
            sl_mult, size_mult, phase = time_adj(m)
            if vix and vix > 18:
                size_mult *= 0.5
                sl_mult *= 1.25
            if phase == "OPENING_VOLATILITY" and vix and vix > 16:
                continue
            # live movers at scan time
            bars = A[:, :m, :]
            closes = bars[:, :, 3]
            have = ~np.all(np.isnan(closes), axis=1)
            bull, bear = [], []
            for i in np.where(have)[0]:
                s = mk.syms[i]
                pc = mk.prev_close.get(s, {}).get(day)
                if not pc or pc <= 0:
                    continue
                c = closes[i]
                valid = ~np.isnan(c)
                ltp = float(c[valid][-1])
                hi = float(np.nanmax(bars[i, :, 1]))
                lo = float(np.nanmin(bars[i, :, 2]))
                vol = float(np.nansum(bars[i, :, 4]))
                if ltp < rules.min_ltp or vol < rules.min_vol:
                    continue
                pct = (ltp - pc) / pc * 100
                rng = hi - lo
                rpos = (ltp - lo) / rng * 100 if rng > 0 else 50.0
                vb = 5 if vol >= 500000 else (2 if vol >= 250000 else 0)
                if pct >= rules.mover_min_pct and rpos >= rules.mover_range_pos:
                    bull.append((s, "CE", int(min(96, 70 + pct * 5 + vb)), pct, ltp, i))
                elif pct <= -rules.mover_min_pct and rpos <= 100 - rules.mover_range_pos:
                    bear.append((s, "PE", int(min(96, 70 + abs(pct) * 5 + vb)), pct, ltp, i))
            bull.sort(key=lambda x: x[2], reverse=True)
            bear.sort(key=lambda x: x[2], reverse=True)
            movers = bull[:rules.top_n] + bear[:rules.top_n]
            cands = []
            for s, opt, score, pct, ltp, i in movers:
                rep = state["selected_syms"][s] >= 1
                if rep:
                    score = min(98, score + rules.repeat_bonus)
                score = max(0, min(98, score + rules.liquidity_bonus))
                if abs(pct) > rules.max_pct:
                    continue
                if rules.sides in ("CE", "PE") and opt != rules.sides:
                    continue
                if rules.sides == "aligned" and ((opt == "PE") != (regime == "BEARISH")):
                    continue
                if rules.rel_strength and ((opt == "CE" and pct <= n_pct) or (opt == "PE" and pct >= n_pct)):
                    continue
                if rules.vwap_confirm:
                    v = bars[i, :, 4].astype(float)
                    tp = (bars[i, :, 1] + bars[i, :, 2] + bars[i, :, 3]).astype(float) / 3
                    ok = ~np.isnan(tp) & (v > 0)
                    if ok.any():
                        vwap = float(np.sum(tp[ok] * v[ok]) / np.sum(v[ok]))
                        if (opt == "CE" and ltp <= vwap) or (opt == "PE" and ltp >= vwap):
                            continue
                # resolve option (modelled)
                spot = float(A[i, m, 0]) if not np.isnan(A[i, m, 0]) else ltp
                if spot < rules.min_spot:
                    continue
                rv = mk.rv20.get(s, {}).get(day)
                if rv is None or (isinstance(rv, float) and math.isnan(rv)):
                    continue
                if rv > rules.rv_max:
                    continue
                iv = max(rules.iv_floor, rv * rules.iv_mult) / 100
                st = strike_step(spot)
                strike = round(spot / st) * st
                td = t_days_at(day, m, exp)
                prem = float(bs(spot, strike, td, iv, opt))
                if prem < rules.min_premium:
                    continue
                # anti-exhaustion: option surged >55% from its open and sits >92% of its high
                day_open = float(A[i, 0, 0]) if not np.isnan(A[i, 0, 0]) else spot
                o_open = float(bs(day_open, strike, t_days_at(day, 0, exp), iv, opt))
                ext = float(np.nanmax(bars[i, :, 1])) if opt == "CE" else float(np.nanmin(bars[i, :, 2]))
                o_high = float(bs(ext, strike, td, iv, opt))
                if o_open > 0 and (prem - o_open) / o_open * 100 > 55 and prem / max(o_high, 1e-9) * 100 > 92:
                    continue
                if score < rules.min_score:
                    continue
                cands.append(dict(sym=s, opt=opt, score=score, pct=pct, spot=spot, strike=strike, iv=iv, prem=prem,
                                  rep=rep, key=f"{s}{strike}{opt}"))
            # selection (print_powerful_sl_results)
            fresh, seen = [], set()
            for c in cands:
                if c["key"] in loss_opts or c["key"] in open_opts or c["sym"] in open_now or c["sym"] in loss:
                    continue
                if c["key"] in state["opts"]:
                    continue
                if c["sym"] in state["under"] and c["sym"] not in success:
                    continue
                if c["sym"] in seen:
                    continue
                seen.add(c["sym"]); fresh.append(c)
            if rules.allow_refill and len(fresh) < limit:
                keys = {c["key"] for c in fresh}
                for c in cands:
                    if c["key"] in loss_opts or c["key"] in open_opts or c["sym"] in open_now or c["sym"] in loss or c["sym"] in seen:
                        continue
                    if c["key"] not in keys:
                        fresh.append(c); keys.add(c["key"]); seen.add(c["sym"])
                    if len(fresh) >= limit:
                        break

            def sk(c):
                bonus = rules.nifty_align_score if ((regime == "BULLISH" and c["opt"] == "CE") or (regime == "BEARISH" and c["opt"] == "PE")) else 0
                return (50 if c["rep"] else 0) + c["score"] + bonus
            fresh.sort(key=sk, reverse=True)
            picked = []
            for c in fresh:
                ivp = c["iv"] * 100
                aligned = (regime == "BULLISH" and c["opt"] == "CE") or (regime == "BEARISH" and c["opt"] == "PE")
                if (ivp > 40 and not aligned) or ivp > 45:
                    continue
                picked.append(c)
                if len(picked) >= limit:
                    break
            for c in picked:
                entry = c["prem"]
                td = t_days_at(day, m, exp)
                dlt, th, vg = greeks(c["spot"], c["strike"], td, c["iv"], c["opt"])
                sl0 = powerful_sl(entry, dlt, c["iv"] * 100, th, vg)
                risk = round((entry - sl0) * sl_mult, 2)
                sl = max(0.05, round(entry - risk, 2))
                risk = entry - sl
                t1 = round(entry + max(risk * rules.t1_r, entry * rules.t1_min_pct / 100), 2)
                t2 = round(entry + max(risk * rules.t2_r, entry * rules.t2_min_pct / 100), 2)
                lot = mk.lot.get(c["sym"]) or 1
                lots = max(1, int(rules.risk_budget / (risk * lot))) if risk > 0 else 1
                if c["iv"] * 100 > 40 and lots > 1:
                    lots = max(1, lots // 2)
                if lot >= 2500:
                    lots = 1
                elif lot >= 1500 and lots > 2:
                    lots = 2
                lots = max(1, int(lots * size_mult))
                tr = Trade(day, c["sym"], c["opt"], m, c["strike"], exp, c["iv"], entry, sl, t1, t2, lots * lot,
                           c["score"], c["pct"], regime)
                simulate_exit(tr, A[mk.idx[c["sym"]]], rules)
                slip = rules.slippage_pct / 100
                buy = tr.entry * (1 + slip)
                sell = tr.exit * (1 - slip)
                tr.gross = (sell - buy) * tr.qty
                tr.chg = charges(buy, sell, tr.qty)
                tr.net = tr.gross - tr.chg
                day_trades.append(tr)
                state["opts"].add(c["key"]); state["under"].add(c["sym"]); state["selected_syms"][c["sym"]] += 1
        trades.extend(day_trades)
    return trades


def summarize(trades, label=""):
    if not trades:
        return {"label": label, "trades": 0}
    net = np.array([t.net for t in trades])
    by_day = defaultdict(float)
    for t in trades:
        by_day[t.day] += t.net
    eq = np.cumsum([by_day[d] for d in sorted(by_day)])
    dd = float(np.min(eq - np.maximum.accumulate(eq))) if len(eq) else 0.0
    wins = net[net > 0].sum()
    losses = -net[net < 0].sum()
    return {"label": label, "trades": len(trades), "win%": round(float((net > 0).mean() * 100), 1),
            "gross": round(sum(t.gross for t in trades)), "charges": round(sum(t.chg for t in trades)),
            "net": round(float(net.sum())), "avg": round(float(net.mean())),
            "pf": round(float(wins / losses), 2) if losses > 0 else None,
            "max_dd": round(dd), "days": len(by_day), "losing_days": sum(1 for v in by_day.values() if v < 0)}
