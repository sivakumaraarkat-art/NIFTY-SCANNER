"""Crude-oil alert backtest (20-Dec-2026).

Replays crude_master_analyzer's bias rules at each scheduled run (10:00, 17:30, 19:30, 21:00 IST)
on 1-minute CRUDEOIL27JANFUT bars, then simulates buying the alert's primary ATM option
(SL -18%, T1 +25%, T2 +50%, 100 bbl per lot).

Limits:
- PCR points are left out: there is no option-chain history.
- Kite has no expired options, so option prices come from Black-76. IV is calibrated from the
  ATM premiums in the live crude log; the check below compares model and real premiums.
- If a 1-minute bar touches both the stop and the target, the stop is counted (conservative).
"""
import math, re, sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
LOT = 100                      # barrels per lot
SLIP = 0.005                   # 0.5% of premium per side (bid/ask + impact)
SLOTS = [time(10, 0), time(17, 30), time(19, 30), time(21, 0)]
SESSION_END = time(23, 29)
OPT_EXPIRIES = [date(2026, 9, 16), date(2026, 10, 16), date(2026, 11, 17), date(2026, 12, 16), date(2027, 1, 15)]


def charges(buy_prem, sell_prem):
    """MCX option round trip for 1 lot (Zerodha): Rs20 x2 brokerage, CTT 0.05% on sell,
    exchange 0.0418%, SEBI Rs10/cr, stamp 0.003% on buy, GST 18% on brokerage+exchange+SEBI."""
    b, s = buy_prem * LOT, sell_prem * LOT
    brok = 40.0
    exch = 0.000418 * (b + s)
    sebi = 1e-6 * (b + s)
    return brok + 0.0005 * s + exch + sebi + 0.00003 * b + 0.18 * (brok + exch + sebi)


def n_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def black76(F, K, T, sigma, kind):
    T = max(T, 1e-5)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if kind == "CE":
        return F * n_cdf(d1) - K * n_cdf(d2)
    return K * n_cdf(-d2) - F * n_cdf(-d1)


def implied_vol(price, F, K, T, kind):
    lo, hi = 0.05, 2.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if black76(F, K, T, mid, kind) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def year_frac(ts, expiry):
    end = datetime.combine(expiry, time(23, 30))
    return max((end - ts).total_seconds(), 60) / (365 * 86400)


def next_expiry(d):
    """The analyzer skips an option expiring the same day."""
    return min(e for e in OPT_EXPIRIES if e > d)


def calibrate_iv(log_path):
    """IV of each logged PRIMARY ATM option at its run time."""
    txt = Path(log_path).read_text(encoding="utf-8", errors="ignore")
    out = []
    for block in txt.split("MCX CRUDE OIL MASTER ANALYZER | ")[1:]:
        m_t = re.match(r"(\d{2}-\w{3}-\d{4} \d{2}:\d{2} [AP]M)", block)
        m_f = re.search(r"Active Future: \S+ \(Exp [\d-]+\) \| LTP: ₹([\d,\.]+)", block)
        m_e = re.search(r"Expiry: ([\d-]+) \| ATM: (\d+)", block)
        m_p = re.search(r"\[PRIMARY ATM \(\w+\)\] CRUDEOIL\w+?(\d+)(CE|PE) \| LTP: ₹([\d\.]+)", block)
        if not (m_t and m_f and m_e and m_p):
            continue
        ts = datetime.strptime(m_t.group(1), "%d-%b-%Y %I:%M %p")
        F = float(m_f.group(1).replace(",", ""))
        exp = date.fromisoformat(m_e.group(1))
        K, kind, prem = float(m_p.group(1)), m_p.group(2), float(m_p.group(3))
        if prem <= 0:
            continue
        T = year_frac(ts, exp)
        out.append({"ts": ts, "F": F, "K": K, "kind": kind, "prem": prem, "dte": T * 365,
                    "iv": implied_vol(prem, F, K, T, kind)})
    return pd.DataFrame(out)


def load_bars():
    d = pd.read_csv(HERE / "CRUDEOIL27JANFUT.csv.gz", parse_dates=["date"]).set_index("date").sort_index()
    days = d.groupby(d.index.date).size()
    keep = set(days[days > 300].index)
    return d[[x in keep for x in d.index.date]]


