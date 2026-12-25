"""SENSEX Hero-Zero over 5 years: the rule live since 24-Dec-2026 against the one before it.

New : nearest strike with a Rs8-15 premium; side = place in the day's range, then spot vs open.
Old : scores tied at 99, so side = spot vs open and the busiest strike won. Volume history does not exist;
      the farthest strike still in the band stands in for it, which is the old rule's worst case.

Real SENSEX weekly expiries: Friday from 19-May-2023, Tuesday from Jan-2025, Thursday from Sep-2025.
Before May 2023 there was no liquid weekly SENSEX option: those years use Thursdays and are hypothetical.
Usage: python sensex_5y.py <IV multiple of India VIX>   (premiums are modelled, see sim_hz.py)
"""
import pickle
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import sim_hz as z
from sim_hz import SENSEX_LIVE, expiry_days, load_min, m_of, opt_price, replace, run, stats, to_days

ROOT = Path("D:/NiftyScanner/backtest_data_local")
CACHE = ROOT / "results_hero_zero_1y" / "sensex_hist_days.pkl"
nearest = z.pick


def farthest(day, m, cfg, sigma):
    got = nearest(day, m, cfg, sigma)
    if got is None:
        return None
    side, K, p = got
    step = cfg.step if side == "CE" else -cfg.step
    while True:
        q = opt_price(day.c, m, day.c[m], K + step, sigma, side)
        if q < cfg.band[0]:
            return side, K, p
        K, p = K + step, q


def load():
    D1, E1 = pickle.load(open(ROOT / "results_hero_zero_1y" / "market.pkl", "rb"))
    if CACHE.exists():
        Dh = pickle.load(open(CACHE, "rb"))
    else:
        z.DATA = ROOT / "intraday_hist"
        Dh = to_days(load_min("SENSEX"), load_min("INDIA_VIX"))
        pickle.dump(Dh, open(CACHE, "wb"))
    t = set(Dh)
    thu, fri, tue = (expiry_days(t, w) for w in (3, 4, 1))
    Eh = sorted([d for d in thu if d < date(2023, 5, 15) or d >= date(2025, 9, 1)]
                + [d for d in fri if date(2023, 5, 15) <= d <= date(2025, 1, 3)]
                + [d for d in tue if date(2025, 1, 6) <= d < date(2025, 9, 1)])
    return {**Dh, **D1["SENSEX"]}, Eh + [d for d in E1["SENSEX"] if d not in Dh]


if __name__ == "__main__":
    D, E = load()
    if sys.argv[1] == "prepare":
        print("days", len(D), "expiries", len(E), E[0], E[-1], "days without VIX",
              sum(1 for d in E if not D[d].vix[m_of("14:30")] > 0))
        raise SystemExit
    iv = float(sys.argv[1])
    live = replace(SENSEX_LIVE, iv_mult=iv)
    PERIODS = [("Dec21-Nov22*", date(2021, 12, 1), date(2022, 12, 1)), ("Dec22-Apr23*", date(2022, 12, 1), date(2023, 5, 15)),
               ("May23-Nov23", date(2023, 5, 15), date(2023, 12, 1)), ("Dec23-Nov24", date(2023, 12, 1), date(2024, 12, 1)),
               ("Dec24-Nov25", date(2024, 12, 1), date(2025, 12, 1)), ("Dec25-Dec26", date(2025, 12, 1), date(2027, 1, 1)),
               ("ALL 5y", date(2021, 12, 1), date(2027, 1, 1)), ("REAL May23+", date(2023, 5, 15), date(2027, 1, 1))]
    VARIANTS = [("NEW nearest + trend side", live, nearest),
                ("OLD farthest + vs open", replace(live, side_rule="open"), farthest),
                ("new, no stop", replace(live, sl_frac=1.0), nearest),
                ("new, buy at alert price", replace(live, entry="market"), nearest),
                ("new, 2% slippage", replace(live, slip=0.02), nearest)]
    for name, cfg, rule in VARIANTS:
        z.pick = rule
        df = run(D, E, cfg)
        for label, lo, hi in PERIODS:
            s = stats(df[(df.day >= lo) & (df.day < hi)])
            n = sum(lo <= d < hi for d in E)
            print(f"IV{iv}|{name}|{label}|exp {n}|alerts {s['alerts']}|trades {s['trades']}|net {s['net']}|PF {s['pf']}|win {s['win']}|DD {s['dd']}")
        if name.startswith("NEW"):
            t = df[df.filled]
            top = t.pnl.sort_values(ascending=False)
            print(f"IV{iv}|exits {t.exit.value_counts().to_dict()}|best5 {top.head(5).round().tolist()}|worst {top.min():.0f}")
            t.to_csv(ROOT / "results_hero_zero_1y" / f"trades_sensex_5y_iv{iv}.csv", index=False)
