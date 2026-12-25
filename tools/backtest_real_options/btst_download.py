"""Real entry-day and next-day 1-minute option prices for every BTST pick (btst_candidates.csv) and the NIFTY slot.

The strike is the listed one nearest to the REAL share price that day: Kite's old prices are adjusted for splits and
bonuses, so they are scaled by that day's unadjusted futures close when the two disagree by more than 3%.
    btst_download.py CE|PE|NIFTY [max rows]
"""
import glob, json, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import pandas as pd
import fy

LAST = "2026-12-24"
MON = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
_inst = None


def live_book(name, expiry):
    """Contracts that have not expired yet come from Kite's instrument list; Fyers uses the same names."""
    global _inst
    if _inst is None:
        d = json.load(open(fy.OUT / "nfo_instruments_20261224.json")); d = d if isinstance(d, list) else d.get("instruments", d)
        _inst = {}
        for r in d:
            _inst.setdefault((r["name"], str(r["expiry"])[:10]), []).append(r)
    rows = _inst.get((name, expiry), [])
    return {"options": ["NSE:" + r["tradingsymbol"] for r in rows if r["instrument_type"] in ("CE", "PE")],
            "futures": ["NSE:" + r["tradingsymbol"] for r in rows if r["instrument_type"] == "FUT"]}


def get_book(name, under, expiry, online=True):
    return live_book(name, expiry) if expiry > LAST else fy.book(under, expiry, online)


def strikes(book, side, pre):
    out = {}
    for s in (book or {}).get("options", []):
        m = re.match(re.escape(pre) + r"(\d{2}[A-Z]{3}|\d{2}[0-9OND]\d{2})(\d+(?:\.\d+)?)(CE|PE)$", s)
        if m and m[3] == side: out[float(m[2])] = s
    return out


def expiry_list(under, online=True):
    e = {x for y in range(2021, 2027) for h in (("01-01", "06-30"), ("07-01", "12-31"))
         for x in (fy.expiries(under, f"{y}-{h[0]}", min(f"{y}-{h[1]}", LAST), online) or [])}
    return sorted(e | {"2026-12-29"})


def pick_expiry(exps, day, min_dte=3):
    d = date.fromisoformat(day)
    return next((e for e in exps if (date.fromisoformat(e) - d).days >= min_dte), None)


def resolve(r, exps, online=True, min_dte=3):
    """(contract, strike, real spot, expiry) or a reason text."""
    e = pick_expiry(exps, r.day, min_dte)
    if not e: return "no expiry"
    under = f"NSE:{r.sym}-EQ"; b = get_book(r.sym, under, e, online)
    if not b or not b.get("options"): return "not listed on Fyers"
    fut = (b.get("futures") or [None])[0]; spot = r.ltp
    if fut:
        a = str(date.fromisoformat(e) - timedelta(days=45))
        d = fy.bars(fut, a, min(e, LAST), online, "D", live=e > LAST) or []
        c = {str(pd.Timestamp(x[0], unit="s", tz="Asia/Kolkata").date()): x[4] for x in d}.get(r.day)
        if not c:                       # Fyers has no daily futures bars for M&M, BAJAJ-AUTO, ...: use that day's last minute
            m1 = fy.bars(fut, r.day, r.day, online, live=e > LAST); c = m1[-1][4] if m1 else None
        if not c: return "no futures price"
        if r.kclose == r.kclose and abs(c / r.kclose - 1) > 0.03: spot = r.ltp * c / r.kclose
    k = strikes(b, r.side, f"NSE:{r.sym}")
    if not k: return "no strikes"
    K = min(k, key=lambda x: abs(x - spot))
    if abs(K / spot - 1) > 0.05: return "no strike near the price"
    return k[K], K, spot, e


def nifty_slot():
    """One row per day with a clear NIFTY trend at 15:00 (live rule: 0.4% from the last close and on the right side of the open)."""
    fs = [p for d in ("intraday_hist", "intraday_1y") for p in glob.glob(str(fy.DATA / d / "minute" / "NIFTY_50_*.csv.gz"))]
    n = pd.concat([pd.read_csv(p) for p in fs]); n["t"] = n.date.str[:16].str.replace("T", " "); n = n.drop_duplicates("t").sort_values("t")
    n["d"], n["h"] = n.t.str[:10], n.t.str[11:]; n = n[(n.h >= "09:15") & (n.h < "15:30")]; g = {d: x for d, x in n.groupby("d") if len(x) > 300}
    days = sorted(g); rows = []
    for p, d, x in zip(days, days[1:], days[2:] + [None]):
        if x is None: continue
        ltp, op, pc = g[d][g[d].h < "15:00"].close.iloc[-1], g[d].open.iloc[0], g[p].close.iloc[-1]; pct = (ltp / pc - 1) * 100
        side = "CE" if pct >= 0.4 and ltp >= op else "PE" if pct <= -0.4 and ltp <= op else None
        if side: rows.append((d, x, "NIFTY", side, 90, pct, ltp, None, float("nan"), g[x].open.iloc[0]))
    return pd.DataFrame(rows, columns="day nxt sym side score pct ltp rv kclose nopen".split())


def resolve_nifty(r, exps, online=True, min_dte=3):
    e = pick_expiry(exps, r.day, min_dte); b = get_book("NIFTY", "NSE:NIFTY50-INDEX", e, online) if e else None
    k = strikes(b, r.side, "NSE:NIFTY")
    if not k: return "no strikes"
    K = min(k, key=lambda x: abs(x - r.ltp))
    return k[K], K, r.ltp, e


def main():
    kind = sys.argv[1]; fy.client(); t0 = time.time()
    if kind == "NIFTY": df, exps, res = nifty_slot(), expiry_list("NSE:NIFTY50-INDEX"), resolve_nifty
    else:
        df = pd.read_csv(fy.OUT / "btst_candidates.csv"); df = df[df.side == kind]; exps, res = expiry_list("NSE:RELIANCE-EQ"), resolve
    if len(sys.argv) > 2: df = df.sample(int(sys.argv[2]), random_state=1)
    rows = list(df.itertuples())

    def one(r):
        try:
            x = res(r, exps)
            if isinstance(x, str): return x
            b = fy.bars(x[0], r.day, r.nxt, live=x[3] > LAST)
            return "ok" if b else "no candles"
        except Exception as e: return "FAILED " + str(e)[:60]
    cnt = {}
    with ThreadPoolExecutor(6) as ex:
        for i, s in enumerate(ex.map(one, rows), 1):
            cnt[s] = cnt.get(s, 0) + 1
            if i % 500 == 0 or i == len(rows): print(kind, i, len(rows), round(time.time() - t0), "s", cnt, flush=True)


if __name__ == "__main__": main()
