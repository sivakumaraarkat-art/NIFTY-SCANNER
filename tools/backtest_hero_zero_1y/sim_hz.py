"""1-year replay of the live NIFTY / SENSEX Hero-Zero expiry-day scanners on real Kite 1-minute index candles.

Kite serves no candles for expired weekly options, so premiums are MODELLED:
  * Black-Scholes, r = 7%, calendar-minute time to 15:30, IV = iv_mult x India VIX (that minute).
  * Expiry settles on the 15:00-15:30 average of the index (NSE/BSE closing value), so from 15:00 the
    option is priced on that average: A = (sum of closes so far + spot x minutes left) / 30, with the
    variance of the unfixed part of the average (T_left x (left/30)^2 / 3).
  * A minute's option high/low comes from the index high/low in that minute.

Live rules replayed (code as of 2026-12-20):
  NIFTY  nifty_hero_zero_expiry_scanner.py via run_hero_zero_smart.py, cron 14:30 and 14:55, both with GTT.
         Premium band 12-55 before 15:00 (2 lots of 65). Strike: nearest-ATM in band (ties in the 99-capped
         score fall to volume, which is highest at the money). Side: spot vs day open.
  SENSEX sensex_hero_zero_expiry_scanner.py, cron 14:00 (alert), 14:30 (GTT), 15:05 (alert): only the
         14:30 run trades. Band 8-15, 4 lots of 20. Side: range position (>0.6 CE, <0.4 PE), else spot vs open.
  Entry  GTT buy: trigger = ltp + max(0.50, 5%); LIMIT = trigger + max(1.50, 8%) NIFTY / + 0.40 SENSEX.
         The triggered limit order rests and fills on the first minute the premium trades at or below it.
  Exit   gtt_fill_sentinel.py attaches an OCO 2 minutes after the fill (its cron runs every 2 min):
         stop = min(50%, fill - 0.50), target = 2x, whole quantity. Otherwise held to expiry settlement.
"""
from __future__ import annotations

import glob
import json
import math
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

R = 0.07
DATA = Path("D:/NiftyScanner/backtest_data_local/intraday_1y")
HOLIDAYS = Path("D:/NiftyScanner/STOCK_SWING_V1_updated/trader-in/holidays.json")
N_MIN = 375          # 09:15 .. 15:29
AVG_START = 345      # 15:00
TICK = 0.05


def m_of(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m - (9 * 60 + 15)


def ncdf(x):
    x = np.asarray(x, dtype=float)
    z = np.abs(x) / math.sqrt(2.0)
    t = 1.0 / (1.0 + 0.3275911 * z)
    y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-z * z)
    return 0.5 * (1.0 + np.sign(x) * y)


def bs(S, K, t_years, sigma, opt):
    S = np.asarray(S, dtype=float)
    t = np.maximum(np.asarray(t_years, dtype=float), 1e-9)
    sq = sigma * np.sqrt(t)
    d1 = (np.log(S / K) + (R + 0.5 * sigma ** 2) * t) / sq
    d2 = d1 - sq
    if opt == "CE":
        return np.maximum(S * ncdf(d1) - K * np.exp(-R * t) * ncdf(d2), 0.0)
    return np.maximum(K * np.exp(-R * t) * ncdf(-d2) - S * ncdf(-d1), 0.0)


MIN_YEAR = 1.0 / (365 * 1440)


def eff_state(closes: np.ndarray, m: int, spot):
    """(effective underlying, effective time in years) for pricing at the END of minute m with index at spot."""
    if m < AVG_START:
        t = (N_MIN - 1 - m + 0.0) * MIN_YEAR      # to 15:30 (end of the 15:29 bar)
        pre = (AVG_START - 1 - m) * MIN_YEAR       # time until averaging starts
        return spot, max(pre, 0) + 30 * MIN_YEAR / 3.0
    k = m - AVG_START + 1                          # bars already fixed (including this one, at spot)
    fixed = closes[AVG_START:m].sum()
    left = 30 - k
    A = (fixed + spot * (left + 1)) / 30.0
    t_eff = left * MIN_YEAR * (left / 30.0) ** 2 / 3.0
    return A, t_eff


def opt_price(closes, m, spot, K, sigma, opt):
    A, t = eff_state(closes, m, spot)
    if t <= 1e-12:
        return max(A - K, 0.0) if opt == "CE" else max(K - A, 0.0)
    return float(bs(A, K, t, sigma, opt))


