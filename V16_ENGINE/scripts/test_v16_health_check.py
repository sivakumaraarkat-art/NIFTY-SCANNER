import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import v16_health_check as H

IST = ZoneInfo("Asia/Kolkata")
# A minimal healthy session log: Stage 8 header plus recent option-chain tables.
HEALTHY_LOG = ("User ID : XX0000\nStatus  : CONNECTED\n"
               + "OPTION OI / PRICE ACTION\n   CE    25500     253.45 ...\n" * 8)


@pytest.fixture
def stage(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(H, "STAGE", tmp_path)
    monkeypatch.setattr(H, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(H, "STATE_DIR", tmp_path / "logs" / "health")
    (tmp_path / "market_holidays.json").write_text('{"holidays": [{"date": "2026-12-25", "name": "Christmas"}]}')
    return tmp_path


def write_log(stage, day="20261222", text=None, age_s=10, now=None):
    p = stage / "logs" / f"stage10_output_{day}.log"
    p.write_text(text if text is not None else HEALTHY_LOG,
                 encoding="utf-8")
    t = (now.timestamp() if now else time.time()) - age_s
    os.utime(p, (t, t))
    return p


def at(hm):
    h, m = map(int, hm.split(":"))
    return datetime(2026, 12, 22, h, m, tzinfo=IST)      # a Monday


def test_healthy_session_has_no_problems(stage):
    write_log(stage, now=at("10:00"))
    assert H.run_checks(at("10:00"), running=True) == []


def test_engine_not_running(stage):
    write_log(stage, now=at("10:00"))
    assert "V16 engine is NOT running" in H.run_checks(at("10:00"), running=False)


def test_no_log_means_start_failed(stage):
    probs = H.run_checks(at("09:05"), running=False)
    assert any("did not happen" in p for p in probs)


def test_stuck_log(stage):
    write_log(stage, now=at("11:00"), age_s=900)
    assert any("not updated for 15 min" in p for p in H.run_checks(at("11:00"), running=True))


def test_kite_not_connected(stage):
    write_log(stage, now=at("09:05"), text="Downloading NFO instruments...\nlogin failed\n")
    assert any("Kite not connected" in p for p in H.run_checks(at("09:05"), running=True))


def test_chain_rejected(stage):
    text = "Status  : CONNECTED\n" + "[x] OPTION CHAIN REJECTED | CE quotes 0/11\n" * 6
    write_log(stage, now=at("10:00"), text=text)
    assert any("rejected 6x" in p for p in H.run_checks(at("10:00"), running=True))


def test_no_chain_before_0916_is_fine(stage):
    write_log(stage, now=at("09:05"), text="Status  : CONNECTED\n")
    assert H.run_checks(at("09:05"), running=True) == []


def test_weekend_and_holiday_are_silent(stage):
    assert H.is_trading_day(datetime(2026, 12, 20).date()) is False      # Sunday
    assert H.is_trading_day(datetime(2026, 12, 25).date()) is False      # holiday in file
    assert H.is_trading_day(datetime(2026, 12, 22).date()) is True


def test_alerts_once_then_recovery(stage, monkeypatch):
    sent = []
    monkeypatch.setattr(H, "send", lambda text, dry: sent.append(text) or True)
    for hm, running in (("10:00", False), ("11:00", False), ("12:00", True)):
        write_log(stage, now=at(hm))
        monkeypatch.setattr("sys.argv", ["x", "--now", at(hm).strftime("%Y-%m-%d %H:%M"),
                                         "--assume-running", "yes" if running else "no"])
        H.main()
    assert sum("HEALTH ALERT" in s for s in sent) == 1        # not repeated at 11:00
    assert sum("recovered" in s for s in sent) == 1
    assert sum("V16 healthy" in s for s in sent) == 1
