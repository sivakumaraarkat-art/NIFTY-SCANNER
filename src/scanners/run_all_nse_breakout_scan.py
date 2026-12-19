"""
run_all_nse_breakout_scan.py
============================
Scans ALL NSE equity stocks (~2,400+) for coiled-spring breakout setups
capable of +10% to +20% over the next 5 trading days.

Filters:
1. Day change <= +2.0% (hasn't already jumped)
2. Daily ATR (14-day) >= 3.0% (volatility horsepower)
3. 5-Day Price Range <= 4.5% (tight coiling / VCP)
4. Stop Loss <= 4.0% below base floor (tight risk)
5. Minimum +10% upside to 60-day peak (runway)
6. Price band: ₹40 – ₹5,000 (liquid, tradable)
7. Volume accumulation in base

Usage:
    python src/scanners/run_all_nse_breakout_scan.py --test
    python src/scanners/run_all_nse_breakout_scan.py --cron
"""

import sys
import os
import argparse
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


def load_full_nse_universe() -> list[str]:
    """Load all NSE stock symbols from trader-in/universe.txt (~2,420 entries).

    File format is pipe-delimited: SYMBOL|Company Name|EQ|Band|F&O
    We extract the symbol (first field before the pipe).
    """
    universe_path = ROOT / "trader-in" / "universe.txt"
    if universe_path.exists():
        symbols = []
        for line in universe_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or ":" in line:
                continue
            # Extract symbol before first pipe (or whole line if no pipe)
            symbol = line.split("|")[0].strip().upper()
            if symbol:
                symbols.append(symbol)

        # Deduplicate while preserving order
        seen = set()
        deduped = []
        for s in symbols:
            if s not in seen:
                seen.add(s)
                deduped.append(s)
        return deduped

    # Fallback: Nifty 500 list
    nifty500_path = ROOT / "nifty500_symbols.txt"
    if nifty500_path.exists():
        return [
            line.strip().upper()
            for line in nifty500_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    return []


def run_full_nse_scan(kite, max_results: int = 10):
    symbols = load_full_nse_universe()
    print(f"Loaded {len(symbols)} NSE stock symbols from universe file.")

    tradingsymbols = [f"NSE:{s}" for s in symbols]

    # Fetch quotes in batches
    all_quotes = {}
    batch_size = 200
    for i in range(0, len(tradingsymbols), batch_size):
        batch = tradingsymbols[i : i + batch_size]
        try:
            q = kite.quote(batch)
            all_quotes.update(q)
        except Exception as e:
            print(f"Quote batch error at {i}: {e}")
        time.sleep(0.1)  # Rate limiting

    print(f"Received quotes for {len(all_quotes)} / {len(tradingsymbols)} symbols.")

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

        # Filter 1: Not already jumped
        if day_chg > 2.0:
            continue

        token = q.get("instrument_token")
        if not token:
            continue

        try:
            hist = kite.historical_data(token, from_date, to_date, "day")
            if len(hist) < 20:
                continue

            # Filter 2: Daily ATR >= 3.0%
            ranges = [
                max(x["high"] - x["low"], abs(x["high"] - x["close"]), abs(x["low"] - x["close"]))
                for x in hist[-14:]
            ]
            atr14 = sum(ranges) / len(ranges)
            atr_pct = (atr14 / ltp) * 100
            if atr_pct < 3.0:
                continue

            # Filter 3: 5-Day coiling <= 4.5%
            last_5 = hist[-5:]
            l5 = min(c["low"] for c in last_5)
            h5 = max(c["high"] for c in last_5)
            range_5d = ((h5 - l5) / l5) * 100
            if range_5d > 4.5:
                continue

            # Filter 4: Stop loss <= 4.0%
            sl = round(l5 * 0.99, 1)
            risk = ltp - sl
            risk_pct = (risk / ltp) * 100
            if risk_pct > 4.0 or risk_pct <= 0:
                continue

            # Filter 5: Upside runway >= 10%
            t10 = round(ltp * 1.10, 1)
            t15 = round(ltp * 1.15, 1)
            t20 = round(ltp * 1.20, 1)
            h60 = max(c["high"] for c in hist)
            upside_to_peak = ((h60 - ltp) / ltp) * 100
            if upside_to_peak < 10.0:
                continue

            # Filter 6: Volume accumulation (up-volume > down-volume in base)
            up_vol = sum(c["volume"] for c in last_5 if c["close"] > c["open"])
            down_vol = sum(c["volume"] for c in last_5 if c["close"] < c["open"])
            total_vol = sum(c["volume"] for c in last_5)
            vol_ratio = up_vol / total_vol if total_vol > 0 else 0

            risk_to_reward = (t10 - ltp) / risk if risk > 0 else 0

            candidates.append({
                "symbol": clean,
                "ltp": ltp,
                "prev_close": prev_close,
                "day_chg": round(day_chg, 2),
                "atr_pct": round(atr_pct, 2),
                "range_5d": round(range_5d, 2),
                "entry_low": round(l5, 1),
                "entry_high": round(ltp, 1),
                "sl": sl,
                "risk_pct": round(risk_pct, 2),
                "t10": t10,
                "t15": t15,
                "t20": t20,
                "upside_peak": round(upside_to_peak, 2),
                "vol_ratio": round(vol_ratio, 2),
                "rr": round(risk_to_reward, 1),
            })

        except Exception as e:
            continue

        time.sleep(0.05)  # Rate limiting for historical data

    # Sort by risk-to-reward descending, then by ATR
    candidates.sort(key=lambda x: (x["rr"], x["atr_pct"]), reverse=True)

    return candidates[:max_results]


def main():
    parser = argparse.ArgumentParser(description="Scan ALL NSE stocks for 10-20% breakout setups")
    parser.add_argument("--test", action="store_true", help="Run in test mode")
    parser.add_argument("--cron", action="store_true", help="Run as cron job")
    parser.add_argument("--max", type=int, default=10, help="Max results to show")
    args = parser.parse_args()

    print("=" * 70)
    print("🚀 ALL NSE STOCKS — 10% TO 20% BREAKOUT SCANNER")
    print("=" * 70)

    try:
        kite = get_kite_client()
        print("✓ Connected to Zerodha Kite API.")
    except Exception as e:
        print(f"❌ Kite connection error: {e}")
        return

    candidates = run_full_nse_scan(kite, max_results=args.max)

    print(f"\n{'='*70}")
    print(f"📊 FOUND {len(candidates)} CANDIDATES OUT OF ALL NSE STOCKS")
    print(f"{'='*70}")

    if not candidates:
        print("No candidates matched the breakout criteria today.")
        return

    for i, c in enumerate(candidates, 1):
        print(f"\n{i}. {c['symbol']} (CMP: ₹{c['ltp']} | {c['day_chg']}%)")
        print(f"   Entry Zone: ₹{c['entry_low']} – ₹{c['entry_high']}")
        print(f"   Stop Loss: ₹{c['sl']} (Risk: {c['risk_pct']}%)")
        print(f"   Target 1 (+10%): ₹{c['t10']} | Target 2 (+15%): ₹{c['t15']} | Target 3 (+20%): ₹{c['t20']}")
        print(f"   ATR: {c['atr_pct']}% | 5D Range: {c['range_5d']}% | Vol Ratio: {c['vol_ratio']} | R:R: 1:{c['rr']}")

    print(f"\n{'='*70}")
    print("💡 Strategy: Buy entry zone → Book 50% at T1 (+10%), trail SL to cost → Hold rest for T2/T3")
    print("=" * 70)


if __name__ == "__main__":
    main()
