"""Checks on hz_real.py: missing days, agreement with live alerts, luck range, model versus real prices."""
import glob, json, sys
import numpy as np, pandas as pd
import fy, hz_real as H
from dataclasses import replace
z = H.z; import sim_hz
model_pick, model_path = sim_hz.pick, sim_hz.path_prices
D = H.index_days(); ex = sorted({e for y in range(2021, 2027) for h in (("01-01","06-30"),("07-01","12-31")) for e in (fy.expiries(H.U, f"{y}-{h[0]}", min(f"{y}-{h[1]}","2026-12-24"), False) or []) if e >= "2021-12-01"})
from datetime import date
miss = []
for e in ex:
    d = date.fromisoformat(e); b = fy.book(H.U, e, False)
    if d not in D: miss.append((e, "no index day")); continue
    if not b: miss.append((e, "no book")); continue
    if len(H.book(d)) <= 10: miss.append((e, f"{len(b.get('options',[]))} listed, {len(H.book(d))} with candles"))
print("missing", len(miss), miss)
E = [d for d in sorted(D) if fy.book(H.U, str(d), False) and len(H.book(d)) > 10]
L = replace(z.NIFTY_LIVE, sl_frac=1.0)
z.path_prices, z.pick = H.path, H.pick_live
real = z.run(D, E, L); stop = z.run(D, E, z.NIFTY_LIVE)
z.path_prices, z.pick = model_path, model_pick; mod = z.run(D, E, L)
print("same expiries, estimated prices:", z.stats(mod), "\nreal prices:", z.stats(real))
z.path_prices = H.path; z.pick = lambda day, m, cfg, s: (lambda x: x and (x[1:2] and None))(None)
rng = np.random.default_rng(1)
for n, df in (("no stop (live)", real), ("50% stop", stop)):
    by = df[df.filled].groupby("day").pnl.sum().values; b = [rng.choice(by, len(by)).sum() for _ in range(4000)]
    print(f"{n}: days {len(by)} total {by.sum():+,.0f}, 95% range by luck {np.percentile(b,2.5):+,.0f} to {np.percentile(b,97.5):+,.0f}; best 3 days {np.sort(by)[-3:].round()}")
f = real[real.filled]; print("exits", f.exit.value_counts().to_dict(), "| not filled", int((~real.filled).sum()), "| by side", f.groupby("side").pnl.agg(["count","sum"]).round().to_dict())
j = real.merge(stop, on=["day","scan","side","K"], suffixes=("","_s")); dd = (j.pnl - j.pnl_s).groupby(j.day).sum().values; b=[rng.choice(dd,len(dd)).sum() for _ in range(4000)]
print(f"no stop minus stop {dd.sum():+,.0f}, 95% range {np.percentile(b,2.5):+,.0f} to {np.percentile(b,97.5):+,.0f}")
r = real[real.day.astype(str) >= "2026-12-14"]; print(r[["day","scan","side","K","ltp","filled","fill","exit","pnl"]].to_string())
