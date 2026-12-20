"""Calibrate the overnight time decay of BTST options against real Kite option candles.

    python btst_calibrate.py <dir with btst scan/batch json> <1y_data_dir> <out_json>

For every option contract the live BTST scanner resolved (scan pools + alert batches) that Kite still
lists: real option price at 15:00 (close of the 15:00 bar) and at the next session's 09:15 open, with the
underlying at the same two moments. Time to expiry = in-session time + f x out-of-session time
(f = 1: calendar clock, every hour decays; f = 0: only trading hours decay). For each f the implied vol is
solved from the 15:00 price and the 09:15 price is predicted; f is chosen so the median log error is 0.
Fitted separately for 1-night and weekend/holiday holds. Also reports implied vol / 20-day realised vol.
"""
import glob
import json
import math
import sys
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import sim_intraday as S  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.scanners.options_data_provider import get_kite_client  # noqa: E402

SESSION_H = 6.25            # 09:15-15:30


def fitted_t_days(now: datetime, expiry: date, f: float, trading_days: set) -> float:
    """Days to expiry close: in-session hours + f x out-of-session hours (24h days, 365 basis)."""
    end = datetime.combine(expiry, dtime(15, 30))
    if now >= end:
        return 15.0 / 1440.0
    insess, total = 0.0, (end - now).total_seconds() / 3600.0
    d = now.date()
    while d <= expiry:
        if d in trading_days:
            a = max(now, datetime.combine(d, dtime(9, 15)))
            b = min(end, datetime.combine(d, dtime(15, 30)))
            if b > a:
                insess += (b - a).total_seconds() / 3600.0
        d += timedelta(days=1)
    return max((insess + f * (total - insess)) / 24.0, 15.0 / 1440.0)


