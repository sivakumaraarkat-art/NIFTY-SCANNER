"""
test_hero_zero_upgrade.py
═════════════════════════════════════════════════════════════════
Unit tests for Hero-Zero Quality Strike scanners & 3:50 PM Summary
"""

from datetime import datetime, date
from src.scanners.sensex_hero_zero_expiry_scanner import (
    resolve_sensex_hero_zero_candidates,
    is_sensex_expiry_day,
)
from src.scanners.nifty_hero_zero_expiry_scanner import (
    resolve_nifty_hero_zero_candidates,
    is_nifty_expiry_day,
)
from src.scanners.hero_zero_350pm_summary import (
    evaluate_candidate_performance,
)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _candle_cache_in_tmp(tmp_path, monkeypatch):
    """The 15:50 grader saves Kite candles under ROOT/logs; keep test data out of the real logs folder."""
    import src.scanners.hero_zero_350pm_summary as hz_summary
    monkeypatch.setattr(hz_summary, "ROOT", tmp_path)

def test_sensex_hero_zero_quality_strike_structure():
    """Verify Sensex candidate resolution provides single best candidate by default and both when requested."""
    # Test single best candidate (default mode)
    best_candidates = resolve_sensex_hero_zero_candidates(kite=None, single_best=True)
    assert len(best_candidates) == 1, f"Expected 1 best candidate, got {len(best_candidates)}"
    best = best_candidates[0]
    assert best["symbol"] == "SENSEX"
    assert best["entry_price"] > 0
    assert best["t1"] == round(best["entry_price"] * 2.0, 2), "Target 1 must be 2x (+100%)"
    assert best["t2"] == round(best["entry_price"] * 4.0, 2), "Target 2 must be 4x (+300%)"
    assert best["sl"] == round(best["entry_price"] * 0.50, 2), "Stop Loss must be 50% cap"
    assert best["lot_size"] == 20, "Sensex lot size must be 20"
    assert best["total_shares"] == best["recommended_qty"] * best["lot_size"]

    # Test strangle mode (both CE and PE)
    candidates = resolve_sensex_hero_zero_candidates(kite=None, single_best=False)
    assert len(candidates) == 2, f"Expected 2 candidates, got {len(candidates)}"

    ce = next((c for c in candidates if c["option_type"] == "CE"), None)
    pe = next((c for c in candidates if c["option_type"] == "PE"), None)

    assert ce is not None, "CE candidate missing"
    assert pe is not None, "PE candidate missing"

    for c in [ce, pe]:
        assert c["symbol"] == "SENSEX"
        assert c["entry_price"] > 0
        assert c["t1"] == round(c["entry_price"] * 2.0, 2), "Target 1 must be 2x (+100%)"
        assert c["t2"] == round(c["entry_price"] * 4.0, 2), "Target 2 must be 4x (+300%)"
        assert c["sl"] == round(c["entry_price"] * 0.50, 2), "Stop Loss must be 50% cap"
        assert c["lot_size"] == 20, "Sensex lot size must be 20"
        assert c["total_shares"] == c["recommended_qty"] * c["lot_size"]


def test_nifty_hero_zero_quality_strike_structure():
    """Verify Nifty candidate resolution provides single best candidate by default and both when requested."""
    # Test single best candidate (default mode)
    best_candidates = resolve_nifty_hero_zero_candidates(kite=None, single_best=True)
    assert len(best_candidates) == 1, f"Expected 1 best candidate, got {len(best_candidates)}"
    best = best_candidates[0]
    assert best["symbol"] == "NIFTY"
    assert best["entry_price"] > 0
    assert best["t1"] == round(best["entry_price"] * 2.0, 2), "Target 1 must be 2x (+100%)"
    assert best["t2"] == round(best["entry_price"] * 4.0, 2), "Target 2 must be 4x (+300%)"
    assert best["sl"] is None and best["no_stop"] is True, "NIFTY Hero-Zero runs without a stop"
    assert best["max_risk"] == round(best["entry_price"] * best["total_shares"], 2), "risk = whole premium"
    assert best["lot_size"] == 65, "Nifty lot size must be 65"
    assert best["total_shares"] == best["recommended_qty"] * best["lot_size"]

    # Test strangle mode (both CE and PE)
    candidates = resolve_nifty_hero_zero_candidates(kite=None, single_best=False)
    assert len(candidates) == 2, f"Expected 2 candidates, got {len(candidates)}"

    ce = next((c for c in candidates if c["option_type"] == "CE"), None)
    pe = next((c for c in candidates if c["option_type"] == "PE"), None)

    assert ce is not None, "CE candidate missing"
    assert pe is not None, "PE candidate missing"

    for c in [ce, pe]:
        assert c["symbol"] == "NIFTY"
        assert c["entry_price"] > 0
        assert c["t1"] == round(c["entry_price"] * 2.0, 2), "Target 1 must be 2x (+100%)"
        assert c["t2"] == round(c["entry_price"] * 4.0, 2), "Target 2 must be 4x (+300%)"
        assert c["sl"] is None and c["no_stop"] is True, "NIFTY Hero-Zero runs without a stop"
        assert c["lot_size"] == 65, "Nifty lot size must be 65"
        assert c["total_shares"] == c["recommended_qty"] * c["lot_size"]


