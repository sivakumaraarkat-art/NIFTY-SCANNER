"""Are strikes near the NIFTY price missing from the saved option data?"""
import numpy as np, hz_real as H
D = H.index_days(); E = [d for d in sorted(D) if H.fy.book(H.U, str(d), False) and len(H.book(d)) > 10]
for m, L, lo, hi in ((314, "14:30", 15, 20), (344, "15:00", 8, 10)):
    miss = tot = days = both = 0; lad = []
    for d in E:
        y = D[d]; s = "CE" if y.c[m] > y.o[0] else "PE"; a = round(y.c[m] / 50) * 50; b = H.book(d)
        ks = [a + 50 * i for i in range(-3, 5)] if s == "CE" else [a - 50 * i for i in range(-3, 5)]
        g = [k for k in ks if (k, s) not in b or b[k, s][6] > m]; miss += len(g); tot += len(ks); days += bool(g)
        both += any(lo <= v[3][m] <= hi for v in b.values() if v[6] <= m)
        lad.append([b[k, s][3][m] if (k, s) in b else np.nan for k in ks[3:7]])
    print(L, f"missing strikes {miss} of {tot}, on {days} of {len(E)} expiries | range available on either side (CE or PE): {both} | median price ATM, +50, +100, +150: {np.nanmedian(lad, 0).round(1)}")
