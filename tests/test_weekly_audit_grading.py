"""Weekly audit: no result is not a win, stocks exit at the next open, holidays are skipped (24-Dec-2026)."""
import json
import sys
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import pandas  # noqa: F401
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with mock.patch.object(sys, "platform", "linux"):      # the scanners re-wrap stdout on Windows, which breaks pytest
    from src.scanners import generate_weekly_audit as audit  # noqa: E402
    from src.scanners import intraday_trade_monitor as monitor  # noqa: E402
    from src.scanners import weekend_backtest_engine as engine  # noqa: E402


class Kite:
    """Traded on 28-Dec only: opens at 9, spikes to 30 later (the old report called that a target hit)."""

    def historical_data(self, token, start, end, interval):
        return [{"date": datetime(2026, 12, 28, 9, 15 + i), "open": o, "high": h, "low": 8.0, "close": o}
                for i, (o, h) in enumerate([(9.0, 9.5), (20.0, 30.0)])]


@pytest.fixture
def logs(monkeypatch, tmp_path):
    monkeypatch.setattr(engine, "SIGNAL_LOG_DIR", tmp_path)
    monkeypatch.setattr(engine, "print", lambda *a, **k: None, raising=False)   # emoji vs the Windows console
    monkeypatch.setattr(monitor, "LOG_DIR", tmp_path)
    monkeypatch.setattr(monitor, "STATE_FILE", tmp_path / "state.json")
    (tmp_path / "btst_alert_batch_20261224.json").write_text(json.dumps({"selected_candidates": [{
        "symbol": "CIPLA", "option_symbol": "CIPLA26DEC1550CE", "strike": 1550, "option_type": "CE", "instrument_token": 1,
        "entry_price": 10.0, "powerful_sl": 8.5, "t1": 12.0, "t2": 14.0, "recommended_qty": 1, "lot_size": 100}]}))
    return tmp_path


def test_christmas_batch_is_pending_on_friday_and_not_a_win(logs):
    rows = audit.collect_rows(Kite(), [], date(2026, 12, 25))
    assert [r["Audit Status"] for r in rows] == [audit.NOT_YET]
    s = audit.summarize(rows)
    assert (s["graded"], s["wins"], s["net"], s["ungraded"]) == (0, 0, 0, 1)


def test_christmas_batch_is_graded_once_in_the_next_report_at_the_open(logs):
    rows = audit.collect_rows(Kite(), [], date(2027, 1, 1))
    assert len(rows) == 1 and rows[0]["Actual Exit (₹)"] == 9.0 and rows[0]["Net P&L (₹)"] < -100
    assert audit.summarize(rows)["wins"] == 0
    assert audit.collect_rows(Kite(), [], date(2027, 1, 8)) == []


def test_no_price_data_is_not_counted(logs):
    class Empty:
        def historical_data(self, *a):
            return []
    s = audit.summarize(audit.collect_rows(Empty(), [], date(2027, 1, 1)))
    assert s["graded"] == 0 and s["ungraded"] == 1


def test_next_trading_day_skips_christmas_and_the_weekend():
    assert audit.next_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)
