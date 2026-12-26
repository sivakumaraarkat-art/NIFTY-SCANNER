"""Weekend backtest grades the alerts actually sent, with the live exit rules (20-Dec-2026)."""
import json
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src" / "scanners")]

from src.scanners import weekend_backtest_engine as engine  # noqa: E402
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


class FakeKite:
    """TITAN trades on Monday 21 Dec at 11; every other contract has expired."""
    def __init__(self, bars=MONDAY):
        self.bars = bars

    def historical_data(self, *a, **k):
        return self.bars

    def instruments(self, exchange):
        return [{"tradingsymbol": "TITANCE", "instrument_token": 1}] if exchange == "NFO" else []


def batch_file(tmp_path, monkeypatch, day="20261218"):
    monkeypatch.setattr(engine, "SIGNAL_LOG_DIR", tmp_path)
    monkeypatch.setattr(engine, "BTST_PENDING", [])
    monkeypatch.setattr(engine, "FETCH_FAILURES", [])
    (tmp_path / f"btst_alert_batch_{day}.json").write_text(json.dumps({"selected_candidates": [
        {"symbol": "TITAN", "option_symbol": "TITANCE", "option_type": "CE", "entry_price": 10, "sl": 8.5,
         "recommended_qty": 1, "lot_size": 100}]}))


def test_last_batch_before_the_week_is_carried_over(tmp_path, monkeypatch):
    batch_file(tmp_path, monkeypatch)
    assert engine.carried_btst_day(datetime(2026, 12, 21)) == datetime(2026, 12, 18)
    assert engine.carried_btst_day(datetime(2026, 12, 18)) is None
    trade, = engine.simulate_btst_day(FakeKite(), FakeKite().instruments("NFO"), datetime(2026, 12, 18))
    assert trade["exit_date"] == "2026-12-21" and trade["gross_pnl"] == 100


def test_unsold_batch_is_pending_not_a_download_failure(tmp_path, monkeypatch):
    batch_file(tmp_path, monkeypatch)
    assert engine.simulate_btst_day(FakeKite([SAME_DAY]), FakeKite().instruments("NFO"), datetime(2026, 12, 18)) == []
    assert engine.BTST_PENDING == ["TITANCE 18-Dec"] and engine.FETCH_FAILURES == []
    assert engine.save_btst_grades(FakeKite([SAME_DAY]), datetime(2026, 12, 18)) == 0
    assert not engine.btst_result_path(datetime(2026, 12, 18)).exists()


def test_saved_grade_is_used_after_the_contract_expired(tmp_path, monkeypatch):
    batch_file(tmp_path, monkeypatch)
    day = datetime(2026, 12, 18)
    assert engine.save_btst_grades(FakeKite(), day) == 1
    trade, = engine.simulate_btst_day(None, [], day)          # no broker, contract gone
    assert trade["exit_price"] == 11 and engine.FETCH_FAILURES == []
