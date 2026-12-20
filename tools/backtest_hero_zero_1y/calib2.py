from datetime import date
from sim_hz import *
vix = load_min("INDIA_VIX")
D = {"NIFTY": to_days(load_min("NIFTY_50"), vix), "SENSEX": to_days(load_min("SENSEX"), vix)}
def impl(day, m, S, K, o, p):
    lo, hi = 0.01, 5
    for _ in range(60):
        s = (lo + hi) / 2
        if opt_price(day.c, m, S, K, s, o) > p: hi = s
        else: lo = s
    return s
pts = [("NIFTY", date(2026,12,15), "14:30", 25943.55, 25950, "PE", 20.4), ("NIFTY", date(2026,12,15), "14:55", 25927.5, 25950, "PE", 24.75),
       ("SENSEX", date(2026,12,17), "14:00", 83428.64, 83700, "CE", 10.55), ("SENSEX", date(2026,12,17), "14:30", 83622.62, 83800, "CE", 12.05),
       ("SENSEX", date(2026,12,17), "14:57", 83503.29, 83600, "CE", 12.8)]
rat = []
for ix, d, t, S, K, o, p in pts:
    day = D[ix][d]; m = m_of(t) - 1   # quote taken just after the bar closed
    iv = impl(day, m, S, K, o, p); rat.append(iv * 100 / day.vix[m])
    print(ix, d, t, f"IV {iv*100:.1f}% VIX {day.vix[m]:.2f} ratio {rat[-1]:.2f}")
print("median ratio", np.median(rat))
for k in (1.0, 1.15, 1.3):
    day = D["NIFTY"][date(2026,12,15)]; sig = k * day.vix[m_of("14:55")] / 100
    p = path_prices(day, 25950, "PE", sig, m_of("14:55"))
    print(f"k={k} NIFTY 25950PE from 14:55: start {p[0][4]:.2f} peak {max(r[2] for r in p):.2f} min {min(r[3] for r in p):.2f} last {p[-1][4]:.2f} settle {settlement(day.c,25950,'PE'):.2f}   real: 24.75 / 56.8 / 13.65 / 30.6")
    day = D["SENSEX"][date(2026,12,17)]; sig = k * day.vix[m_of("14:30")] / 100
    p = path_prices(day, 83800, "CE", sig, m_of("14:30"))
    print(f"k={k} SENSEX 83800CE from 14:30: start {p[0][4]:.2f} peak {max(r[2] for r in p):.2f} min {min(r[3] for r in p):.2f} last {p[-1][4]:.2f}   (real 83700CE: entry 12 peak 12 min 0.55 settle 0.3)")
print("NIFTY expiries", len(expiry_days(set(D['NIFTY']), 1)), "SENSEX expiries", len(expiry_days(set(D['SENSEX']), 3)))