def settlement(closes, K, opt):
    A = closes[AVG_START:N_MIN].mean()
    return max(A - K, 0.0) if opt == "CE" else max(K - A, 0.0)


def tick_down(x):
    return max(TICK, math.floor(round(x / TICK, 6)) * TICK)


def tick_up(x):
    return math.ceil(round(x / TICK, 6)) * TICK


def charges(buy_px, sell_px, qty, exercised=False):
    buy, sell = buy_px * qty, max(sell_px, 0) * qty
    brokerage = 20.0 + (0.0 if sell <= 0 else 20.0)
    exch = (buy + sell) * 0.03503 / 100
    sebi = (buy + sell) * 10 / 1e7
    stt = sell * (0.125 if exercised else 0.15) / 100
    stamp = buy * 0.003 / 100
    gst = (brokerage + exch + sebi) * 0.18
    return brokerage + exch + sebi + stt + stamp + gst


# ──────────────────────────────────────────────────────────────
# Data
# ──────────────────────────────────────────────────────────────
def load_min(sym):
    df = pd.concat([pd.read_csv(p) for p in glob.glob(str(DATA / "minute" / f"{sym}_*.csv.gz"))])
    df["date"] = pd.to_datetime(df["date"])
    df = df.drop_duplicates("date").sort_values("date")
    df["d"] = df["date"].dt.date
    df["m"] = (df["date"].dt.hour * 60 + df["date"].dt.minute) - (9 * 60 + 15)
    return df[(df.m >= 0) & (df.m < N_MIN)]


def holidays():
    raw = json.loads(HOLIDAYS.read_text())
    h = raw.get("holidays", raw)
    keys = h.keys() if isinstance(h, dict) else h
    out = set()
    for k in keys:
        try:
            out.add(date.fromisoformat(str(k)[:10]))
        except ValueError:
            pass
    return out


@dataclass
class Day:
    d: date
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    vix: np.ndarray


def to_days(df, vix):
    days = {}
    vg = {d: g for d, g in vix.groupby("d")}
    for d, g in df.groupby("d"):
        if len(g) < 300:
            continue
        arr = {}
        for col in ("open", "high", "low", "close"):
            a = np.full(N_MIN, np.nan)
            a[g.m.values] = g[col].values
            arr[col] = pd.Series(a).ffill().bfill().values
        v = np.full(N_MIN, np.nan)
        if d in vg:
            v[vg[d].m.values] = vg[d]["close"].values
        v = pd.Series(v).ffill().bfill().values
        days[d] = Day(d, arr["open"], arr["high"], arr["low"], arr["close"], v)
    return days


def expiry_days(trading: set, weekday: int):
    """Weekly expiry: that weekday, or the trading day before it when it is a holiday."""
    out = []
    d = min(trading)
    last = max(trading)
    while d <= last:
        if d.weekday() == weekday:
            e = d
            while e not in trading and e > d - timedelta(days=6):
                e -= timedelta(days=1)
            if e in trading:
                out.append(e)
        d += timedelta(days=1)
    return sorted(set(out))


# ──────────────────────────────────────────────────────────────
# Rules
# ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Cfg:
    index: str = "NIFTY"
    scans: tuple = ("14:30", "14:55")      # runs that place a GTT
    band: tuple = (12.0, 55.0)             # premium band at scan time (NIFTY hour-14 band)
    band_late: tuple = (10.0, 42.0)        # NIFTY band from 15:00
    lots: int = 2
    lot_size: int = 65
    step: int = 50
    side_rule: str = "open"                # open | range | momo30 | both
    min_move_pct: float = 0.0              # skip if |spot - open| / open below this (in %)
    entry: str = "gtt"                     # gtt (breakout trigger) | market
    trig_pct: float = 0.05
    limit_pad: str = "nifty"               # nifty (+max(1.5, 8%)) | sensex (+0.40)
    sl_frac: float = 0.50                  # stop at fill x (1 - sl_frac); None-like 1.0 = no stop
    target_x: float = 2.0
    runner: bool = False                   # alert-card plan: half at target_x, rest to runner_x, BE stop
    runner_x: float = 4.0
    oco_lag: int = 2                       # minutes from fill to OCO attach
    time_exit: str = ""                    # e.g. "15:20": sell whatever is open at that bar's close
    otm_steps: int = 0                     # extra strikes out of the money beyond nearest-ATM-in-band
    iv_mult: float = 1.15
    slip: float = 0.01                     # fraction of premium lost per fill
    one_trade_per_day: bool = False
    recent_min_pct: float = 0.0            # agreeN / flipN: recent move must exceed this (in %) to count


