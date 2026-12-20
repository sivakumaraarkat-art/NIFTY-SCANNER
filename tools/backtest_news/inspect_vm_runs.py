import json, sys, glob, os
from collections import Counter
files = sorted(glob.glob("logs/news_scan_twitter_*.json"))
print("files", len(files), "first", os.path.basename(files[0]), "last", os.path.basename(files[-1]))
pick = sys.argv[1] if len(sys.argv) > 1 else None
f = [x for x in files if pick and pick in x] or [files[-1]]
r = json.load(open(f[-1]))
print(os.path.basename(f[-1]), "hours", r["hours_scanned"], "status", r["scan_status"], "symbols", r["symbols_found"])
for u, s in r["feed_status"].items():
    print(("OK  " if s.get("ok") else "FAIL"), s.get("status", ""), s.get("fetched"), s.get("dated"), (s.get("error") or "")[:60], "|", u[:90])
print()
for sym, d in sorted(r["data"].items(), key=lambda kv: -abs(kv[1]["avg_score"] - 50)):
    print(f"{sym:12} {d['sentiment']:8} {d['avg_score']:5} n{d['article_count']:<3} {d['confidence_badge']:11} age {d['directional_age_hours']:5}h | {d['directional_headline'][:120]}")
# feed failure stats across all runs
fails = Counter(); runs = 0
for x in files:
    try:
        rr = json.load(open(x))
    except Exception:
        continue
    runs += 1
    for u, s in rr["feed_status"].items():
        if not s.get("ok"):
            fails[u] += 1
print("\nfeed failures across", runs, "runs:")
for u, n in fails.most_common():
    print(n, u[:100])
