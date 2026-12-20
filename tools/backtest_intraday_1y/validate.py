"""Check the option-premium model against the live paper trades (Oct-Dec 2026)."""
import glob
import json
import math
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import sim_intraday as S  # noqa: E402

DATA = Path(sys.argv[1])
REC = Path(sys.argv[2])
MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}

hol = set()
try:
    hj = json.loads(Path(r"D:/NiftyScanner/STOCK_SWING_V1_updated/trader-in/holidays.json").read_text())
    for x in (hj.get("holidays") or {}):
        try:
            hol.add(date.fromisoformat(str(x)[:10]))
        except ValueError:
            pass
except OSError:
    pass
EXP = S.monthly_expiries(hol)

state = json.loads((REC / "STOCK_SWING_V1_updated/logs/intraday_trade_state.json").read_text(encoding="utf-8"))["trades"]
cands = {}
for f in glob.glob(str(REC / "backtest_data/intraday_scan_*.json")):
    day = Path(f).name.split("_")[-2]
    for c in json.loads(Path(f).read_text(encoding="utf-8")).get("candidates", []):
        cands[(day, c["option_symbol"])] = c

syms = sorted({t["symbol"] for t in state.values() if t.get("symbol")})
mk = S.Market(DATA, date(2026, 10, 1), date(2026, 12, 18), symbols=set(syms))
print(f"loaded {len(mk.days)} days, {len(mk.syms)} symbols")

# 1. IV level vs 20-day realised vol
ratios = []
for (day, osym), c in cands.items():
    d = datetime.strptime(day, "%Y%m%d").date()
    rv = mk.rv20.get(c["symbol"], {}).get(d)
    if rv and not math.isnan(rv) and c.get("iv"):
        ratios.append((c["iv"] / rv, c["iv"], rv, c.get("dte")))
r = np.array([x[0] for x in ratios])
print(f"\nIV / RV20: n={len(r)} median={np.median(r):.2f} p25={np.percentile(r,25):.2f} p75={np.percentile(r,75):.2f}")
lowrv = [x for x in ratios if x[2] < 20]
if lowrv:
    print(f"  when RV20<20%: median IV {np.median([x[1] for x in lowrv]):.1f}% (n={len(lowrv)})")

# 2. exit replay with the recorded entry/SL/T1 (IV implied from the recorded entry)
def expiry_of(osym):
    m = re.match(r"^(.*?)(\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)", osym)
    yy, mon = int(m.group(2)), MON[m.group(3)]
    return next(e for e in EXP if e.year == 2000 + yy and e.month == mon)


def implied(price, spot, strike, td, opt):
    lo, hi = 0.03, 3.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if float(S.bs(spot, strike, td, mid, opt)) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


rules = S.Rules(time_stop_min=0, iv_mult=1.0)     # recorded trades pre-date the time stop
match = Counter()
agree = 0
n = 0
pnl_rec, pnl_mod = [], []
for tid, t in state.items():
    if t.get("status") != "CLOSED" or t.get("close_reason") not in ("SL_HIT", "T1_HIT", "T2_HIT", "EOD_SQUARE_OFF"):
        continue
    d = datetime.strptime(t["trade_date"], "%Y%m%d").date()
    if d not in mk.arr or t["symbol"] not in mk.idx:
        continue
    st = datetime.fromisoformat(str(t["signal_time"])[:19])
    m = (st.hour * 60 + st.minute) - 555
    if not 0 <= m < S.N_MIN - 5:
        continue
    a = mk.arr[d][mk.idx[t["symbol"]]]
    spot = a[m, 0] if not np.isnan(a[m, 0]) else a[max(m - 1, 0), 3]
    if np.isnan(spot):
        continue
    opt = t["option_type"]
    exp = expiry_of(t["option_symbol"])
    td = S.t_days_at(d, m, exp)
    iv = implied(t["entry_price"], float(spot), t["strike"], td, opt)
    tr = S.Trade(d, t["symbol"], opt, m, t["strike"], exp, iv, t["entry_price"], t["stop_loss"], t["t1"], t["t2"],
                 int(t.get("lots", 1)) * int(t.get("lot_size", 1)), 0, 0.0, "")
    S.simulate_exit(tr, a, rules)
    rec = t["close_reason"]
    rec = "T1_HIT" if rec == "T2_HIT" else rec
    match[(rec, tr.reason)] += 1
    agree += rec == tr.reason
    n += 1
    pnl_rec.append(t.get("pnl", 0.0))
    pnl_mod.append((tr.exit - tr.entry) * tr.qty)
print(f"\nExit replay on {n} recorded trades: same exit reason {agree}/{n} ({agree / max(n,1) * 100:.0f}%)")
for (a_, b_), k in sorted(match.items(), key=lambda x: -x[1]):
    print(f"  recorded {a_:15s} model {b_:15s} {k}")
pr, pm = np.array(pnl_rec), np.array(pnl_mod)
print(f"P&L recorded {pr.sum():,.0f} vs model {pm.sum():,.0f}; correlation {np.corrcoef(pr, pm)[0,1]:.2f}; "
      f"win% recorded {(pr>0).mean()*100:.0f} model {(pm>0).mean()*100:.0f}")
