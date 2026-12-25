"""Real BTST batches against Fyers: is the live entry price inside the 15:00-15:03 candles, and does the test pick the same contracts?"""
import glob, json, pandas as pd, fy, btst_download as B
T = {k: pd.read_csv(fy.OUT / f"trades_btst_{k}.csv") for k in ("NIFTY", "CE") if (fy.OUT / f"trades_btst_{k}.csv").exists()}
nx = {"20261214":"2026-12-15","20261215":"2026-12-16","20261216":"2026-12-17","20261217":"2026-12-18","20261218":"2026-12-21","20261221":"2026-12-22","20261222":"2026-12-23","20261223":"2026-12-24","20261224":None}
for f in sorted(glob.glob(str(fy.OUT / "live_btst" / "*.json"))):
    d = f[-13:-5]; day = f"{d[:4]}-{d[4:6]}-{d[6:]}"
    for c in json.load(open(f))["selected_candidates"]:
        s = c.get("option_symbol") or c.get("tradingsymbol"); e = float(c.get("entry_price") or c.get("ltp") or 0); n = nx[d]
        b = fy.bars("NSE:" + s, day, n or day, live=not s.startswith("NIFTY26D15") and not s.startswith("NIFTY26D22")) or []
        t = {str(pd.Timestamp(x[0], unit="s", tz="Asia/Kolkata"))[:16]: x for x in b}; w = [t[k] for k in (f"{day} 15:0{i}" for i in range(4)) if k in t]
        o = next((t[k][1] for k in sorted(t) if n and k.startswith(n)), None); hit = [k for k, z in T.items() if ((z.day == day) & (z.c == "NSE:" + s)).any()]
        print(day, s, "live", e, "| Fyers", (min(x[3] for x in w), max(x[2] for x in w)) if w else None, "IN" if w and min(x[3] for x in w) <= e <= max(x[2] for x in w) else "out", "| next open", o, "| test picked it" if hit else "")
