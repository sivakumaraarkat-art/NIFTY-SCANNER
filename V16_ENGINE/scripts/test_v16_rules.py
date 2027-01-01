"""Offline tests for V16 (rules_version "v16"): V14.9 entries + premium-only exits."""
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT as engine
import v16_rules as rules

IST = ZoneInfo("Asia/Kolkata")
GOOD = dict(aggregated_bias="BULLISH", confidence="MEDIUM", signal_quality="MODERATE")
STRONG = dict(GOOD, confidence="HIGH", signal_quality="STRONG")


class Telegram:
    def __getattr__(self, name):
        return lambda *a, **k: True


class V16Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = engine.PaperTradeManager(
            instrument="NIFTY", lot_size=1, reference_price=None, sl_points=18,
            target_points=None, csv_path=Path(self.tmp.name) / "t.csv", telegram_gui=Telegram())
        self.p.rules_version = "v16"
        self.now = datetime(2026, 12, 16, 11, 0, tzinfo=IST)

    def tearDown(self):
        self.tmp.cleanup()

    def _open(self, premium=150.0, mode="NORMAL", report=GOOD, expiry=date(2026, 12, 22)):
        p = self.p
        p.position, p.entry_price, p.entry_mode, p.original_signal = "LONG", premium, mode, "BULLISH"
        p.trade_entry_date = date(2026, 12, 16)
        p.option_expiry_date = expiry
        p.entry_time = self.now.strftime("%Y-%m-%d %H:%M:%S")
        p.v14_peak_option = premium
        for name in ("v14_tier1_active", "v14_tier2_active", "v14_trailing_active", "v14_breakeven_active"):
            setattr(p, name, False)
        p.v14_trailing_sl = None
        rules.setup_risk(p, premium, report)
        return p

    def test_switch(self):
        self.assertTrue(rules.enabled(self.p))
        self.p.rules_version = "v14_9"
        self.assertFalse(rules.enabled(self.p))

    def test_unknown_versions_fall_back_to_v149(self):
        self.assertEqual(rules.normalize_version("V16"), "v16")
        self.assertEqual(rules.normalize_version(" v14_9 "), "v14_9")
        for old in ("v15", "v15_exits", "", None, "v17"):
            self.assertEqual(rules.normalize_version(old), "v14_9")

    def test_risk_is_share_of_premium(self):
        p = self._open(150)
        self.assertAlmostEqual(p.v14_initial_risk_points, 13.5)     # 9%
        self.assertAlmostEqual(p.stop_loss, 136.5)
        self.assertAlmostEqual(p.target - 150, 13.5 * 2.4)
        self.assertAlmostEqual(self._open(50).v14_initial_risk_points, 8.0)    # floor
        self.assertAlmostEqual(self._open(300).v14_initial_risk_points, 18.0)  # cap

    def test_log_shows_the_levels_the_trade_uses(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.p.current_trade_id = "1"
            self.p._v14_init_trade_state(25407.95, 193.95, GOOD, "BEARISH")
            p = self._open(193.95)
        text = out.getvalue()
        self.assertNotIn("V14 RISK SETUP", text)
        self.assertIn(f"SL={p.stop_loss:.2f}", text)
        self.assertIn("SL=176.49", text)
        self.assertIn("TARGET=235.84", text)

    def test_expiry_day_risk_and_strong_target(self):
        p = self._open(150, expiry=date(2026, 12, 16))
        self.assertTrue(p.v16_expiry_day)
        self.assertAlmostEqual(p.v14_initial_risk_points, 18.0)     # 12%
        p = self._open(150, report=STRONG)
        self.assertAlmostEqual(p.target - 150, 13.5 * 2.8)

    def test_scalp_gets_normal_risk_and_target(self):
        p = self._open(150, mode="SCALP")
        self.assertAlmostEqual(p.v14_initial_risk_points, 13.5)
        self.assertAlmostEqual(p.target - 150, 13.5 * 2.4)

    def test_stop_fires_at_1r_immediately_without_noise_band(self):
        p = self._open(150)
        hit = rules.should_exit(p, 150 - 13.5, 25000, GOOD, self.now + timedelta(seconds=5))
        self.assertEqual(hit, (True, "V16_STOP"))

    def test_no_structure_exit(self):
        p = self._open(150)
        p._v14_structure_levels = lambda *_: (25100.0, 25200.0)  # spot far below support
        for i in range(5):
            hit = rules.should_exit(p, 145, 24900, GOOD, self.now + timedelta(minutes=2 + i))
            self.assertFalse(hit[0])

    def test_opposite_bias_does_not_exit(self):
        p = self._open(150)
        for _ in range(3):
            p.stage9_report_sequence += 1
            self.assertFalse(rules.should_exit(p, 148, 25000, dict(GOOD, aggregated_bias="BEARISH"),
                                               self.now + timedelta(minutes=3))[0])

    def test_stagnation_after_20_minutes(self):
        p = self._open(150)
        self.assertFalse(rules.should_exit(p, 151, 25000, GOOD, self.now + timedelta(minutes=19))[0])
        self.assertEqual(rules.should_exit(p, 151, 25000, GOOD, self.now + timedelta(minutes=20)),
                         (True, "V16_STAGNATION"))

    def test_profit_lock_and_trailing(self):
        p = self._open(150)
        rules.should_exit(p, 150 + 13.5, 25000, GOOD, self.now + timedelta(minutes=1))
        self.assertAlmostEqual(p.v14_trailing_sl, 150 + 0.2 * 13.5)
        self.assertEqual(rules.should_exit(p, 150 + 2.0, 25000, GOOD, self.now + timedelta(minutes=2)),
                         (True, "V14_PROFIT_LOCK"))
        p = self._open(150)
        rules.should_exit(p, 150 + 3 * 13.5, 25000, GOOD, self.now + timedelta(minutes=1))
        self.assertTrue(p.v14_trailing_active)
        self.assertAlmostEqual(p.v14_trailing_sl, 150 + 3 * 13.5 - 0.8 * 13.5)

    def test_no_new_entries_from_1500(self):
        self.assertFalse(rules.blocks_entry(self.p, datetime(2026, 12, 16, 14, 59, tzinfo=IST)))
        self.assertTrue(rules.blocks_entry(self.p, datetime(2026, 12, 16, 15, 0, tzinfo=IST)))
        self.p.rules_version = "v14_9"
        self.assertFalse(rules.blocks_entry(self.p, datetime(2026, 12, 16, 15, 10, tzinfo=IST)))

    def test_v149_rules_untouched_when_switched_off(self):
        p = self.p
        p.rules_version = "v14_9"
        p.position, p.entry_price, p.entry_mode = "LONG", 150.0, "NORMAL"
        p.v14_initial_risk_points = 13.5
        p.v14_peak_option = 150.0
        p._v14_update_trailing(163.5)                      # +1R: V16 would lock at +0.2R
        self.assertNotAlmostEqual(p.v14_trailing_sl or 0.0, 150 + 0.2 * 13.5)

    def test_engine_has_no_v15_groww_or_hero_zero_switches(self):
        source = Path(engine.__file__).read_text(encoding="utf-8").lower()
        for word in ("v15_rules", "market_broker", "groww", "hero_zero_enabled", "v17_"):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
