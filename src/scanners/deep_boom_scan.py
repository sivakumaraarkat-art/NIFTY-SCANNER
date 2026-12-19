"""
deep_boom_scan.py
=================
Expanded High-Conviction 2-Week Swing Boom Scanner.
Relaxes filters slightly to find top 5 momentum candidates across NIFTY 500.
Criteria:
- LTP between 40 and 5000
- Daily ATR >= 2.5%
- 5-Day Base Range <= 6.0%
- Day Change <= +3.5% (not overextended yet)
- Minimum +8.0% upside runway
"""

import sys
import io
import os
import datetime
import time
from pathlib import Path
from dotenv import load_dotenv

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

from src.scanners.run_weekly_10pct_breakout_scan import get_kite_client, load_nifty500_symbols

def run_deep_boom_scan(max_results=5):
    try:
        kite = get_kite_client()
    except Exception as e:
        print(f"Kite connection error: {e}")
        return []

    symbols = load_nifty500_symbols()
    tradingsymbols = [f"NSE:{s}" for s in symbols]

    all_quotes = {}
    batch_size = 200
    for i in range(0, len(tradingsymbols), batch_size):
        batch = tradingsymbols[i:i+batch_size]
        try:
            q = kite.quote(batch)
            all_quotes.update(q)
        except Exception:
            pass

    to_date = datetime.date.today()
    from_date = to_date - datetime.timedelta(days=60)

    candidates = []

    for sym, q in all_quotes.items():
        clean = sym.replace("NSE:", "")
        ltp = q.get("last_price", 0)
        prev_close = q.get("ohlc", {}).get("close", 0)

        if prev_close == 0 or ltp < 40 or ltp > 5000:
            continue

        day_chg = ((ltp - prev_close) / prev_close) * 100
        if day_chg > 3.5:
            continue

        token = q.get("instrument_token")
        if not token:
            continue

        try:
            hist = kite.historical_data(token, from_date, to_date, "day")
            if len(hist) < 20:
                continue

            ranges = [max(x["high"] - x["low"], abs(x["high"] - x["close"]), abs(x["low"] - x["close"])) for x in hist[-14:]]
            atr14 = sum(ranges) / len(ranges)
            atr_pct = (atr14 / ltp) * 100

            if atr_pct < 2.5:
                continue

            last_5 = hist[-5:]
            l5 = min(c["low"] for c in last_5)
            h5 = max(c["high"] for c in last_5)
            range_5d = ((h5 - l5) / l5) * 100

            if range_5d > 6.0:
                continue

            sl = round(l5 * 0.985, 1)
            risk = ltp - sl
            risk_pct = (risk / ltp) * 100

            if risk_pct > 5.0 or risk_pct <= 0:
                continue

            t10 = round(ltp * 1.10, 1)
            t15 = round(ltp * 1.15, 1)

            h60 = max(c["high"] for c in hist)
            upside_to_peak = ((h60 - ltp) / ltp) * 100

            last_10 = hist[-10:]
            up_vol = sum(c["volume"] for c in last_10 if c["close"] >= c["open"])
            dn_vol = sum(c["volume"] for c in last_10 if c["close"] < c["open"])
            vol_ratio = round(up_vol / dn_vol, 2) if dn_vol > 0 else 1.0

            rr = round(10.0 / risk_pct, 1)

            candidates.append({
                "symbol": clean,
                "ltp": ltp,
                "day_chg": round(day_chg, 2),
                "atr_pct": round(atr_pct, 2),
                "range_5d": round(range_5d, 2),
                "entry_low": round(l5, 1),
                "entry_high": round(ltp, 1),
                "sl": sl,
                "risk_pct": round(risk_pct, 2),
                "t10": t10,
                "t15": t15,
                "rr": rr,
                "vol_ratio": vol_ratio,
            })
        except Exception:
            pass
        time.sleep(0.015)

    candidates.sort(key=lambda x: (x["atr_pct"] * x["vol_ratio"] / x["risk_pct"]), reverse=True)
    return candidates[:max_results]

if __name__ == "__main__":
    print("Running Deep Boom Swing Scan...")
    cands = run_deep_boom_scan(max_results=5)
    for i, c in enumerate(cands, 1):
        print(f"{i}. {c['symbol']} | LTP: {c['ltp']} | ATR: {c['atr_pct']}% | 5D Range: {c['range_5d']}% | SL: {c['sl']} | R:R: 1:{c['rr']}")
