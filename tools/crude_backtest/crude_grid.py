"""Crude improvement grid (20-Dec-2026). Same data and option model as crude_backtest.py.

Variants tested:
- slots: which runs give a trade
- direction: follow or fade the signal
- filter: minimum bull/bear point gap
- stop / target sizes (% of premium)
- breakeven move after +X%
- time exit

Selection is on TRAIN (1 Oct - 10 Nov); the best few are then shown on TEST (11 Nov - 18 Dec).
"""
import itertools, sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crude_backtest as cb

HERE = Path(__file__).resolve().parent
TRAIN_END = date(2026, 11, 10)
START = date(2026, 10, 1)          # Sep is thin (JAN contract barely traded)

_v_cdf = np.vectorize(cb.n_cdf)


def b76_vec(F, K, T, sigma, kind):
    from math import erf
    cdf = np.vectorize(lambda x: 0.5 * (1 + erf(x / 2 ** 0.5)))
    class norm:
        pass
    norm.cdf = staticmethod(cdf)
    T = np.maximum(T, 1e-5)
    d1 = (np.log(F / K) + 0.5 * sigma ** 2 * T) / (sigma * np.sqrt(T))
    d2 = d1 - sigma * np.sqrt(T)
    if kind == "CE":
        return F * norm.cdf(d1) - K * norm.cdf(d2)
    return K * norm.cdf(-d2) - F * norm.cdf(-d1)


def paths(bars, sigs, iv):
    """Per signal and per side: minute arrays of option low / high / close (session end 23:29)."""
    out = []
    for s in sigs:
        ts = s["ts"]
        exp = cb.next_expiry(ts.date())
        K = round(s["F"] / 50) * 50
        seg = bars[(bars.index > ts) & (bars.index <= datetime.combine(ts.date(), cb.SESSION_END))]
        if not len(seg):
            continue
        T = np.array([cb.year_frac(t, exp) for t in seg.index])
        T0 = cb.year_frac(ts, exp)
        rec = {"sig": s, "times": seg.index.to_numpy(), "K": K}
        for kind in ("CE", "PE"):
            lo_f, hi_f = (seg["low"].to_numpy(), seg["high"].to_numpy()) if kind == "CE" else \
                         (seg["high"].to_numpy(), seg["low"].to_numpy())
            rec[kind] = {"p0": cb.black76(s["F"], K, T0, iv, kind),
                         "lo": b76_vec(lo_f, K, T, iv, kind), "hi": b76_vec(hi_f, K, T, iv, kind),
                         "cl": b76_vec(seg["close"].to_numpy(), K, T, iv, kind)}
        out.append(rec)
    return out


def trade(rec, kind, stop, target, be, tex):
    """Returns net Rs for one lot. stop/target/be as fractions; target None = none; tex = time exit."""
    o = rec[kind]; p0 = o["p0"]
    times = rec["times"]
    lim = np.searchsorted(times, np.datetime64(datetime.combine(pd.Timestamp(times[0]).date(), tex)), side="right")
    lim = max(1, min(lim, len(times)))
    lo, hi, cl = o["lo"][:lim], o["hi"][:lim], o["cl"][:lim]
    sl = p0 * (1 - stop)
    tg = p0 * (1 + target) if target else np.inf
    exit_px = cl[-1]
    moved = False
    for i in range(lim):
        if lo[i] <= sl:
            exit_px = sl
            break
        if hi[i] >= tg:
            exit_px = tg
            break
        if be and not moved and hi[i] >= p0 * (1 + be):
            sl, moved = p0, True
    entry, sell = p0 * (1 + cb.SLIP), exit_px * (1 - cb.SLIP)
    return (sell - entry) * cb.LOT - cb.charges(entry, sell)


def stats(x):
    x = np.asarray(x)
    if not len(x):
        return dict(n=0, net=0, pf=0, win=0)
    gp, gl = x[x > 0].sum(), -x[x < 0].sum()
    return dict(n=len(x), net=round(x.sum()), pf=round(gp / gl, 2) if gl else 99, win=round(100 * (x > 0).mean()))