def rsi(series, n=14):
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0).rolling(n).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(n).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50.0)


def signal_at(bars, ts):
    """Bias at ts with the analyzer's points (PCR left out). Returns dict or None."""
    hist = bars[(bars.index > ts - timedelta(days=7)) & (bars.index <= ts)]
    today = hist[hist.index.date == ts.date()]
    if len(today) < 20:
        return None
    m15 = hist["close"].resample("15min").last().dropna()
    e9, e21, e50 = (m15.ewm(span=s, adjust=False).mean().iloc[-1] for s in (9, 21, 50))
    r = rsi(m15).iloc[-1]
    ltp = today["close"].iloc[-1]
    tp = (today["high"] + today["low"] + today["close"]) / 3
    vol = today["volume"].clip(lower=0)
    vwap = (tp * vol).sum() / vol.sum() if vol.sum() > 0 else tp.mean()
    bull = bear = 0
    bull, bear = (bull + 25, bear) if ltp > vwap else (bull, bear + 25)
    bull, bear = (bull + 20, bear) if e9 > e21 else (bull, bear + 20)
    bull, bear = (bull + 15, bear) if ltp > e50 else (bull, bear + 15)
    if r >= 55:
        bull += 15
    elif r <= 45:
        bear += 15
    bull, bear = (bull + 10, bear) if ltp >= today["open"].iloc[0] else (bull, bear + 10)
    if bull == bear:
        return None
    return {"ts": ts, "F": float(ltp), "kind": "CE" if bull > bear else "PE", "bull": bull, "bear": bear,
            "margin": abs(bull - bear)}


def simulate(bars, sig, iv, exit_mode):
    """exit_mode: 't2' (all out at T2/SL), 't1' (all out at T1/SL), 'half' (half T1, rest T2 / SL moved to entry)."""
    ts, F0, kind = sig["ts"], sig["F"], sig["kind"]
    exp = next_expiry(ts.date())
    K = round(F0 / 50) * 50
    p0 = black76(F0, K, year_frac(ts, exp), iv, kind)
    entry = p0 * (1 + SLIP)
    sl, t1, t2 = p0 * 0.82, p0 * 1.25, p0 * 1.50
    path = bars[(bars.index > ts) & (bars.index <= datetime.combine(ts.date(), SESSION_END))]
    legs, stop, half_done = [], sl, False
    exit_px, reason = None, "close"
    for t, row in path.iterrows():
        T = year_frac(t, exp)
        # the worst and best option price inside the bar
        lo_f, hi_f = (row["low"], row["high"]) if kind == "CE" else (row["high"], row["low"])
        p_lo, p_hi = black76(lo_f, K, T, iv, kind), black76(hi_f, K, T, iv, kind)
        if p_lo <= stop:
            exit_px, reason = stop, ("stop" if stop < p0 else "breakeven")
            break
        if exit_mode == "t1" and p_hi >= t1:
            exit_px, reason = t1, "T1"
            break
        if exit_mode == "half" and not half_done and p_hi >= t1:
            legs.append(t1 * (1 - SLIP)); half_done, stop = True, p0
        if exit_mode in ("t2", "half") and p_hi >= t2:
            exit_px, reason = t2, "T2"
            break
    if exit_px is None:
        last = path.iloc[-1] if len(path) else None
        exit_px = black76(last["close"], K, year_frac(path.index[-1], exp), iv, kind) if last is not None else p0
    sell = exit_px * (1 - SLIP)
    if exit_mode == "half" and legs:
        gross = (legs[0] - entry) * LOT / 2 + (sell - entry) * LOT / 2
        ch = charges(entry, legs[0]) / 2 + charges(entry, sell) / 2 + 20 * 1.18  # one extra order
    else:
        gross = (sell - entry) * LOT
        ch = charges(entry, sell)
    risk = (entry - sl * (1 - SLIP)) * LOT
    return {"slot": ts.strftime("%H:%M"), "date": ts.date(), "kind": kind, "K": K, "entry": round(entry, 1),
            "reason": reason, "gross": gross, "charges": ch, "net": gross - ch, "R": (gross - ch) / risk,
            "margin": sig["margin"], "fut_move": None}


