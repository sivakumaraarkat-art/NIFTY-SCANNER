"""
Test Hero-Zero Scanners with LIVE Kite Data Locally
===================================================
Tests NIFTY and SENSEX Hero-Zero scanners using live Zerodha Kite Connect API.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.scanners.options_data_provider import get_kite_client
from src.scanners.nifty_hero_zero_expiry_scanner import resolve_nifty_hero_zero_candidates
from src.scanners.sensex_hero_zero_expiry_scanner import resolve_sensex_hero_zero_candidates

def main():
    print("=" * 70)
    print("🔌 TESTING HERO-ZERO SCANNERS WITH LIVE KITE DATA LOCALLY")
    print("=" * 70)

    kite = get_kite_client()
    if not kite:
        print("❌ Could not connect to Zerodha Kite API. Ensure master token at /home/ubuntu/NiftyScanner/.kite_access_token or local .env is valid.")
        print("   -> Tip: Run auto_kite_auth.py to generate fresh token.")
        return 1

    print("✅ Connected to Zerodha Kite successfully!")

    # 1. Test NIFTY Hero-Zero Scanner with Live Data
    print("\n--------------------------------------------------")
    print("📊 Running NIFTY Hero-Zero Live Scan...")
    print("--------------------------------------------------")
    nifty_cands, nifty_fb = resolve_nifty_hero_zero_candidates(
        kite, single_best=True, verbose=True, include_fallback_status=True
    )
    print(f"   -> NIFTY Is Fallback: {nifty_fb}")
    print(f"   -> NIFTY Candidates Resolved: {len(nifty_cands)}")
    for c in nifty_cands:
        print(f"      • {c['symbol']} {int(c['strike'])} {c['option_type']} ({c['option_symbol']})")
        print(f"        LTP: ₹{c['entry_price']} | Score: {c['score']} | Vol: {c['volume']:,} | OI: {c['oi']:,}")
        print(f"        SL: ₹{c['sl']} | T1: ₹{c['t1']} | T2: ₹{c['t2']} | Catalyst: {c['sentiment_catalyst']}")

    # 2. Test SENSEX Hero-Zero Scanner with Live Data
    print("\n--------------------------------------------------")
    print("📊 Running SENSEX Hero-Zero Live Scan...")
    print("--------------------------------------------------")
    sensex_cands, sensex_fb = resolve_sensex_hero_zero_candidates(
        kite, single_best=True, verbose=True, include_fallback_status=True
    )
    print(f"   -> SENSEX Is Fallback: {sensex_fb}")
    print(f"   -> SENSEX Candidates Resolved: {len(sensex_cands)}")
    for c in sensex_cands:
        print(f"      • {c['symbol']} {int(c['strike'])} {c['option_type']} ({c['option_symbol']})")
        print(f"        LTP: ₹{c['entry_price']} | Score: {c['score']} | Vol: {c['volume']:,} | OI: {c['oi']:,}")
        print(f"        SL: ₹{c['sl']} | T1: ₹{c['t1']} | T2: ₹{c['t2']} | Catalyst: {c['sentiment_catalyst']}")

    print("\n" + "=" * 70)
    print("✅ LIVE DATA LOCAL TEST COMPLETE")
    print("=" * 70)
    return 0

if __name__ == "__main__":
    sys.exit(main())
