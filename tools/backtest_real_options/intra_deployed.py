"""Exact deployed rules (25-Dec-2026): 4% move in the trade's direction, T2 = max(4.7R, 48%), 10:20 and 10:50 scans."""
import intra_real as I
P = I.load(); f = lambda p: p["m"] <= 95 and (p["pct"] if p["side"] == "CE" else -p["pct"]) >= 4
I.stat("old live rules", I.run(P)); I.stat("deployed rules", I.run(P, f, tgt=2)); I.stat("deployed, 1% per fill", I.run(P, f, tgt=2, slip=.01))
from collections import Counter
n = Counter(p["day"] for p in P if f(p)); days = len({p["day"] for p in P}); print("days with a trade", len(n), "of", days, "days that had any old trade")
