import pickle
from sim_hz import *
D, E = pickle.load(open("market.pkl", "rb"))
rng = np.random.default_rng(7)
res = {}
for name, cfg in [("live -50%", NIFTY_LIVE), ("stop -40%", replace(NIFTY_LIVE, sl_frac=0.4)), ("no stop", replace(NIFTY_LIVE, sl_frac=1.0))]:
    for k in (0.85, 1.0, 1.15):
        df = run(D["NIFTY"], E["NIFTY"], replace(cfg, iv_mult=1.25 * k)); t = df[df.filled].copy()
        s = stats(df)
        if k == 1.0:
            res[name] = t
            t["mon"] = pd.to_datetime(t.day).dt.to_period("M")
            mon = t.groupby("mon").pnl.sum().round()
            boot = [rng.choice(t.pnl.values, len(t)).sum() for _ in range(5000)]
            print(f"{name:10} iv1.25 {s}  worst {t.pnl.min():.0f}  months+ {int((mon>0).sum())}/{len(mon)}  P(net<0) {np.mean(np.array(boot)<0):.2f}  exits {t.exit.value_counts().to_dict()}")
            print("           months", mon.to_dict())
        else:
            print(f"{name:10} iv{1.25*k:.2f} net {s['net']} pf {s['pf']} dd {s['dd']}")
a, b = res["live -50%"], res["no stop"]
m = a.merge(b, on=["day", "scan"], suffixes=("_live", "_ns"))
d = m[m.exit_live == "SL"]
print("live stop-outs:", len(d), "| under no-stop these ended:", d.exit_ns.value_counts().to_dict(), "| pnl live", round(d.pnl_live.sum()), "-> no-stop", round(d.pnl_ns.sum()))
