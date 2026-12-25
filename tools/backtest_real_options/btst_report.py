"""BTST results on real option prices: live rules, by year, by nights held and by days left to expiry."""
import sys
from pathlib import Path
import numpy as np, pandas as pd
import fy, btst_real as T
R, S = T.R, T.S
ACC = 500000.0

def sl_of(r):
    b = r.px * abs(r.delta) * .15 + ((r.iv / .2) * r.px * .08 if r.iv > .2 else 0) + abs(r.theta) * 2.5 + abs(r.vega) * 7.5
    return round(r.px - max(r.px * .12, min(b, r.px * .15)), 2)

def size(r, sl):
    n = R.btst_lots(r.px, r.lot, ACC, r.px - sl)
    if n <= 0: return 0
    if r.iv * 100 > 40 and n > 1: n = max(1, n // 2)
    return 1 if r.lot >= 2500 else min(n, 2) if r.lot >= 1500 else n

def managed(path, entry, sl, t1, t2):
    """NIFTY slot, next day 09:15-11:00: gap through the stop fills at the open; half at T1 then breakeven, rest at T2, else 11:00."""
    o0 = path[0][1]
    if o0 <= sl or o0 >= t2: return o0
    half, stop, last = False, sl, o0
    for _, o, h, l, c in path:
        last = c
        if l <= stop: return (t1 + stop) / 2 if half else min(stop, o)
        if not half and h >= t1: half, stop = True, entry
        if half and h >= t2: return (t1 + t2) / 2
    return (t1 + last) / 2 if half else last

def trades(df, stock=True, slip=.005, exit_="open", top=4):
    out = []
    for r in df.itertuples():
        if r.lot <= 0 or abs(r.theta) / r.px > .15 or r.vol < 300 * r.lot: continue
        if stock:
            big = r.lot >= 1500 and r.score >= 85; fl = (2.5 if big else 4.) if r.dte <= 3 else (3.5 if big else 5.)
            if r.px < fl or not r.rv == r.rv or r.rv > R.MAX_REALIZED_VOL_PCT: continue
        sl = sl_of(r); n = size(r, sl)
        if n <= 0: continue
        if stock: x = r.open if exit_ == "open" else r.v5 if exit_ == "v5" else r.path[-1][4]
        else: x = managed(r.path, r.px, sl, *R.btst_targets(r.px, sl)) if exit_ == "managed" else r.open
        q = n * r.lot; b, s = r.px * (1 + slip), x * (1 - slip)
        out.append((r.day, r.nxt, r.sym, r.side, r.c, r.dte, r.hold, r.wd, r.score, abs(r.pct), r.px, x, q, (s - b) * q - S.charges(b, s, q), (x / r.px - 1) * 100))
    d = pd.DataFrame(out, columns="day nxt sym side c dte hold wd score a px exit qty net ret".split())
    if stock and len(d): d = d.sort_values(["day", "score", "a"], ascending=[1, 0, 0]).groupby("day").head(top)
    return d

def st(d):
    if not len(d): return "   0 trades"
    w, l = d.net[d.net > 0].sum(), -d.net[d.net <= 0].sum()
    return f"{len(d):4d} trades {100*(d.net>0).mean():3.0f}% win {d.net.sum():+10,.0f} PF {w/l if l else 99:.2f}  avg move {d.ret.mean():+.1f}% median {d.ret.median():+.1f}%"

def luck(d):
    v = d.groupby("day").net.sum().values; g = np.random.default_rng(1); b = [g.choice(v, len(v)).sum() for _ in range(3000)]
    return f"95% range by luck {np.percentile(b,2.5):+,.0f} to {np.percentile(b,97.5):+,.0f}"

def show(name, d):
    print(f"\n### {name}\n  all        {st(d)}\n             {luck(d)}; without best 5 trades {d.net.sum()-d.net.nlargest(5).sum():+,.0f}")
    for y in range(2021, 2027): print("  ", y, "     ", st(d[d.day.str[:4] == str(y)]))
    for n, m in (("1 night", d.hold == 1), ("weekend (3)", d.hold == 3), ("2 nights", d.hold == 2), ("4+ nights", d.hold >= 4)): print(f"   {n:12}", st(d[m]))
    for n, m in (("3-5 days left", d.dte <= 5), ("6-10", d.dte.between(6, 10)), ("11-20", d.dte.between(11, 20)), ("21+", d.dte > 20)): print(f"   {n:13}", st(d[m]))
    print("   long hold (2+ nights) with <= 7 days left", st(d[(d.hold >= 2) & (d.dte <= 7)]))

if __name__ == "__main__":
    k = sys.argv[1]; df = pd.read_pickle(fy.OUT / f"btst_picks_{k}.pkl"); stock = k != "NIFTY"; ex = "open" if stock else "managed"
    live = trades(df, stock, exit_=ex); live.to_csv(fy.OUT / f"trades_btst_{k}.csv", index=False)
    show(k + " live rules, 0.5% slippage", live)
    for n, a in (("0% slippage", dict(slip=0)), ("1% slippage", dict(slip=.01)), ("2% slippage", dict(slip=.02))): print(f"  {n:22}", st(trades(df, stock, exit_=ex, **a)))
    for n, e in ((("first-5-min avg exit", "v5"), ("held to 11:00", "last")) if stock else (("sold at the open", "open"),)): print(f"  {n:22}", st(trades(df, stock, exit_=e)))
    for s in ("CE", "PE"):
        if (live.side == s).any() and not stock: print("  ", s, st(live[live.side == s]))
