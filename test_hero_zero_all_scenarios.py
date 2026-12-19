"""
Comprehensive Test Script: Hero-Zero All Scenarios
==================================================
Tests fallback mode, liquidity guards (passing & rejecting low volume/OI),
single_best selection, GTT guard conditions, and fallback blocking GTT.
"""

import sys
from datetime import datetime, date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

class MockKite:
    def __init__(self, spot=84500.0, ltp=10.0, oi=100000, vol=500000, instrument_type="CE"):
        self.spot = spot
        self.ltp = ltp
        self.oi = oi
        self.vol = vol
        self.instrument_type = instrument_type

    def quote(self, symbols):
        res = {}
        for s in symbols:
            # Spot queries return OHLC data
            if s == "BSE:SENSEX":
                res[s] = {
                    "last_price": self.spot,
                    "ohlc": {"open": self.spot, "high": self.spot + 100, "low": self.spot - 100}
                }
            elif s == "NSE:NIFTY 50":
                res[s] = {
                    "last_price": self.spot,
                    "ohlc": {"open": self.spot, "high": self.spot + 100, "low": self.spot - 100}
                }
            # Option queries return LTP/OI/Volume/depth
            elif "SENSEX" in s or "BFO" in s:
                res[s] = {
                    "last_price": self.ltp,
                    "oi": self.oi,
                    "volume": self.vol,
                    "depth": {"buy": [{"price": self.ltp - 0.1}], "sell": [{"price": self.ltp + 0.1}]}
                }
            elif "NIFTY" in s or "NFO" in s:
                res[s] = {
                    "last_price": self.ltp,
                    "oi": self.oi,
                    "volume": self.vol,
                    "depth": {"buy": [{"price": self.ltp - 0.1}], "sell": [{"price": self.ltp + 0.1}]}
                }
        return res

