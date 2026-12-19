"""
Test Script: Hero-Zero Scanners Liquidity & Fallback Validation
==============================================================
Tests NIFTY and SENSEX Hero-Zero scanners in dry-run mode with fallback data.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

def test_sensex_scanner():
    print("🧪 Testing SENSEX Hero-Zero scanner in dry-run mode...")
    from src.scanners.sensex_hero_zero_expiry_scanner import resolve_sensex_hero_zero_candidates
    candidates, is_fallback = resolve_sensex_hero_zero_candidates(
        kite=None,
        single_best=False,
        verbose=True,
        include_fallback_status=True,
    )
    print(f"   -> SENSEX candidates resolved: {len(candidates)}, is_fallback: {is_fallback}")
    for c in candidates:
        print(f"      • {c['symbol']} {int(c['strike'])} {c['option_type']} | LTP: ₹{c['entry_price']} | Vol: {c['volume']} | OI: {c['oi']}")
    return len(candidates) > 0

def test_nifty_scanner():
    print("\n🧪 Testing NIFTY Hero-Zero scanner in dry-run mode...")
    from src.scanners.nifty_hero_zero_expiry_scanner import resolve_nifty_hero_zero_candidates
    candidates, is_fallback = resolve_nifty_hero_zero_candidates(
        kite=None,
        single_best=False,
        verbose=True,
        include_fallback_status=True,
    )
    print(f"   -> NIFTY candidates resolved: {len(candidates)}, is_fallback: {is_fallback}")
    for c in candidates:
        print(f"      • {c['symbol']} {int(c['strike'])} {c['option_type']} | LTP: ₹{c['entry_price']} | Vol: {c['volume']} | OI: {c['oi']}")
    return len(candidates) > 0

def main():
    print("=" * 70)
    print("🔍 HERO-ZERO FIXES VALIDATION TEST")
    print("=" * 70)

    pass_sensex = test_sensex_scanner()
    pass_nifty = test_nifty_scanner()

    print("\n" + "=" * 70)
    if pass_sensex and pass_nifty:
        print("✅ ALL HERO-ZERO TESTS PASSED SUCCESSFULLY")
        return 0
    else:
        print("❌ SOME TESTS FAILED")
        return 1

if __name__ == "__main__":
    sys.exit(main())
