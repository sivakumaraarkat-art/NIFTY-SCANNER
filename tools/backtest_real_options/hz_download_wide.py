"""Extra strikes so that every scan time from 13:00 to 15:15 can be tested (adds to hz_download.py)."""
import re, time
from concurrent.futures import ThreadPoolExecutor
import fy, hz_real as H
D = H.index_days(); E = [d for d in sorted(D) if fy.book(H.U, str(d), False)]; jobs = []
for d in E:
    ks = {}
    for s in fy.book(H.U, str(d), False).get("options", []):
        m = re.search(r"(\d{5})(CE|PE)$", s)
        if m: ks[int(m[1]), m[2]] = s
    c = D[d].c[225:361]; lo, hi = round(c.min() / 50) * 50, round(c.max() / 50) * 50
    for w in [(k, "CE") for k in range(lo - 100, hi + 501, 50)] + [(k, "PE") for k in range(lo - 500, hi + 101, 50)]:
        if w in ks and fy.cached(f"1|{ks[w]}|{d}|{d}") is None: jobs.append((ks[w], str(d)))
print(len(E), "expiries,", len(jobs), "contracts to fetch", flush=True); fy.client(); t = time.time(); bad = 0
def one(j):
    try: fy.bars(j[0], j[1], j[1]); return 0
    except Exception: return 1
with ThreadPoolExecutor(6) as ex:
    for i, b in enumerate(ex.map(one, jobs), 1):
        bad += b
        if i % 1000 == 0 or i == len(jobs): print(i, round(time.time() - t), "s failed", bad, flush=True)