NIFTY_LIVE = Cfg()
SENSEX_LIVE = Cfg(index="SENSEX", scans=("14:30",), band=(8.0, 15.0), band_late=(8.0, 15.0), lots=4, lot_size=20,
                  step=100, side_rule="range", limit_pad="sensex")


def pick(day: Day, m: int, cfg: Cfg, sigma: float):
    spot = day.c[m]
    lo, hi = cfg.band if m < AVG_START else cfg.band_late
    move = (spot - day.o[0]) / day.o[0] * 100
    if abs(move) < cfg.min_move_pct:
        return None
    if cfg.side_rule == "open":
        side = "CE" if spot > day.o[0] else "PE"
    elif cfg.side_rule == "momo30":
        side = "CE" if spot > day.c[max(0, m - 30)] else "PE"
    elif cfg.side_rule == "both":
        side = "CE" if (spot > day.o[0] and spot > day.c[max(0, m - 30)]) else (
            "PE" if (spot < day.o[0] and spot < day.c[max(0, m - 30)]) else None)
        if side is None:
            return None
    elif cfg.side_rule.startswith(("agree", "flip")):
        # Day direction (spot vs open, as live) checked against the last N minutes:
        # agreeN = skip when the recent move opposes the day; flipN = take the recent move's side instead.
        # A recent move smaller than recent_min_pct (in %) does not count as opposing.
        n = int(cfg.side_rule[5:] if cfg.side_rule.startswith("agree") else cfg.side_rule[4:])
        side = "CE" if spot > day.o[0] else "PE"
        recent = (spot - day.c[max(0, m - n)]) / spot * 100
        opposes = (side == "CE" and recent < -cfg.recent_min_pct) or (side == "PE" and recent > cfg.recent_min_pct)
        if opposes:
            if cfg.side_rule.startswith("agree"):
                return None
            side = "CE" if side == "PE" else "PE"
    else:  # range (SENSEX live)
        hh, ll = np.max(day.h[:m + 1]), np.min(day.l[:m + 1])
        pos = (spot - ll) / (hh - ll) if hh > ll else 0.5
        side = "CE" if pos > 0.6 else ("PE" if pos < 0.4 else ("CE" if spot > day.o[0] else "PE"))
    atm = round(spot / cfg.step) * cfg.step
    sgn = 1 if side == "CE" else -1
    found = None
    for k in range(-2, 40):                     # walk from slightly ITM outwards
        K = atm + sgn * k * cfg.step
        p = opt_price(day.c, m, spot, K, sigma, side)
        if lo <= p <= hi:
            found = k
            break
    if found is None:
        return None
    K = atm + sgn * (found + cfg.otm_steps) * cfg.step
    p = opt_price(day.c, m, spot, K, sigma, side)
    if p < 0.5:
        return None
    return side, K, p


def path_prices(day: Day, K, side, sigma, m0):
    """Option (open, high, low, close) for minutes m0..374."""
    rows = []
    for m in range(m0, N_MIN):
        po = opt_price(day.c, m, day.o[m], K, sigma, side)
        ph = opt_price(day.c, m, day.h[m], K, sigma, side)
        pl = opt_price(day.c, m, day.l[m], K, sigma, side)
        pc = opt_price(day.c, m, day.c[m], K, sigma, side)
        hi, lo = max(ph, pl, po, pc), min(ph, pl, po, pc)
        rows.append((m, po, hi, lo, pc))
    return rows


