"""Replay the logged intraday paper trades (intraday_trade_state.json) on real 1-minute option prices.
python intra_old_alerts.py state.json      (Fyers login needed the first time; then cached)
Buy = first trade in the minute after the alert (waits up to 3), stop before target in one minute, out at 15:25, 0.5% worse price per fill, charges included."""
import json, sys
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import fy
sys.path.insert(0, "../..")
from src.scanners.strategy_rules import option_round_trip_charges as charges

def get(t):
    s = "NSE:" + t["option_symbol"]; d = pd.Timestamp(t["signal_time"]).date().isoformat()
    try: b = fy.bars(s, d, d, live="26DEC" in s or "27JAN" in s)
    except Exception as e: return "ERR " + str(e)[:80]
    return [[int((v[0] + 19800) % 86400 // 60), *v[1:6]] for v in b] or "no candles"

def replay(t, sl=None, tg=None, tstop=0, slip=.005, wait=1):
    b = t["bars"]; ts = pd.Timestamp(t["signal_time"]); m0 = ts.hour * 60 + ts.minute + wait
    i = next((k for k, x in enumerate(b) if x[0] >= m0), None)
    if i is None or b[i][0] > m0 + 3 or m0 >= 925: return None
    e = b[i][1]; s = e * (1 - (sl or 1 - t["stop_loss"] / t["entry_price"])); g = e * (1 + (tg or t["t1"] / t["entry_price"] - 1)); out = None; done = not tstop
    for x in b[i:]:
        if x[0] >= 925: out = x[1], "EOD"; break
        if x[3] <= s: out = min(s, x[1]), "SL"; break
        if x[2] >= g: out = g, "TGT"; break
        if not done and x[0] >= m0 + tstop:
            done = True
            if x[4] < e * 1.03: out = x[4], "TIME"; break
    out = out or (b[-1][4], "EOD"); q = t["lots"] * t["lot_size"]; bu, se = e * (1 + slip), out[0] * (1 - slip)
    return dict(day=t["trade_date"], net=(se - bu) * q - charges(bu, se, q), why=out[1], e=e, gross=(out[0] - e) * q)

def line(n, R):
    R = [r for r in R if r]; v = pd.Series([r["net"] for r in R]); w, l = v[v > 0].sum(), -v[v < 0].sum(); d = v.groupby([r["day"] for r in R]).sum()
    print(f"{n:38} n {len(v):4} win {(v>0).mean()*100:4.0f}% net {v.sum():+10,.0f} no-cost {sum(r['gross'] for r in R):+10,.0f} PF {w/l if l else 9:.2f} green days {(d>0).sum()}/{len(d)} best day {d.max():+,.0f} without 3 best days {d.sort_values()[:-3].sum():+,.0f}")

if __name__ == "__main__":
    T = list(json.load(open(sys.argv[1]))["trades"].values())
    with ThreadPoolExecutor(6) as ex:
        for t, b in zip(T, ex.map(get, T)): t["bars"] = b
    print("no prices", pd.Series([t["bars"] for t in T if isinstance(t["bars"], str)]).value_counts().to_dict())
    T = [t for t in T if not isinstance(t["bars"], str)]
    A = [t for t in T if t["trade_date"] < "20261115"]; B = [t for t in T if "20261115" <= t["trade_date"] < "20261126"]; C = [t for t in T if t["trade_date"] >= "20261126"]
    for n, P in (("15Oct-14Nov", A), ("16-25Nov", B), ("26Nov-24Dec", C)):
        print("---", n); L = [t for t in P if t.get("close_price")]
        line("LOG as written", [dict(day=t["trade_date"], gross=(t["close_price"] - t["entry_price"]) * t["lots"] * t["lot_size"], net=(t["close_price"] - t["entry_price"]) * t["lots"] * t["lot_size"] - charges(t["entry_price"], t["close_price"], t["lots"] * t["lot_size"])) for t in L])
        line("REAL, logged stop and T1", [replay(t) for t in P]); line("REAL, logged stop and T2", [replay(t, tg=t["t2"] / t["entry_price"] - 1) for t in P])
        line("REAL, old plan: stop 20% target 8%", [replay(t, .20, .08) for t in P]); line("REAL, stop 20% target 15%", [replay(t, .20, .15) for t in P])
        line("REAL, today's exits 13.5/64%/90m", [replay(t, .135, .634, 90) for t in P])
    print("--- entry price: logged vs first real trade after the alert (median %)", round(pd.Series([(r["e"] / t["entry_price"] - 1) * 100 for t in A for r in [replay(t)] if r]).median(), 2))
    print("--- all days, stop 20% target 8%, by alert time")
    for a, b in ((9, 10), (10, 11), (11, 12), (12, 13), (13, 16)): line(f"{a}:00-{b}:00", [replay(t, .20, .08) for t in T if a <= pd.Timestamp(t["signal_time"]).hour < b])
    print("--- by day, 15Oct-14Nov: log vs real (logged stop and T1)")
    for d in sorted({t["trade_date"] for t in A}):
        P = [t for t in A if t["trade_date"] == d]; R = [r for r in map(replay, P) if r]
        print(d, len(P), "log", round(sum((t["close_price"] - t["entry_price"]) * t["lots"] * t["lot_size"] for t in P if t.get("close_price"))), "real", len(R), "won", sum(r["net"] > 0 for r in R), round(sum(r["net"] for r in R)))
