"""When does a NIFTY Hero-Zero option peak after the buy? Real prices, live picks (14:29/14:54 closes), no stop."""
import numpy as np, pandas as pd, fy, hz_real as H
T = pd.read_csv(fy.OUT / "trades_hz_nifty_real.csv"); T = T[T.filled.astype(str) == "True"]; from datetime import date
hm = lambda m: f"{(m+555)//60}:{(m+555)%60:02d}"; R = []; V = {}
for r in T.itertuples():
    o, h, l, c = H.book(date.fromisoformat(r.day))[r.K, r.side][:4]; f = int(r.fill_m)
    p = f + 1 + int(np.argmax(h[f + 1:375])) if f < 374 else f
    R.append((r.day, r.scan, p, h[p] / r.fill, f))
    for m in range(330, 375):
        if m > f: V.setdefault((r.scan, m), []).append(c[m] / r.fill)
R = pd.DataFrame(R, columns="day scan p x f".split()); print("scans", R.scan.value_counts().to_dict())
B = [(314, 330), (330, 345), (345, 350), (350, 355), (355, 360), (360, 365), (365, 370), (370, 375)]
for n, d in (("all", R), ("14:30 buys", R[R.scan < 330]), ("14:55 buys", R[R.scan >= 330]), ("peak 2x+", R[R.x >= 2]), ("peak 3x+", R[R.x >= 3]), ("2021-24", R[R.day < "2025"]), ("2025-26", R[R.day >= "2025"])):
    print(f"{n:11} n={len(d)} median peak time {hm(int(d.p.median()))}, median peak {d.x.median():.2f}x |", " ".join(f"{hm(a)}-{hm(b-1)} {100*((d.p>=a)&(d.p<b)).mean():.0f}%" for a, b in B))
print("reached 2x", f"{(R.x>=2).mean():.0%}", "3x", f"{(R.x>=3).mean():.0%}", "5x", f"{(R.x>=5).mean():.0%}")
print("average price vs buy price (all trades held)"); 
for m in (344, 349, 354, 358, 360, 362, 364, 365, 367, 369, 371, 373, 374): x = V[314, m] + V[339, m]; print(hm(m), f"{np.mean(x):.2f}x", end="  ")