def summarise(df, label):
    w = df[df.net > 0]
    gp, gl = df.net[df.net > 0].sum(), -df.net[df.net < 0].sum()
    return {"set": label, "trades": len(df), "win%": round(100 * len(w) / max(len(df), 1), 1),
            "avg R": round(df.R.mean(), 2), "net Rs": round(df.net.sum()), "charges Rs": round(df.charges.sum()),
            "PF": round(gp / gl, 2) if gl else float("inf"), "worst day Rs": round(df.groupby("date").net.sum().min())}


def main():
    cal = calibrate_iv(HERE / "cron_crude.log")
    iv = float(cal.iv.median())
    print(f"IV calibration: {len(cal)} logged ATM premiums, median IV {iv:.1%} "
          f"(range {cal.iv.min():.1%}-{cal.iv.max():.1%})")
    bars = load_bars()
    # model check against the real premiums in the log (log uses the DEC future; we use JAN)
    chk = []
    for _, r in cal.iterrows():
        chk.append(abs(black76(r.F, r.K, r.dte / 365, iv, r.kind) - r.prem) / r.prem)
    print(f"Black-76 at median IV vs logged real premium: median error {np.median(chk):.1%}")

    sigs = []
    for d in sorted(set(bars.index.date)):
        if d.weekday() >= 5:
            continue
        for s in SLOTS:
            sig = signal_at(bars, datetime.combine(d, s))
            if sig:
                sigs.append(sig)
    print(f"{len(set(bars.index.date))} sessions {min(bars.index.date)}..{max(bars.index.date)}, {len(sigs)} signals\n")

    # direction hit-rate: future after 60 min and at session end
    rows = []
    for sg in sigs:
        ts = sg["ts"]; sgn = 1 if sg["kind"] == "CE" else -1
        later = bars[bars.index >= ts + timedelta(minutes=60)]
        end = bars[(bars.index.date == ts.date())]
        if len(later) and later.index[0].date() == ts.date():
            rows.append({"slot": ts.strftime("%H:%M"), "hit60": sgn * (later["close"].iloc[0] - sg["F"]) > 0,
                         "hitEOD": sgn * (end["close"].iloc[-1] - sg["F"]) > 0, "margin": sg["margin"]})
    dr = pd.DataFrame(rows)
    print("Direction right (future, no PCR):")
    print(dr.groupby("slot")[["hit60", "hitEOD"]].mean().mul(100).round(0).assign(n=dr.groupby("slot").size()).to_string())
    print(f"all: 60 min {dr.hit60.mean():.0%}, session end {dr.hitEOD.mean():.0%}\n")

    results = []
    for mode, label in [("t2", "Exit at T2 or SL (live cards)"), ("t1", "Exit at T1 or SL"),
                        ("half", "Half at T1, SL to cost, rest T2")]:
        for ivx, tag in [(iv, ""), (iv * 0.85, " [IV -15%]"), (iv * 1.15, " [IV +15%]")]:
            df = pd.DataFrame([simulate(bars, s, ivx, mode) for s in sigs])
            results.append(summarise(df, label + tag))
            if mode == "t2" and not tag:
                base = df
    print(pd.DataFrame(results).to_string(index=False))

    print("\nLive rule (T2/SL) by time slot:")
    print(pd.DataFrame([summarise(g, s) for s, g in base.groupby("slot")]).to_string(index=False))
    print("\nBy signal strength (bull-bear point gap):")
    base["gap"] = pd.cut(base.margin, [0, 30, 60, 100], labels=["<=30", "31-60", ">60"])
    print(pd.DataFrame([summarise(g, str(s)) for s, g in base.groupby("gap", observed=True)]).to_string(index=False))
    print("\nExit reasons:", base.reason.value_counts().to_dict())
    print("By month:")
    base["month"] = pd.to_datetime(base.date).dt.strftime("%Y-%m")
    print(pd.DataFrame([summarise(g, s) for s, g in base.groupby("month")]).to_string(index=False))
    base.to_csv(HERE / "crude_bt_trades.csv", index=False)


if __name__ == "__main__":
    main()
