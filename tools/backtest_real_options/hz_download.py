"""NIFTY expiry days since Dec-2021: every strike that can be in the Hero-Zero premium band at 14:30 / 14:55."""
import glob, re, sys, time
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import fy

U = "NSE:NIFTY50-INDEX"
fs = [p for d in ("intraday_hist", "intraday_1y") for p in glob.glob(str(fy.DATA / d / "minute" / "NIFTY_50_*.csv.gz"))]
n = pd.concat([pd.read_csv(p, usecols=["date", "close"]) for p in fs]); n["date"] = n.date.str[:16].str.replace("T", " "); n = n.drop_duplicates("date").set_index("date").close
for x in fy.bars(U, "2026-12-22", "2026-12-22", live=True) or []:      # newer than the local index files
    n[str(pd.Timestamp(x[0], unit="s", tz="Asia/Kolkata"))[:16]] = x[4]
fy.bars("NSE:INDIAVIX-INDEX", "2026-12-22", "2026-12-22", live=True)
exp = sorted({e for y in range(2021, 2027) for h in (("01-01", "06-30"), ("07-01", "12-31")) for e in fy.expiries(U, f"{y}-{h[0]}", min(f"{y}-{h[1]}", "2026-12-24"))})
exp = [e for e in exp if e >= "2021-12-01"]; todo = [e for e in exp if f"{e} 14:30" in n.index]
print(len(exp), "expiries,", len(exp) - len(todo), "without local index minutes:", [e for e in exp if e not in todo][:20], flush=True)
if len(sys.argv) > 1: todo = todo[-int(sys.argv[1]):]

def one(e):
    try:
        ks = {}
        for s in fy.book(U, e).get("options", []):
            m = re.search(r"(\d{5})(CE|PE)$", s)
            if m: ks[int(m[1]), m[2]] = s      # quarterly expiries also list 4-digit strikes
        sp = [n.get(f"{e} {t}") for t in ("14:30", "14:55")]; sp = [x for x in sp if x]
        lo, hi = round(min(sp) / 50) * 50, round(max(sp) / 50) * 50
        want = [(k, "CE") for k in range(lo - 100, hi + 401, 50)] + [(k, "PE") for k in range(lo - 400, hi + 101, 50)]
        got = sum(1 for w in want if w in ks and fy.bars(ks[w], e, e))
        return e, f"{got}/{len(want)}"
    except Exception as x: return e, "FAILED " + str(x)[:80]
t = time.time(); bad = []
fy.client()
with ThreadPoolExecutor(6) as ex:
    for i, (e, s) in enumerate(ex.map(one, todo), 1):
        if "FAILED" in s: bad.append((e, s))
        if i % 25 == 0 or i == len(todo): print(i, len(todo), e, s, round(time.time() - t), "s", flush=True)
print("failed:", bad)
