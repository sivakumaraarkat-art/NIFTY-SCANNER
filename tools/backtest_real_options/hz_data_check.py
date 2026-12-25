"""Data quality for the NIFTY Hero-Zero test: index minutes Zerodha vs Fyers, gaps in the traded options, missing expiries."""
from datetime import date, timedelta
import glob, re, numpy as np, pandas as pd, fy, hz_real as H
z = H.z; D = H.index_days(); U = H.U
ex = sorted({e for y in range(2021, 2027) for h in (("01-01","06-30"),("07-01","12-31")) for e in (fy.expiries(U, f"{y}-{h[0]}", min(f"{y}-{h[1]}","2026-12-24"), False) or []) if e >= "2021-12-01"})
FI = {}; a = date(2021, 12, 1)
while a <= date(2026, 12, 24):
    b = min(a + timedelta(days=89), date(2026, 12, 24))
    for x in fy.bars(U, str(a), str(b), live=True) or []:
        t = pd.Timestamp(x[0], unit="s", tz="Asia/Kolkata"); m = t.hour * 60 + t.minute - 555
        if 0 <= m < 375: FI.setdefault(str(t.date()), {})[m] = x[1:5]
    a = b + timedelta(days=1)
raw = {}
for d in ("intraday_hist", "intraday_1y"):
    for p in glob.glob(str(fy.DATA / d / "minute" / "NIFTY_50_*.csv.gz")):
        for t in pd.read_csv(p, usecols=["date"]).date.str[:16].str.replace("T", " "): raw.setdefault(t[:10], set()).add(t[11:])
print("Fyers index days", len(FI)); short = []; diff = []; flip = []
for e in ex:
    k = {t for t in raw.get(e, ()) if "09:15" <= t < "15:30"}; f = FI.get(e, {})
    if len(k) < 375 or len(f) < 375: short.append((e, len(k), len(f)))
    d = D.get(date.fromisoformat(e))
    if d is None or not f or len(k) < 300: continue
    for m in (314, 339):
        if m in f:
            diff.append(abs(d.c[m] - f[m][3])); 
            if (d.c[m] > d.o[0]) != (f[m][3] > f[min(f)][0]): flip.append((e, m, round(d.c[m]-d.o[0],1), round(f[m][3]-f[min(f)][0],1)))
print("expiries", len(ex), "| short/missing index (date, Zerodha, Fyers minutes):", short)
print(f"index difference at scan times: median {np.median(diff):.2f}, max {max(diff):.2f} points, over 5 pts: {sum(x>5 for x in diff)} of {len(diff)}; day direction differs: {flip}")
T = pd.read_csv(fy.OUT / "trades_hz_nifty_real.csv"); T = T[T.filled.astype(str) == "True"]; bad = []; yr = {}
for r in T.itertuples():
    v = [s for s in fy.book(U, r.day, False)["options"] if (lambda q: q and (int(q[1]), q[2]) == (r.K, r.side))(re.search(r"(\d{5})(CE|PE)$", s))]
    assert len(v) == 1, (r.day, r.K, v)
    b = [x for s in v[:1] for x in fy.bars(s, r.day, r.day, False)]
    ms = {((x[0] + 19800) % 86400) // 60 - 555 for x in b}; g = [m for m in range(314, 375) if m not in ms]; yr.setdefault(r.day[:4], []).append(len(g))
    if g: bad.append((r.day, r.K, r.side, len(g)))
print("traded options:", len(T), "| with any missing minute 14:29-15:29:", len(bad), bad[:12]); print("by year (trades, missing minutes)", {y: (len(g), sum(g)) for y, g in yr.items()})
o = fy.book(U, "2023-09-28", False)["options"]; ks = [s for s in o if re.search(r"(19[3-9]00|19550)(CE|PE)$", s)][:6]
for s in ks[:4]:
    for a, b in (("2023-09-28", "2023-09-28"), ("2023-09-25", "2023-09-29")): print("28-Sep-2023", s, a, len(fy.bars(s, a, b) or []))

from collections import Counter
print("days in the 25-29 Sep 2023 reply:", Counter(str(pd.Timestamp(x[0], unit="s", tz="Asia/Kolkata").date()) for x in fy.bars(ks[0], "2023-09-25", "2023-09-29", False)))