def test_hero_zero_evaluation_target_hit(tmp_path, monkeypatch):
    """T1 sells the whole position (the Zerodha GTT); a later 4x is only tracked."""
    candidate = {
        "symbol": "SENSEX",
        "option_symbol": "SENSEX26O2273400CE",
        "strike": 73400.0,
        "option_type": "CE",
        "entry_price": 30.0,
        "t1": 60.0,
        "t2": 120.0,
        "sl": 15.0,
        "lot_size": 20,
        "recommended_qty": 2,
    }

    # Mock candle data: peak reached 130 (T2 hit)
    class MockKite:
        def historical_data(self, token, from_dt, to_dt, interval):
            return [
                {"date": datetime(2026, 10, 22, 15, 0), "open": 30.0, "high": 65.0, "low": 28.0, "close": 55.0},
                {"date": datetime(2026, 10, 22, 15, 20), "open": 70.0, "high": 130.0, "low": 50.0, "close": 110.0},
                {"date": datetime(2026, 10, 22, 15, 29), "open": 10.0, "high": 12.0, "low": 0.05, "close": 0.05},
            ]

    instruments = [{"tradingsymbol": "SENSEX26O2273400CE", "instrument_token": 123456}]
    import src.scanners.hero_zero_350pm_summary as hz_summary
    monkeypatch.setattr(hz_summary, "ROOT", tmp_path)  # candle cache goes to a temp folder
    ev = evaluate_candidate_performance(candidate, MockKite(), datetime(2026, 10, 22, 14, 55), instruments)

    assert ev["t1_hit"] is True
    assert ev["t2_hit"] is True
    assert "SOLD ALL" in ev["outcome"] and "4X" in ev["outcome"]
    assert ev["peak_high"] == 130.0
    assert ev["pnl"] == (60.0 - 30.0) * 40, "whole position sold at T1"


def test_hero_zero_evaluation_stop_loss(tmp_path, monkeypatch):
    """Test 3:50 PM evaluation logic when Stop Loss is hit."""
    candidate = {
        "symbol": "SENSEX",
        "option_symbol": "SENSEX26O2273000PE",
        "strike": 73000.0,
        "option_type": "PE",
        "entry_price": 25.0,
        "t1": 50.0,
        "t2": 100.0,
        "sl": 12.5,
        "lot_size": 20,
        "recommended_qty": 2,
    }

    class MockKiteSL:
        def historical_data(self, token, from_dt, to_dt, interval):
            return [
                {"date": datetime(2026, 10, 22, 15, 0), "open": 25.0, "high": 28.0, "low": 10.0, "close": 11.0},
            ]

    instruments = [{"tradingsymbol": "SENSEX26O2273000PE", "instrument_token": 123457}]
    import src.scanners.hero_zero_350pm_summary as hz_summary
    monkeypatch.setattr(hz_summary, "ROOT", tmp_path)
    ev = evaluate_candidate_performance(candidate, MockKiteSL(), datetime(2026, 10, 22, 14, 55), instruments)

    assert ev["t1_hit"] is False
    assert ev["sl_hit"] is True
    assert "STOP LOSS" in ev["outcome"]
    assert ev["pnl"] < 0, "Trade must be capped at 50% loss"
    assert ev["pnl"] == -(25.0 - 12.5) * 40  # 40 qty * 12.5 risk = -500


def test_hero_zero_chronological_sl_before_target():
    """Verify that if Stop Loss is hit first, subsequent price rises cannot trigger Target 1."""
    candidate = {
        "symbol": "SENSEX",
        "option_symbol": "SENSEX26O2273000PE",
        "strike": 73000.0,
        "option_type": "PE",
        "entry_price": 20.0,
        "t1": 40.0,
        "t2": 80.0,
        "sl": 10.0,
        "lot_size": 20,
        "recommended_qty": 2,
    }

    class MockKiteSeq:
        def historical_data(self, token, from_dt, to_dt, interval):
            return [
                # Candle 1: dips to 8.0 (SL 10.0 pierced!)
                {"date": datetime(2026, 10, 22, 15, 10), "open": 20.0, "high": 22.0, "low": 8.0, "close": 9.0},
                # Candle 2: subsequent rally to 45.0 (T1) after already being stopped out
                {"date": datetime(2026, 10, 22, 15, 20), "open": 15.0, "high": 45.0, "low": 14.0, "close": 42.0},
            ]

    instruments = [{"tradingsymbol": "SENSEX26O2273000PE", "instrument_token": 999111}]
    ev = evaluate_candidate_performance(candidate, MockKiteSeq(), datetime(2026, 10, 22, 15, 5), instruments)

    assert ev["sl_hit"] is True
    assert ev["t1_hit"] is False, "Must NOT trigger T1 if trade was already stopped out"
    assert "STOP LOSS" in ev["outcome"]
    assert ev["pnl"] == -(20.0 - 10.0) * 40


