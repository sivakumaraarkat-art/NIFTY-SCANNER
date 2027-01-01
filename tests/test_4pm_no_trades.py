"""The 4 PM summary says so, and why, on a day without a paper trade."""
from datetime import datetime

import pytest

from src.scanners import daily_4pm_intraday_summary as D
from src.scanners import run_options_intraday_scan_powerful_sl as scan

DAY = datetime.now(D.IST).strftime("%Y%m%d")
LOG = f"""[DAILY TRADING DISCIPLINE STATUS]
🛡️ [MIN MOVE] Skipped, moved less than 4% in the trade's direction: IOC, TRENT
   🔴 BEARISH (Targeting PE): SYRMA, KAYNES, LAURUSLABS
⚠️ SKIPPED: SYRMA SYRMA26DEC1580PE bid-ask spread too wide (5.7% > 2.5%). Slippage risk.
⚠️ SKIPPED: LAURUSLABS LAURUSLABS27JAN2660PE overextended impulse (+91.8% from open, at 99.2% of day high). Mean-reversion risk.
🛡️ HIGH IV FILTER: Skipping KAYNES PE - IV 64.2% too high without strong regime alignment
✅ Execution log saved: /x/logs/intraday_scan_powerful_sl_{DAY}_102020.json
"""


@pytest.fixture
def day(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(D, "LOG_DIR", tmp_path)
    monkeypatch.setattr(D, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(D, "SCAN_LOG", tmp_path / "cron.log")
    monkeypatch.setattr(D, "send_telegram_message", lambda m: sent.append(m) or True)
    monkeypatch.setattr(scan, "is_trading_day", lambda: True)
    (tmp_path / "cron.log").write_text(LOG, encoding="utf-8")
    (tmp_path / f"intraday_scan_powerful_sl_{DAY}_102020.json").write_text("{}")
    return tmp_path, sent


def test_reasons_are_given_in_plain_words(day):
    D.main()
    text = day[1][0]
    assert "NO TRADES TODAY" in text and "1 scan ran" in text
    assert "<b>SYRMA</b> PE: bid-ask spread too wide (5.7% &gt; 2.5%)" in text
    assert "<b>KAYNES</b> PE: option volatility too high (IV 64.2%)" in text
    assert "<b>LAURUSLABS</b> PE: option had already run up\n" in text and "2 stocks moved less than 4%" in text


def test_missing_scan_and_missing_log_are_said(day):
    (day[0] / "cron.log").unlink()
    D.main()
    assert "reasons could not be read" in day[1][0]
    next(day[0].glob("intraday_scan*")).unlink()
    D.main()
    assert "No scan ran today" in day[1][1]


def test_holiday_is_silent(day, monkeypatch):
    monkeypatch.setattr(scan, "is_trading_day", lambda: False)
    D.main()
    assert day[1] == []


def test_a_day_with_trades_keeps_the_old_message(day, monkeypatch):
    monkeypatch.setattr(D, "render_report", lambda: "old report")
    D.main()
    assert day[1] == ["old report"]