def main():
    cal = cb.calibrate_iv(HERE / "cron_crude.log")
    iv = float(cal.iv.median())
    bars = cb.load_bars()
    sigs = [s for d in sorted(set(bars.index.date)) if d.weekday() < 5 and d >= START
            for slot in cb.SLOTS for s in [cb.signal_at(bars, datetime.combine(d, slot))] if s]
    recs = paths(bars, sigs, iv)
    print(f"{len(recs)} signals {START}..; IV {iv:.1%}")

    slot_sets = {"all4": {"10:00", "17:30", "19:30", "21:00"}, "1730+1930": {"17:30", "19:30"},
                 "1730": {"17:30"}, "1930": {"19:30"}, "10+21": {"10:00", "21:00"}}
    grid = itertools.product(slot_sets.items(), ["follow", "fade"], [0, 40, 60],
                             [0.12, 0.18, 0.25, 0.35], [0.25, 0.35, 0.50, None], [None, 0.15, 0.25],
                             [time(21, 0), time(22, 0), time(23, 29)])
    rows = []
    for (sname, sset), mode, gap, stop, target, be, tex in grid:
        tr, te = [], []
        for r in recs:
            s = r["sig"]
            if s["ts"].strftime("%H:%M") not in sset or s["margin"] <= gap:
                continue
            if tex <= s["ts"].time():
                continue
            kind = s["kind"] if mode == "follow" else ("PE" if s["kind"] == "CE" else "CE")
            pnl = trade(r, kind, stop, target, be, tex)
            (tr if s["ts"].date() <= TRAIN_END else te).append(pnl)
        a, b = stats(tr), stats(te)
        rows.append({"slots": sname, "dir": mode, "gap>": gap, "stop": stop, "target": target, "BE at": be,
                     "exit by": tex.strftime("%H:%M"), "train n": a["n"], "train net": a["net"], "train PF": a["pf"],
                     "test n": b["n"], "test net": b["net"], "test PF": b["pf"], "test win%": b["win"]})
    df = pd.DataFrame(rows)
    df.to_csv(HERE / "crude_grid.csv", index=False)
    print(f"{len(df)} variants")

    live = df[(df.slots == "all4") & (df.dir == "follow") & (df["gap>"] == 0) & (df.stop == 0.18) &
              (df.target == 0.5) & df["BE at"].isna() & (df["exit by"] == "23:29")]
    print("\nCURRENT RULES (all 4 slots):\n", live.to_string(index=False))
    now = df[(df.slots == "1730+1930") & (df.dir == "follow") & (df["gap>"] == 0) & (df.stop == 0.18) &
             (df.target == 0.5) & df["BE at"].isna() & (df["exit by"] == "23:29")]
    print("\nDEPLOYED TODAY (17:30 + 19:30 only):\n", now.to_string(index=False))

    ok = df[(df["train n"] >= 25)]
    top = ok.sort_values("train PF", ascending=False).head(15)
    print("\nTOP 15 BY TRAIN PF -> how they did on TEST:\n", top.to_string(index=False))
    both = ok[(ok["train PF"] > 1.2) & (ok["test PF"] > 1.2) & (ok["test n"] >= 20)]
    print(f"\n{len(both)} of {len(ok)} variants have PF > 1.2 in BOTH halves")
    print("Share of variants by direction with PF>1.2 in both halves:")
    print(both.groupby("dir").size().to_string())
    print("\nBest robust (min of train/test PF):")
    ok = ok.assign(minPF=ok[["train PF", "test PF"]].min(axis=1))
    print(ok[ok["test n"] >= 20].sort_values("minPF", ascending=False).head(15).to_string(index=False))
    # how each single choice shifts results (median test PF across the rest)
    for col in ["slots", "dir", "gap>", "stop", "target", "BE at", "exit by"]:
        g = ok.groupby(col, dropna=False)[["train PF", "test PF"]].median().round(2)
        print(f"\nmedian PF by {col}:\n{g.to_string()}")


if __name__ == "__main__":
    main()