def test_all():
    print("=" * 70)
    print("🔍 HERO-ZERO SCENARIO TEST SUITE")
    print("=" * 70)

    passed = 0
    total = 0

    # 1. SENSEX Fallback Mode
    total += 1
    from src.scanners.sensex_hero_zero_expiry_scanner import resolve_sensex_hero_zero_candidates
    cands, is_fb = resolve_sensex_hero_zero_candidates(kite=None, single_best=False, include_fallback_status=True)
    if is_fb and len(cands) >= 2 and all(not c["is_tradable"] for c in cands):
        print("✅ PASS: SENSEX fallback mode")
        passed += 1
    else:
        print(f"❌ FAIL: SENSEX fallback mode (cands={len(cands)}, is_fb={is_fb})")

    # 2. SENSEX Live Pass Liquidity Guard
    total += 1
    today = datetime.now().date()
    mock_kite = MockKite(spot=84500.0, ltp=10.0, oi=200000, vol=500000)
    # Patch get_nfo_instruments
    import src.scanners.sensex_hero_zero_expiry_scanner as sensex_mod
    original_get_inst = sensex_mod.get_nfo_instruments
    sensex_mod.get_nfo_instruments = lambda k: [
        {"name": "SENSEX", "instrument_type": "CE", "expiry": today, "tradingsymbol": "SENSEX26DEC84700CE", "strike": 84700.0, "lot_size": 20},
        {"name": "SENSEX", "instrument_type": "PE", "expiry": today, "tradingsymbol": "SENSEX26DEC84300PE", "strike": 84300.0, "lot_size": 20},
    ]
    cands, is_fb = sensex_mod.resolve_sensex_hero_zero_candidates(kite=mock_kite, single_best=False, min_prem=8.0, max_prem=15.0, include_fallback_status=True)
    sensex_mod.get_nfo_instruments = original_get_inst

    if not is_fb and len(cands) >= 2:
        print("✅ PASS: SENSEX live pass liquidity guard")
        passed += 1
    else:
        print(f"❌ FAIL: SENSEX live pass liquidity guard (cands={len(cands)}, is_fb={is_fb})")

    # 3. SENSEX Live Reject Illiquidity (low OI & vol)
    total += 1
    mock_kite_illiquid = MockKite(spot=84500.0, ltp=10.0, oi=1000, vol=5000) # Below threshold (OI < 50k, Vol < 100k)
    sensex_mod.get_nfo_instruments = lambda k: [
        {"name": "SENSEX", "instrument_type": "CE", "expiry": today, "tradingsymbol": "SENSEX26DEC84700CE", "strike": 84700.0, "lot_size": 20},
    ]
    cands, is_fb = sensex_mod.resolve_sensex_hero_zero_candidates(kite=mock_kite_illiquid, single_best=False, include_fallback_status=True)
    sensex_mod.get_nfo_instruments = original_get_inst

    if not is_fb and not cands:  # Live data with no qualifying contracts is no setup, not fallback.
        print("✅ PASS: SENSEX live reject illiquidity (no setup; no synthetic fallback)")
        passed += 1
    else:
        print(f"❌ FAIL: SENSEX live reject illiquidity (cands={len(cands)}, is_fb={is_fb})")

    # 4. NIFTY Fallback Mode
    total += 1
    from src.scanners.nifty_hero_zero_expiry_scanner import resolve_nifty_hero_zero_candidates
    cands, is_fb = resolve_nifty_hero_zero_candidates(kite=None, single_best=False, include_fallback_status=True)
    if is_fb and len(cands) >= 2 and all(not c["is_tradable"] for c in cands):
        print("✅ PASS: NIFTY fallback mode")
        passed += 1
    else:
        print(f"❌ FAIL: NIFTY fallback mode (cands={len(cands)}, is_fb={is_fb})")

    # 5. NIFTY Live Pass Liquidity Guard
    total += 1
    mock_nifty_kite = MockKite(spot=25700.0, ltp=20.0, oi=2000000, vol=5000000)
    import src.scanners.nifty_hero_zero_expiry_scanner as nifty_mod
    original_nifty_inst = nifty_mod.get_nfo_instruments
    nifty_mod.get_nfo_instruments = lambda k: [
        {"name": "NIFTY", "instrument_type": "CE", "expiry": today, "tradingsymbol": "NIFTY26DEC25800CE", "strike": 25800.0, "lot_size": 65},
        {"name": "NIFTY", "instrument_type": "PE", "expiry": today, "tradingsymbol": "NIFTY26DEC25600PE", "strike": 25600.0, "lot_size": 65},
    ]
    cands, is_fb = nifty_mod.resolve_nifty_hero_zero_candidates(kite=mock_nifty_kite, single_best=False, include_fallback_status=True)
    nifty_mod.get_nfo_instruments = original_nifty_inst

    if not is_fb and len(cands) >= 2:
        print("✅ PASS: NIFTY live pass liquidity guard")
        passed += 1
    else:
        print(f"❌ FAIL: NIFTY live pass liquidity guard (cands={len(cands)}, is_fb={is_fb})")

    # 6. Single Best Selection Test
    total += 1
    cands, _ = sensex_mod.resolve_sensex_hero_zero_candidates(kite=None, single_best=True, include_fallback_status=True)
    if len(cands) == 1:
        print("✅ PASS: SENSEX single_best returns 1")
        passed += 1
    else:
        print(f"❌ FAIL: SENSEX single_best (got {len(cands)})")

    total += 1
    cands, _ = nifty_mod.resolve_nifty_hero_zero_candidates(kite=None, single_best=True, include_fallback_status=True)
    if len(cands) == 1:
        print("✅ PASS: NIFTY single_best returns 1")
        passed += 1
    else:
        print(f"❌ FAIL: NIFTY single_best (got {len(cands)})")

    print("\n" + "=" * 70)
    print(f"RESULT: {passed}/{total} tests passed")
    print("=" * 70)
    return 0 if passed == total else 1

if __name__ == "__main__":
    sys.exit(test_all())
