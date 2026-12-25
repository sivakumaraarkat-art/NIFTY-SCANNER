"""The daily 3-stop limit must count a stop the 2-minute monitor has not saved yet (24-Dec-2026, 12:50 scan)."""
import json
from datetime import datetime, timedelta

import pytest

from src.scanners import intraday_trade_monitor as monitor
from src.scanners import run_options_intraday_scan_powerful_sl as scan

DAY = "20261224"
NOW = datetime(2026, 12, 24, 12, 50, 1, tzinfo=monitor.IST)


class Kite:
    def __init__(self, stop_at=None, fail=False):
        self.stop_at, self.fail = stop_at, fail

    def instruments(self, _):
        return [{"tradingsymbol": f"S{i}26DEC100CE", "instrument_token": i} for i in range(3)]

    def historical_data(self, token, start, end, interval):
        if self.fail:
            raise TimeoutError("no data")
        out, t = [], start.replace(second=0, microsecond=0) + timedelta(minutes=1)
        while t < end:
            low = 80 if self.stop_at and t >= self.stop_at else 100
            out.append({"date": t, "open": 100, "high": 101, "low": low, "close": 100})
            t += timedelta(minutes=1)
        return out


@pytest.fixture
def logs(tmp_path, monkeypatch):
    cands = [{"symbol": f"S{i}", "option_symbol": f"S{i}26DEC100CE", "strike": 100, "option_type": "CE", "entry_price": 100,
              "t1": 118, "t2": 130, "powerful_sl": 86, "recommended_qty": 1, "lot_size": 10} for i in range(3)]
    (tmp_path / f"intraday_scan_powerful_sl_{DAY}_115016.json").write_text(json.dumps(
        {"execution": {"timestamp": "2026-12-24T11:50:16"}, "candidates": cands}), encoding="utf-8")
    monkeypatch.setattr(monitor, "LOG_DIR", tmp_path)
    monkeypatch.setattr(monitor, "STATE_FILE", tmp_path / "intraday_trade_state.json")
    trades = monitor.load_signals(DAY)
    for k in list(trades)[:2]:
        trades[k].update(status="CLOSED", close_reason="SL_HIT", close_price=86)
    monitor.STATE_FILE.write_text(json.dumps({"trades": trades}), encoding="utf-8")
    return tmp_path


def count(logs, kite):
    return scan.get_today_intraday_trade_stats(logs, DAY, scan.refresh_trade_state(kite, DAY, NOW))


def test_unsaved_third_stop_is_counted_and_file_untouched(logs):
    before = monitor.STATE_FILE.read_bytes()
    assert scan.get_today_intraday_trade_stats(logs, DAY)["sl_hits"] == 2
    stats = count(logs, Kite(stop_at=NOW.replace(minute=48, second=0)))
    assert stats["sl_hits"] == 3 and stats["open_options"] == []
    assert monitor.STATE_FILE.read_bytes() == before


def test_open_trade_without_a_stop_is_not_counted(logs):
    stats = count(logs, Kite())
    assert stats["sl_hits"] == 2 and stats["open_options"] == ["S226DEC100CE"]


def test_no_kite_or_no_candles_keeps_the_saved_count(logs, capsys):
    assert count(logs, None)["sl_hits"] == 2
    assert count(logs, Kite(fail=True))["sl_hits"] == 2
    assert "No candles for S226DEC100CE" in capsys.readouterr().out


def test_scan_stops_before_looking_for_trades(monkeypatch, capsys):
    today = datetime.now().strftime("%Y%m%d")
    state = {"trades": {f"X{i}": {"trade_date": today, "status": "CLOSED", "close_reason": "SL_HIT", "symbol": f"X{i}"} for i in range(3)}}
    monkeypatch.setattr(scan.sys, "argv", ["scan"])
    monkeypatch.setattr(scan, "cleanup_old_logs", lambda *a, **k: None)
    monkeypatch.setattr(scan, "is_trading_day", lambda *a: True)
    monkeypatch.setattr(scan.rules, "intraday_entry_allowed", lambda t: True)
    monkeypatch.setattr(scan, "get_kite_client", lambda: object())
    monkeypatch.setattr(scan, "refresh_trade_state", lambda *a: state)
    monkeypatch.setattr(scan, "get_nfo_instruments", lambda k: pytest.fail("scan went on after 3 stops"))
    scan.main()
    assert "CIRCUIT BREAKER ACTIVE" in capsys.readouterr().out
