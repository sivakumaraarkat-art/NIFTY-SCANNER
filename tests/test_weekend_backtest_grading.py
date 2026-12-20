"""Weekend backtest grades the alerts actually sent, with the live exit rules (20-Dec-2026)."""
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src" / "scanners")]

from src.scanners.weekend_backtest_engine import grade_btst_candidate  # noqa: E402


def bar(ts, o, h, l, c):
    return {"date": datetime.fromisoformat(ts), "open": o, "high": h, "low": l, "close": c}


SCAN = date(2026, 12, 18)          # Friday
SAME_DAY = bar("2026-12-18 15:20", 10, 30, 1, 20)          # must be ignored
MONDAY = [bar("2026-12-21 09:15", 11, 12, 8, 9), bar("2026-12-21 09:16", 9, 20, 7, 19)]


def test_stock_sold_at_monday_open_after_weekend():
    res = grade_btst_candidate({"symbol": "TITAN", "entry_price": 10, "sl": 8.5}, [SAME_DAY] + MONDAY, SCAN)
    assert res["exit_reason"] == "SOLD_AT_OPEN" and res["exit_price"] == 11
    assert res["exit_day"] == date(2026, 12, 21)


def test_index_gap_through_stop_fills_at_open():
    c = {"symbol": "NIFTY", "entry_price": 100, "powerful_sl": 85, "t1": 125, "t2": 150}
    res = grade_btst_candidate(c, [bar("2026-12-21 09:15", 80, 90, 70, 88)], SCAN)
    assert res["exit_reason"] == "GAP_THROUGH_SL" and res["exit_price"] == 80


def test_index_stop_first_when_bar_hits_both():
    c = {"symbol": "NIFTY", "entry_price": 100, "powerful_sl": 85, "t1": 125, "t2": 150}
    res = grade_btst_candidate(c, [bar("2026-12-21 09:15", 100, 160, 80, 120)], SCAN)
    assert res["exit_reason"] == "SL_HIT" and res["exit_price"] == 85


def test_index_flat_at_1100_and_no_next_session():
    c = {"symbol": "NIFTY", "entry_price": 100, "powerful_sl": 85, "t1": 125, "t2": 150}
    bars = [bar("2026-12-21 09:15", 100, 110, 95, 104), bar("2026-12-21 10:59", 104, 112, 96, 107),
            bar("2026-12-21 11:30", 107, 200, 100, 190)]
    res = grade_btst_candidate(c, bars, SCAN)
    assert res["exit_reason"] == "FLAT_1100" and res["exit_price"] == 107
    assert grade_btst_candidate(c, [SAME_DAY], SCAN) is None
