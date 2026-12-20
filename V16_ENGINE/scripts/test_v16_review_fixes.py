"""Tests for the 19-Dec-2026 V16 review fixes: holiday exit, charges, emergency label, restart helpers."""
import json
import subprocess
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT as engine
import v16_rules as rules

IST = ZoneInfo("Asia/Kolkata")
GOOD = dict(aggregated_bias="BULLISH", confidence="MEDIUM", signal_quality="MODERATE")


class Telegram:
    configured = True

    def __init__(self):
        self.sent = []

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.sent.append((name, args, kwargs))
            return True
        return record


class ChargesAndExitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tg = Telegram()
        self.p = engine.PaperTradeManager(
            instrument="NIFTY", lot_size=65, reference_price=None, sl_points=18,
            target_points=None, csv_path=Path(self.tmp.name) / "t.csv", telegram_gui=self.tg)
        self.p.rules_version = "v16"
        self.p.include_charges = True
        self.now = datetime(2026, 12, 16, 11, 0, tzinfo=IST)

    def tearDown(self):
        self.tmp.cleanup()

    def _open(self, premium=150.0):
        p = self.p
        p.current_trade_id = 1
        p.position, p.entry_price, p.entry_mode, p.original_signal = "LONG", premium, "NORMAL", "BULLISH"
        p.trade_entry_date = date(2026, 12, 16)
        p.option_expiry_date = date(2026, 12, 22)
        p.option_type, p.option_strike, p.option_symbol = "CE", 25700, "NIFTY26D2225700CE"
        p.entry_time = self.now.strftime("%Y-%m-%d %H:%M:%S")
        p.v14_peak_option = premium
        for name in ("v14_tier1_active", "v14_tier2_active", "v14_trailing_active", "v14_breakeven_active"):
            setattr(p, name, False)
        p.v14_trailing_sl = None
        rules.setup_risk(p, premium, GOOD)
        return p

    def test_charges_match_zerodha_model(self):
        self.assertAlmostEqual(engine.option_round_trip_charges(150, 165, 65), 72.07, places=2)
        self.assertEqual(engine.option_round_trip_charges(0, 165, 65), 0.0)

    def test_close_books_net_pnl_per_lot(self):
        self._open(150)
        self.p.close_active_position(165.0, "TARGET")
        self.assertAlmostEqual(self.p.daily_pnl, 15 * 65 - 72.07, places=2)
        exit_msg = [a for n, a, k in self.tg.sent if n == "trade_exit"][-1][0]
        self.assertAlmostEqual(exit_msg["charges"], 72.07, places=2)
        self.assertEqual(exit_msg["quantity"], 65)

    def test_loss_streak_counts_option_points_not_charges(self):
        self._open(150)
        self.p.close_active_position(150.5, "V16_STAGNATION")   # +0.5 pts, negative after charges
        self.assertLess(self.p.daily_pnl, 0)
        self.assertEqual(self.p.v149_consecutive_losses, 0)
        self.assertFalse(self.p.v149_trading_locked)

    def test_gap_through_stop_is_labelled_emergency(self):
        p = self._open(150)
        deep = p.v14_emergency_sl - 1
        self.assertEqual(rules.should_exit(p, deep, 25000, GOOD, self.now)[1], "V16_EMERGENCY_SL")
        self.assertEqual(rules.should_exit(p, p.stop_loss, 25000, GOOD, self.now)[1], "V16_STOP")


class SessionTests(unittest.TestCase):
    def test_trading_day(self):
        self.assertFalse(engine.is_trading_day(date(2026, 12, 19)))   # Saturday
        self.assertFalse(engine.is_trading_day(date(2026, 12, 25)))   # Christmas
        self.assertTrue(engine.is_trading_day(date(2026, 12, 22)))

    def test_reload_token_only_when_changed(self):
        client = mock.Mock(access_token="old")
        with mock.patch.object(engine, "resolve_zerodha_credentials", return_value=("k", "new")):
            self.assertTrue(engine.reload_kite_access_token(client))
        client.set_access_token.assert_called_once_with("new")
        client = mock.Mock(access_token="same")
        with mock.patch.object(engine, "resolve_zerodha_credentials", return_value=("k", "same")):
            self.assertFalse(engine.reload_kite_access_token(client))
        self.assertFalse(engine.reload_kite_access_token(None))

    def test_holiday_run_exits_before_starting_stage9(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.json"
            cfg.write_text(json.dumps({"trading": {"lot_size": 65}, "paper_trading": {"include_charges": True},
                                       "strategy": {"rules_version": "v16"}}), encoding="utf-8")
            args, unknown = engine.build_arg_parser().parse_known_args(["--config-path", str(cfg)])
            tg = Telegram()
            with mock.patch.object(engine, "is_trading_day", return_value=False), \
                    mock.patch.object(engine, "cleanup_old_runtime_files", return_value=[]), \
                    mock.patch.object(engine, "install_stage10_daily_logging"), \
                    mock.patch.object(engine.atexit, "register"), \
                    mock.patch.object(engine, "get_telegram_gui", return_value=tg), \
                    mock.patch.object(engine, "acquire_stage10_process_lock") as lock, \
                    mock.patch.object(subprocess, "Popen") as popen:
                self.assertEqual(engine.run_stage10(args, unknown), 0)
            popen.assert_not_called()
            lock.assert_not_called()
            self.assertIn("market_status", [n for n, a, k in tg.sent])


if __name__ == "__main__":
    unittest.main()
