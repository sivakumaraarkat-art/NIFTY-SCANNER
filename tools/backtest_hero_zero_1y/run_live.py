import pickle
from sim_hz import *
vix = load_min("INDIA_VIX")
D = {"NIFTY": to_days(load_min("NIFTY_50"), vix), "SENSEX": to_days(load_min("SENSEX"), vix)}
E = {"NIFTY": expiry_days(set(D["NIFTY"]), 1), "SENSEX": expiry_days(set(D["SENSEX"]), 3)}
pickle.dump((D, E), open("market.pkl", "wb"))
IV = {"NIFTY": 1.25, "SENSEX": 1.6}
for ix, base in (("NIFTY", NIFTY_LIVE), ("SENSEX", SENSEX_LIVE)):
    for k in (0.85, 1.0, 1.15):
        cfg = replace(base, iv_mult=IV[ix] * k)
        df = run(D[ix], E[ix], cfg)
        print(ix, f"iv x{IV[ix]*k:.2f}", stats(df))
        if k == 1.0:
            t = df[df.filled]
            print("   exits", t.exit.value_counts().to_dict(), "| sides", t.side.value_counts().to_dict(), "| unfilled", int((~df.filled).sum()))
            print("   by scan", t.groupby("scan").pnl.agg(["count", "sum"]).round().to_dict())
            print("   avg fill", round(t.fill.mean(), 2), "worst", t.pnl.min(), "best", t.pnl.max())
            t.to_csv(f"trades_live_{ix}.csv", index=False)