def implied_vol(price, spot, strike, t_days, opt):
    lo, hi = 0.01, 3.0
    if price <= float(S.bs(spot, strike, t_days, lo, opt)):
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if float(S.bs(spot, strike, t_days, mid, opt)) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def main():
    src, one_y, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    nd = pd.read_csv(one_y / "day" / "NIFTY_50.csv.gz")
    tdays = sorted(set(pd.to_datetime(nd["date"]).dt.date))
    # extend the session calendar past the data end with weekdays (Dec-25 is a holiday)
    d = tdays[-1] + timedelta(days=1)
    while d <= date(2027, 3, 31):
        if d.weekday() < 5 and d not in (date(2026, 12, 25), date(2027, 1, 26)):
            tdays.append(d)
        d += timedelta(days=1)
    tset = set(tdays)
    nxt = {a: b for a, b in zip(tdays[:-1], tdays[1:])}

    contracts = {}
    for p in sorted(glob.glob(str(src / "btst_options_scan_powerful_sl_*.json")) + glob.glob(str(src / "btst_alert_batch_*.json"))):
        dd = json.loads(Path(p).read_text())
        stamp = Path(p).stem.split("_")[-2] if "scan" in Path(p).stem else Path(p).stem.split("_")[-1]
        day = datetime.strptime(stamp, "%Y%m%d").date()
        hhmm = Path(p).stem.split("_")[-1] if "scan" in Path(p).stem else "150000"
        if not ("1455" <= hhmm[:4] <= "1510"):
            continue                                  # only the 15:00 production scans
        items = []
        for key in ("all_candidates", "selected_candidates", "stocks", "index"):
            v = dd.get(key)
            if isinstance(v, list):
                items += [x for x in v if isinstance(x, dict)]
        for c in items:
            s = c.get("option_symbol")
            if s and day in nxt:
                contracts[(day, s)] = c
    print(f"{len(contracts)} (day, contract) pairs from scan files")

    kite = get_kite_client()
    inst = {}
    for ex in ("NFO", "BFO"):
        for i in kite.instruments(ex):
            inst[i["tradingsymbol"]] = (i["instrument_token"], i["expiry"], ex)
    spot_tok = {i["tradingsymbol"]: i["instrument_token"] for i in kite.instruments("NSE")}
    spot_tok.update({"NIFTY": 256265, "SENSEX": 265})
    day_csv = {}
    u_cache = {}

    rows = []
    for (day, sym), c in sorted(contracts.items()):
        if sym not in inst:
            continue                                  # expired: Kite no longer lists it
        tok, expiry, ex = inst[sym]
        n = nxt[day]
        if n > expiry:
            continue
        und = c.get("symbol")
        try:
            time.sleep(0.35)
            o = kite.historical_data(tok, datetime.combine(day, dtime(14, 55)), datetime.combine(n, dtime(9, 20)), "minute")
            if (day, und) not in u_cache:
                time.sleep(0.35)
                u_cache[(day, und)] = kite.historical_data(spot_tok[und], datetime.combine(day, dtime(14, 55)), datetime.combine(n, dtime(9, 20)), "minute") if und in spot_tok else []
            u = u_cache[(day, und)]
        except Exception as e:  # noqa: BLE001
            print("skip", sym, e)
            continue
        def at(rows_, d_, hh, mm, field):
            for r in rows_:
                ts = r["date"]
                if ts.date() == d_ and ts.hour == hh and ts.minute == mm:
                    return float(r[field])
            return None
        o_in, o_out = at(o, day, 15, 0, "close"), at(o, n, 9, 15, "open")
        u_in, u_out = at(u, day, 15, 0, "close"), at(u, n, 9, 15, "open")
        if not all(x and x > 0 for x in (o_in, o_out, u_in, u_out)):
            continue
        rv = None
        if und not in ("NIFTY", "SENSEX"):
            if und not in day_csv:
                pth = one_y / "day" / f"{S.safe(und)}.csv.gz"
                day_csv[und] = pd.read_csv(pth) if pth.exists() else None
            dfd = day_csv[und]
            if dfd is not None:
                dfd = dfd.assign(d=pd.to_datetime(dfd["date"]).dt.date).set_index("d")["close"].astype(float)
                hist = dfd[dfd.index < day].tail(21)
                if len(hist) >= 21:
                    lr = np.log(hist / hist.shift(1)).dropna()
                    rv = float(lr.std() * math.sqrt(252))
        rows.append(dict(day=str(day), nxt=str(n), gap=(n - day).days, sym=sym, und=und, opt=c.get("option_type", "CE"),
                         strike=float(c.get("strike")), expiry=str(expiry), o_in=o_in, o_out=o_out, u_in=u_in, u_out=u_out, rv=rv,
                         index=und in ("NIFTY", "SENSEX")))
    print(f"{len(rows)} contracts with real 15:00 and next 09:15 option prices")

    def errors(f, sel):
        errs, ivr = [], []
        for r in sel:
            dy, nx, ex = date.fromisoformat(r["day"]), date.fromisoformat(r["nxt"]), date.fromisoformat(r["expiry"])
            t_in = fitted_t_days(datetime.combine(dy, dtime(15, 0, 59)), ex, f, tset)
            t_out = fitted_t_days(datetime.combine(nx, dtime(9, 15)), ex, f, tset)
            iv = implied_vol(r["o_in"], r["u_in"], r["strike"], t_in, r["opt"])
            if not iv:
                continue
            pred = float(S.bs(r["u_out"], r["strike"], t_out, iv, r["opt"]))
            if pred <= 0:
                continue
            errs.append(math.log(r["o_out"] / pred))
            if r["rv"]:
                ivr.append(iv / max(r["rv"], 0.18))
        return np.array(errs), np.array(ivr)

    res = {"n": len(rows), "groups": {}}
    for gname, sel in (("1 night", [r for r in rows if r["gap"] == 1]),
                       ("weekend/holiday", [r for r in rows if r["gap"] > 1]),
                       ("stocks 1 night", [r for r in rows if r["gap"] == 1 and not r["index"]]),
                       ("all", rows)):
        if len(sel) < 5:
            continue
        grid = {}
        for f in np.round(np.arange(0.0, 1.01, 0.05), 2):
            e, ivr = errors(float(f), sel)
            grid[float(f)] = dict(median=float(np.median(e)), mean=float(np.mean(e)), mae=float(np.mean(np.abs(e))),
                                  iv_over_rv=float(np.median(ivr)) if len(ivr) else None, n=len(e))
        best = min(grid, key=lambda f: abs(grid[f]["median"]))
        res["groups"][gname] = dict(n=len(sel), best_f=best, at_best=grid[best], calendar=grid[1.0], trading_hours_only=grid[0.0])
        print(f"{gname:18} n={len(sel):4}  best f={best:.2f}  median err {grid[best]['median']:+.3f}  "
              f"| calendar (f=1) median {grid[1.0]['median']:+.3f}  | f=0 median {grid[0.0]['median']:+.3f}  "
              f"| IV/RV at best {grid[best]['iv_over_rv']}")
    out.write_text(json.dumps(dict(summary=res, rows=rows), indent=1, default=str))


if __name__ == "__main__":
    main()