def test_hero_zero_t1_sells_all_no_runner():
    """T1 sells all 130 shares at 2x; a later drop below cost changes nothing."""
    candidate = {
        "symbol": "NIFTY",
        "option_symbol": "NIFTY26OCT22800CE",
        "strike": 22800.0,
        "option_type": "CE",
        "entry_price": 20.0,
        "t1": 40.0,
        "t2": 80.0,
        "sl": None,
        "no_stop": True,
        "lot_size": 65,
        "recommended_qty": 2,
    }

    class MockKiteRunner:
        def historical_data(self, token, from_dt, to_dt, interval):
            return [
                {"date": datetime(2026, 10, 27, 15, 12), "open": 20.0, "high": 45.0, "low": 19.0, "close": 42.0},
                {"date": datetime(2026, 10, 27, 15, 22), "open": 35.0, "high": 36.0, "low": 18.0, "close": 19.0},
            ]

    instruments = [{"tradingsymbol": "NIFTY26OCT22800CE", "instrument_token": 888222}]
    ev = evaluate_candidate_performance(candidate, MockKiteRunner(), datetime(2026, 10, 27, 15, 10), instruments)

    assert ev["t1_hit"] is True
    assert ev["t2_hit"] is False
    assert ev["sl_hit"] is False
    assert ev["runner_be_hit"] is False
    assert ev["pnl"] == (40.0 - 20.0) * 130
    assert ev["pnl_pct"] == 100.0


def test_nifty_no_stop_holds_through_dip_to_settlement():
    """NIFTY alert without a stop: a -60% dip does not stop it out; it settles at the last price."""
    candidate = {
        "symbol": "NIFTY", "option_symbol": "NIFTY26D2225900PE", "strike": 25900.0, "option_type": "PE",
        "entry_price": 30.0, "t1": 60.0, "t2": 120.0, "sl": None, "no_stop": True, "lot_size": 65, "recommended_qty": 2,
    }

    class MockKiteDip:
        def historical_data(self, token, from_dt, to_dt, interval):
            return [
                {"date": datetime(2026, 12, 22, 14, 40), "open": 30.0, "high": 31.0, "low": 12.0, "close": 14.0},
                {"date": datetime(2026, 12, 22, 15, 29), "open": 30.0, "high": 42.0, "low": 29.0, "close": 41.0},
            ]

    instruments = [{"tradingsymbol": "NIFTY26D2225900PE", "instrument_token": 777333}]
    ev = evaluate_candidate_performance(candidate, MockKiteDip(), datetime(2026, 12, 22, 14, 30), instruments)
    assert ev["sl_hit"] is False and ev["t1_hit"] is False
    assert ev["no_stop"] is True
    assert "EXPIRED" in ev["outcome"]
    assert ev["pnl"] == (41.0 - 30.0) * 130


def test_old_nifty_alert_with_stop_is_still_graded_with_its_stop():
    """Logs written before the change carry sl=50%: they keep that stop when re-graded."""
    candidate = {
        "symbol": "NIFTY", "option_symbol": "NIFTY26D2225900PE", "strike": 25900.0, "option_type": "PE",
        "entry_price": 30.0, "t1": 60.0, "t2": 120.0, "sl": 15.0, "lot_size": 65, "recommended_qty": 2,
    }

    class MockKiteDip:
        def historical_data(self, token, from_dt, to_dt, interval):
            return [{"date": datetime(2026, 12, 22, 14, 40), "open": 30.0, "high": 31.0, "low": 12.0, "close": 14.0}]

    instruments = [{"tradingsymbol": "NIFTY26D2225900PE", "instrument_token": 777334}]
    ev = evaluate_candidate_performance(candidate, MockKiteDip(), datetime(2026, 12, 22, 14, 30), instruments)
    assert ev["sl_hit"] is True and ev["pnl"] == -(30.0 - 15.0) * 130


if __name__ == "__main__":
    print("Running Hero-Zero test suite...")
    test_sensex_hero_zero_quality_strike_structure()
    print("  ✓ test_sensex_hero_zero_quality_strike_structure passed")
    test_nifty_hero_zero_quality_strike_structure()
    print("  ✓ test_nifty_hero_zero_quality_strike_structure passed")
    test_hero_zero_evaluation_target_hit()
    print("  ✓ test_hero_zero_evaluation_target_hit passed")
    test_hero_zero_evaluation_stop_loss()
    print("  ✓ test_hero_zero_evaluation_stop_loss passed")
    test_hero_zero_chronological_sl_before_target()
    print("  ✓ test_hero_zero_chronological_sl_before_target passed")
    test_hero_zero_t1_sells_all_no_runner()
    print("  ✓ test_hero_zero_t1_sells_all_no_runner passed")
    print("Hero-Zero tests passed")
