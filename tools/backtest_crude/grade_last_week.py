"""Grade last week's crude signals (cron_crude.log) against Kite minute candles."""
import re, sys
from datetime import datetime, timedelta
sys.path.insert(0, ".")
from src.scanners.options_data_provider import get_kite_client
k = get_kite_client()
txt = open("/home/ubuntu/NiftyScanner/cron_logs/cron_crude.log", encoding="utf-8", errors="replace").read()
sigs = []
for b in txt.split("MCX CRUDE OIL MASTER ANALYZER | ")[1:]:
    ts = datetime.strptime(b.split(" IST")[0], "%d-%b-%Y %I:%M %p")
    bias = re.search(r"Bias:\s+(\w+) \(Conviction: (\d+)", b)
    fut = re.search(r"Active Future: (\S+) .*LTP: ₹([\d,\.]+)", b)
    p1 = re.search(r"1\. \[PRIMARY[^\]]*\] (\S+) \| LTP: ₹([\d\.]+) \| SL: ₹([\d\.]+) \| T1: ₹([\d\.]+) \| T2: ₹([\d\.]+)", b)
    if bias and p1:
        sigs.append(dict(ts=ts, bias=bias.group(1), conv=int(bias.group(2)), fut_ltp=float(fut.group(2).replace(",", "")),
                         sym=p1.group(1), ltp=float(p1.group(2)), sl=float(p1.group(3)), t1=float(p1.group(4)), t2=float(p1.group(5))))
m = k.instruments("MCX")
tok = {i["tradingsymbol"]: i["instrument_token"] for i in m}
jan = tok["CRUDEOIL27JANFUT"]
def mins(token, start, end):
    try:
        return k.historical_data(token, start, end, "minute")
    except Exception as e:
        return []
# session end: MCX crude winter close 23:55 (Dec)
print("== Direction check on CRUDEOIL27JANFUT (signal side vs move) ==")
print(f"{'time':17} {'bias':8} {'conv':>4} {'fut@sig':>8} {'+30m':>7} {'+60m':>7} {'close':>7} {'MFE':>6} {'MAE':>6}  side-right(60m/close)")
right60 = right_close = 0
rows = []
for s in sigs:
    end = s["ts"].replace(hour=23, minute=55)
    c = mins(jan, s["ts"] - timedelta(minutes=1), end)
    if not c:
        print(s["ts"], "no JAN candles"); continue
    p0 = c[0]["close"]
    d = 1 if s["bias"] == "BULLISH" else -1
    def at(mn):
        t = s["ts"] + timedelta(minutes=mn)
        x = [r for r in c if r["date"].replace(tzinfo=None) <= t]
        return x[-1]["close"] if x else p0
    p30, p60, pc = at(30), at(60), c[-1]["close"]
    mfe = max((r["high"] - p0) * d if d > 0 else (p0 - r["low"]) for r in c)
    mae = min((r["low"] - p0) * d if d > 0 else (p0 - r["high"]) for r in c)
    r60, rc = (p60 - p0) * d > 0, (pc - p0) * d > 0
    right60 += r60; right_close += rc
    rows.append((s, p0, p60, pc))
    print(f"{s['ts']:%d-%b %H:%M}     {s['bias']:8} {s['conv']:>4} {p0:>8.0f} {(p30-p0)*d:>+7.0f} {(p60-p0)*d:>+7.0f} {(pc-p0)*d:>+7.0f} {mfe:>+6.0f} {mae:>+6.0f}  {'Y' if r60 else 'n'}/{'Y' if rc else 'n'}")
n = len(rows)
print(f"\nSide right after 60 min: {right60}/{n} ({right60/n*100:.0f}%) | by session close: {right_close}/{n} ({right_close/n*100:.0f}%)")
print("\n== Real option outcome (contracts still trading): 18% stop / +25% T1 / +50% T2, flat at 23:55 ==")
tot = 0
for s in sigs:
    if s["sym"] not in tok:
        continue
    c = mins(tok[s["sym"]], s["ts"] - timedelta(minutes=1), s["ts"].replace(hour=23, minute=55))
    if not c:
        print(s["ts"], s["sym"], "no candles"); continue
    entry_logged = s["ltp"]; entry = c[0]["close"]
    out, px = "CLOSE", c[-1]["close"]
    for r in c[1:]:
        if r["low"] <= s["sl"]:
            out, px = "SL", s["sl"]; break
        if r["high"] >= s["t2"]:
            out, px = "T2", s["t2"]; break
        if r["high"] >= s["t1"] and out != "T1":
            out = "T1"; px = s["t1"]; break
    pnl = (px - entry_logged) * 100
    tot += pnl
    print(f"{s['ts']:%d-%b %H:%M} {s['bias']:8} {s['sym']:20} logged {entry_logged:7.1f} candle {entry:7.1f} | hi {max(r['high'] for r in c):7.1f} lo {min(r['low'] for r in c):7.1f} | {out:5} @ {px:7.1f} | P&L 1 lot (100 bbl) {pnl:+8.0f}")
print(f"Total (1 lot each, before charges): {tot:+,.0f}")