def simulate_trade(day: Day, m_scan: int, cfg: Cfg):
    sigma = cfg.iv_mult * day.vix[m_scan] / 100.0
    pk = pick(day, m_scan, cfg, sigma)
    if pk is None:
        return None
    side, K, ltp = pk
    path = path_prices(day, K, side, sigma, m_scan + 1)
    qty = cfg.lots * cfg.lot_size
    # entry
    fill = None
    if cfg.entry == "market":
        fill_m, fill = m_scan + 1, path[0][1] * (1 + cfg.slip)
    else:
        trig = round(ltp + max(0.50, round(ltp * cfg.trig_pct, 1)), 1)
        limit = round(trig + (max(1.50, round(trig * 0.08, 1)) if cfg.limit_pad == "nifty" else 0.40), 1)
        triggered = False
        for m, po, ph, pl, pc in path:
            if not triggered and ph >= trig:
                triggered = True
                px = max(trig, po)
                if px <= limit:
                    fill_m, fill = m, min(limit, px * (1 + cfg.slip))
                    break
                continue
            if triggered and pl <= limit:
                fill_m, fill = m, min(limit, max(pl, po) * (1 + cfg.slip))
                break
    if fill is None:
        return dict(day=day.d, index=cfg.index, scan=m_scan, side=side, K=K, ltp=ltp, filled=False, pnl=0.0)
    # exit
    sl = tick_down(min(fill * (1 - cfg.sl_frac), fill - 0.50)) if cfg.sl_frac < 1 else 0.0
    tgt = tick_up(fill * cfg.target_x)
    run_t = tick_up(fill * cfg.runner_x)
    t_exit = m_of(cfg.time_exit) if cfg.time_exit else None
    legs = []            # (qty, price, reason)
    open_qty = qty
    half_done = False
    stop = sl
    for m, po, ph, pl, pc in path:
        if m < fill_m:
            continue
        armed = m >= fill_m + cfg.oco_lag
        if armed and open_qty > 0:
            if stop > 0 and pl <= stop:
                legs.append((open_qty, max(min(stop, po), pl) * (1 - cfg.slip), "SL" if not half_done else "BE"))
                open_qty = 0
                break
            if not cfg.runner and ph >= tgt:
                legs.append((open_qty, max(tgt, po) * (1 - cfg.slip) if po < tgt * 1.5 else tgt, "T"))
                open_qty = 0
                break
            if cfg.runner:
                if not half_done and ph >= tgt:
                    h = open_qty // 2
                    legs.append((h, tgt * (1 - cfg.slip), "T1"))
                    open_qty -= h
                    half_done, stop = True, fill
                if half_done and ph >= run_t:
                    legs.append((open_qty, run_t * (1 - cfg.slip), "T2"))
                    open_qty = 0
                    break
        if t_exit is not None and m >= t_exit and open_qty > 0:
            legs.append((open_qty, pc * (1 - cfg.slip), "TIME"))
            open_qty = 0
            break
    exercised = False
    if open_qty > 0:
        st = settlement(day.c, K, side)
        legs.append((open_qty, st, "EXP"))
        exercised = st > 0
    gross = sum(q * (p - fill) for q, p, _ in legs)
    sell_avg = sum(q * p for q, p, _ in legs) / qty
    ch = charges(fill, sell_avg, qty, exercised and legs[-1][2] == "EXP")
    return dict(day=day.d, index=cfg.index, scan=m_scan, side=side, K=K, ltp=round(ltp, 2), filled=True,
                fill=round(fill, 2), fill_m=fill_m, exit=legs[-1][2], sell_avg=round(sell_avg, 2), qty=qty,
                gross=round(gross, 2), charges=round(ch, 2), pnl=round(gross - ch, 2),
                spot=day.c[m_scan], vix=day.vix[m_scan])


def run(days: dict, exp: list, cfg: Cfg):
    out = []
    for d in exp:
        if d not in days:
            continue
        taken = set()
        for s in cfg.scans:
            r = simulate_trade(days[d], m_of(s), cfg)
            if r is None:
                continue
            key = (r["side"], r["K"])
            if key in taken:             # live: duplicate GTT on the same contract is refused
                continue
            taken.add(key)
            out.append(r)
            if cfg.one_trade_per_day and r["filled"]:
                break
    return pd.DataFrame(out)


def stats(df):
    if df is None or len(df) == 0 or "filled" not in df:
        return dict(trades=0, net=0.0, pf=0.0, win=0.0, dd=0.0, avg=0.0, alerts=0)
    t = df[df.filled]
    if len(t) == 0:
        return dict(trades=0, net=0.0, pf=0.0, win=0.0, dd=0.0, avg=0.0, alerts=len(df))
    eq = t.pnl.cumsum()
    gp, gl = t.pnl[t.pnl > 0].sum(), -t.pnl[t.pnl < 0].sum()
    return dict(trades=len(t), net=round(t.pnl.sum()), pf=round(gp / gl, 2) if gl > 0 else 99.0,
                win=round((t.pnl > 0).mean() * 100, 1), dd=round((eq - eq.cummax()).min()),
                avg=round(t.pnl.mean()), alerts=len(df))
