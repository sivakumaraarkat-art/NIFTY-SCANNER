"""
late_day_gamma_surge_scan.py
===========================
Dedicated Late-Day Gamma Surge & Expiry Lottery Scanner.
Targets ultra-cheap options (₹3.00 to ₹10.00) during the final 30-minute window
(3:00 PM - 3:30 PM IST) when massive gamma expansion can turn low-premium contracts
into 3x-10x winners.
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

from src.scanners.run_weekly_10pct_breakout_scan import get_kite_client

def run_late_day_surge_scan(symbol="NIFTY", min_prem=1.0, max_prem=15.0, min_vol=0, exchange="NFO"):
    print("=" * 70)
    print(f"⚡ LATE-DAY GAMMA SURGE / EXPIRY LOTTERY SCANNER ({symbol} on {exchange})")
    print("=" * 70)

    try:
        kite = get_kite_client()
        print("✓ Connected to Zerodha Kite API.")
    except Exception as e:
        print(f"❌ Kite connection error: {e}")
        return []

    try:
        instruments = kite.instruments(exchange)
    except Exception as e:
        print(f"❌ Failed to fetch instruments: {e}")
        return []

    today = datetime.date.today()
    expiries = sorted(list(set(i["expiry"] for i in instruments if i["name"] == symbol and i["expiry"] and i["expiry"] >= today)))
    if not expiries:
        print(f"⚠️ No future expiries found for {symbol}.")
        return []

    target_expiry = expiries[0]
    print(f"Target Expiry Date: {target_expiry}")

    opts = [
        i for i in instruments
        if i["name"] == symbol and i["expiry"] == target_expiry and i["instrument_type"] in ["CE", "PE"]
    ]

    if not opts:
        print(f"⚠️ No options expiring on {target_expiry} for {symbol}.")
        return []

    print(f"Found {len(opts)} options expiring on {target_expiry}. Fetching quotes...")

    tokens = [i["instrument_token"] for i in opts]
    quotes = {}
    batch_size = 400
    for i in range(0, len(tokens), batch_size):
        batch = tokens[i:i+batch_size]
        try:
            q = kite.quote(batch)
            quotes.update(q)
        except Exception as ex:
            print(f"    Quote batch error: {ex}")

    print(f"Quotes received for {len(quotes)} / {len(tokens)} tokens")
    candidates = []
    for opt in opts:
        token = opt["instrument_token"]
        sym = opt["tradingsymbol"]
        q = quotes.get(str(token)) or quotes.get(token)
        if not q:
            continue

        ltp = q.get("last_price", 0.0)
        vol = q.get("volume", 0)

        # Filter by premium range
        if min_prem <= ltp <= max_prem:
            oh = q.get("ohlc", {})
            open_p = oh.get("open", ltp)
            high_p = oh.get("high", ltp)
            low_p = oh.get("low", ltp)

            # Calculate momentum surge (distance from low or day change)
            surge_from_low = ((ltp - low_p) / low_p * 100) if low_p > 0 else 0.0

            candidates.append({
                "symbol": sym,
                "option_type": opt["instrument_type"],
                "strike": opt["strike"],
                "ltp": ltp,
                "volume": vol,
                "low": low_p,
                "high": high_p,
                "surge_from_low": round(surge_from_low, 1)
            })

    # Sort by volume and surge
    candidates.sort(key=lambda x: (x["volume"], x["surge_from_low"]), reverse=True)

    print(f"\n--- LATE-DAY GAMMA SURGE CANDIDATES (Band: ₹{min_prem} - ₹{max_prem}) ---")
    if not candidates:
        print("No candidates matched late-day surge criteria.")
    else:
        for i, c in enumerate(candidates[:10], 1):
            print(f"{i}. {c['symbol']} ({c['option_type']} {c['strike']}) | LTP: ₹{c['ltp']} | Low: ₹{c['low']} | High: ₹{c['high']} | Vol: {c['volume']:,} | Surge from Low: +{c['surge_from_low']}%")

    print("=" * 70)
    return candidates[:5]

if __name__ == "__main__":
    run_late_day_surge_scan()
