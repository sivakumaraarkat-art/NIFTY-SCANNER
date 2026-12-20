"""Tests for the gap-report fixes B1, B5, B6, C2 and C4. Offline, no broker."""
import csv
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT as engine

IST = ZoneInfo("Asia/Kolkata")


class Telegram:
    def __init__(self):
        self.sent = []

    def send(self, text, *a, **k):
        self.sent.append(text)
        return True

    def __getattr__(self, name):
        return lambda *a, **k: True


class FakeKite:
    def __init__(self):
        self.access_token = "old"

    def set_access_token(self, token):
        self.access_token = token


def make(folder, tg=None):
    return engine.PaperTradeManager(
        instrument="NIFTY", lot_size=1, reference_price=None, sl_points=18,
        target_points=None, csv_path=Path(folder) / "trades.csv", telegram_gui=tg or Telegram())


def open_trade(p, premium=150.0):
    p.position, p.entry_price, p.entry_mode = "LONG", premium, "NORMAL"
    p.current_trade_id = "T-1"
    p.option_strike, p.option_type, p.option_symbol = 26000, "CE", "NIFTY26DEC26000CE"
    p.option_expiry_date = date(2026, 12, 22)
    p.entry_time = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    p.trade_entry_date = datetime.now(IST).date()
    p.original_signal = "BULLISH"
    p.stop_loss, p.target = premium - 18, premium + 30
    p.v14_initial_risk_points = 18.0
    p.v14_emergency_sl = premium - 24.3
    p.v14_peak_option = premium
    return p


class GapFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tg = Telegram()
        self.p = make(self.tmp.name, self.tg)

    def tearDown(self):
        self.tmp.cleanup()

    # --- B1 ---------------------------------------------------------------
    def test_missing_prices_alert_once_then_restore(self):
        p = open_trade(self.p)
        p.option_check_interval_seconds = 0
        t0 = datetime(2026, 12, 18, 11, 0, tzinfo=IST)
        engine.LAST_OPTION_LTP_ERROR = "ReadTimeout: timed out"
        with mock.patch.object(engine, "get_option_ltp", return_value=(None, None)):
            for i in range(8):
                p.monitor_open_position_fast(FakeKite(), t0 + timedelta(seconds=4 * i))
        alerts = [m for m in self.tg.sent if "OPTION PRICE MISSING" in m]
        self.assertEqual(len(alerts), 1)
        self.assertIn("NOT being checked", alerts[0])
        with mock.patch.object(engine, "get_option_ltp", return_value=("S", 151.0)), \
                mock.patch.object(engine, "get_nifty_spot_ltp", return_value=None):
            p.monitor_open_position_fast(FakeKite(), t0 + timedelta(seconds=60))
        self.assertTrue(any("RESTORED" in m for m in self.tg.sent))
        self.assertEqual(p.option_price_fail_count, 0)

    def test_token_error_reloads_token_from_file(self):
        p = open_trade(self.p)
        p.option_check_interval_seconds = 0
        kite = FakeKite()
        engine.LAST_OPTION_LTP_ERROR = "TokenException: Incorrect `api_key` or `access_token`."
        with mock.patch.object(engine, "get_option_ltp", return_value=(None, None)), \
                mock.patch.object(engine, "resolve_zerodha_credentials", return_value=("k", "fresh")):
            p.monitor_open_position_fast(kite, datetime(2026, 12, 18, 11, 0, tzinfo=IST))
        self.assertEqual(kite.access_token, "fresh")

    def test_cutoff_closes_at_last_known_price_after_1528(self):
        p = open_trade(self.p)
        p.last_option_ltp = 141.5
        p.last_option_ltp_time = datetime(2026, 12, 18, 15, 10, tzinfo=IST)

        class Late(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 18, 15, 29, tzinfo=IST)

        with mock.patch.object(engine, "datetime", Late), \
                mock.patch.object(engine, "get_option_ltp", return_value=(None, None)), \
                mock.patch.object(engine.time, "sleep", lambda s: None):
            self.assertTrue(p.market_close_position(FakeKite(), reason="MARKET_CUTOFF"))
        self.assertIsNone(p.position)
        rows = list(csv.reader(open(p.csv_path, encoding="utf-8")))
        close = [r for r in rows if "CLOSE" in r][-1]
        self.assertIn("MARKET_CUTOFF_LAST_KNOWN_PRICE", close)
        self.assertIn("141.5", close)

    # --- B5 ---------------------------------------------------------------
    def test_failed_journal_write_counts_loss_once_and_flushes_later(self):
        p = open_trade(self.p)
        real_open = Path.open
        calls = {"n": 0}

        def flaky(self_path, *a, **k):
            if self_path == p.csv_path and a and a[0] == "a" and calls["n"] == 0:
                calls["n"] += 1
                raise PermissionError("file is open in Excel")
            return real_open(self_path, *a, **k)

        with mock.patch.object(Path, "open", flaky):
            self.assertIsNotNone(p.close_active_position(140.0, "STOP_LOSS"))
        self.assertIsNone(p.position)
        self.assertEqual(p.v149_consecutive_losses, 1)
        self.assertEqual(len(p.pending_journal_rows), 1)
        self.assertIsNone(p.close_active_position(139.0, "STOP_LOSS"))  # nothing left to close
        self.assertEqual(p.v149_consecutive_losses, 1)
        p._log_event("NOTE", "", "", "", "", "", "", "", "", "", "", "", "", "", "flush")
        self.assertEqual(p.pending_journal_rows, [])
        rows = list(csv.reader(open(p.csv_path, encoding="utf-8")))
        self.assertEqual(sum(1 for r in rows if "CLOSE" in r), 1)

    # --- B6 ---------------------------------------------------------------
    def test_restart_restores_full_trade_state(self):
        p = open_trade(self.p)
        p._log_event("OPEN", "LONG", 150.0, "", "", p.stop_loss, p.target, "ENTRY",
                     "BULLISH", "", "", "", "", "", "ENTRY_MODE=NORMAL", trade_id="T-1",
                     entry_time=p.entry_time)
        p.stop_loss, p.v14_tier2_active, p.v14_peak_option = 160.0, True, 168.0
        p.v14_trailing_sl, p.last_option_ltp = 160.0, 166.0
        self.assertTrue(p._save_trade_state(force=True))
        q = make(self.tmp.name)
        self.assertEqual(q.current_trade_id, "T-1")
        self.assertEqual(q.stop_loss, 160.0)
        self.assertTrue(q.v14_tier2_active)
        self.assertEqual(q.v14_peak_option, 168.0)
        self.assertEqual(q.v14_initial_risk_points, 18.0)
        self.assertAlmostEqual(q.v14_emergency_sl, 125.7)
        self.assertEqual(q.option_expiry_date, date(2026, 12, 22))
        q.close_active_position(165.0, "TEST")
        self.assertFalse(q._trade_state_path().exists())

    def test_stale_trade_next_day_is_marked_at_last_price(self):
        p = open_trade(self.p)
        p.entry_time = "2026-12-01 11:00:00"
        p.trade_entry_date = date(2026, 12, 1)
        p.last_option_ltp = 131.0
        p._log_event("OPEN", "LONG", 150.0, "", "", p.stop_loss, p.target, "ENTRY",
                     "BULLISH", "", "", "", "", "", "ENTRY_MODE=NORMAL", trade_id="T-1",
                     entry_time=p.entry_time)
        p._save_trade_state(force=True)
        make(self.tmp.name)
        rows = list(csv.DictReader(open(p.csv_path, encoding="utf-8")))
        expired = [r for r in rows if r["event"] == "EXPIRED"][-1]
        self.assertEqual(float(expired["pnl"]), -19.0)
        self.assertIn("MARKED_AT_LAST_KNOWN_PRICE", expired["notes"])

    # --- C2 ---------------------------------------------------------------
    def test_detected_spike_is_written_and_notified(self):
        p = self.p
        t0 = datetime(2026, 12, 18, 11, 0, tzinfo=IST)
        with mock.patch.object(engine, "is_spike_monitoring_allowed", lambda *a: True):
            for i, price in enumerate((26000, 26010, 26020, 26035)):
                res = p.detect_spike(price, t0 + timedelta(seconds=40 * i))
            self.assertTrue(res[0])
            self.assertTrue(p._handle_spike_event(res))
            self.assertFalse(p._handle_spike_event(res))  # duplicate within 30 s
        rows = list(csv.DictReader(open(p.csv_path, encoding="utf-8")))
        self.assertEqual(sum(1 for r in rows if r["event"] == "SPIKE_ALERT"), 1)

    # --- B9 ---------------------------------------------------------------
    def test_holiday_warning_for_missing_year(self):
        f = Path(self.tmp.name) / "h.json"
        f.write_text('{"holidays": [{"date": "2026-01-26", "name": "Republic Day"}]}', encoding="utf-8")
        with mock.patch.object(engine, "MARKET_HOLIDAYS_PATH", f):
            self.assertIsNone(engine.holiday_calendar_warning(2026))
            self.assertIn("NO 2027 DATES", engine.holiday_calendar_warning(2027))
            f.write_text("{broken", encoding="utf-8")
            self.assertIn("UNREADABLE", engine.holiday_calendar_warning(2026))

    # --- C4 ---------------------------------------------------------------
    def test_reversal_counter_resets_on_close(self):
        p = open_trade(self.p)
        p.v149_context_exit_count = 1
        p.close_active_position(155.0, "TEST")
        self.assertEqual(p.v149_context_exit_count, 0)


if __name__ == "__main__":
    unittest.main()
