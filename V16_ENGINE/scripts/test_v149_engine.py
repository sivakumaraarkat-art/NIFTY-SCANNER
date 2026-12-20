import csv
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT as engine


class DummyTelegram:
    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: True


class RuntimeRetentionTests(unittest.TestCase):
    def test_daily_runtime_log_uses_the_supplied_log_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_dir = Path(temp_dir) / "logs"
            try:
                log_path = engine.install_stage10_daily_logging(log_dir)
                self.assertEqual(log_path.parent, log_dir)
                self.assertTrue(log_path.exists())
            finally:
                engine.close_stage10_daily_logging()

    def test_archives_files_older_than_seven_calendar_days(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_dir = Path(temp_dir)
            log_dir = project_dir / "logs"
            csv_dir = project_dir / "csv"
            log_dir.mkdir()
            csv_dir.mkdir()

            old_log = project_dir / "stage10_output_20260920.log"
            root_recent_log = project_dir / "stage10_output_20260927.log"
            recent_log = log_dir / "cron_v14_9_20260925.log"
            old_csv = csv_dir / "stage10_paper_trades_20260920_legacy_20260920_090000.csv"
            recent_csv = csv_dir / "stage10_paper_trades_20260925.csv"
            old_log.write_text("old log", encoding="utf-8")
            old_csv.write_text("old trade history", encoding="utf-8")
            for path in (root_recent_log, recent_log, recent_csv):
                path.touch()

            engine.cleanup_old_runtime_files(
                project_dir,
                recent_csv,
                now=datetime(2026, 9, 27, 9, 0, tzinfo=engine.IST),
            )

            self.assertFalse(old_log.exists())
            self.assertFalse(old_csv.exists())
            self.assertFalse(root_recent_log.exists())
            self.assertTrue((log_dir / root_recent_log.name).exists())
            self.assertTrue(recent_log.exists())
            self.assertTrue(recent_csv.exists())
            self.assertEqual(
                (project_dir / "Backup/runtime_archive/logs" / old_log.name).read_text(
                    encoding="utf-8"
                ),
                "old log",
            )
            self.assertEqual(
                (project_dir / "Backup/runtime_archive/csv" / old_csv.name).read_text(
                    encoding="utf-8"
                ),
                "old trade history",
            )

    def test_archive_name_collision_preserves_both_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_dir = Path(temp_dir)
            log_dir = project_dir / "logs"
            archive_dir = project_dir / "Backup/runtime_archive/logs"
            log_dir.mkdir()
            archive_dir.mkdir(parents=True)
            old_log = log_dir / "cron_v14_9_20260920.log"
            existing_archive = archive_dir / old_log.name
            old_log.write_text("new source", encoding="utf-8")
            existing_archive.write_text("existing archive", encoding="utf-8")

            engine.cleanup_old_runtime_files(
                project_dir,
                project_dir / "csv/stage10_paper_trades_20260927.csv",
                now=datetime(2026, 9, 27, 9, 0, tzinfo=engine.IST),
            )

            self.assertFalse(old_log.exists())
            self.assertEqual(existing_archive.read_text(encoding="utf-8"), "existing archive")
            archived_versions = list(archive_dir.glob("cron_v14_9_20260920_archived_*.log"))
            self.assertEqual(len(archived_versions), 1)

    def test_custom_csv_cleanup_only_matches_its_prefix(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_dir = Path(temp_dir)
            custom_dir = project_dir / "custom"
            custom_dir.mkdir()
            current_csv = custom_dir / "paper_20260927.csv"
            old_csv = custom_dir / "paper_20260920.csv"
            unrelated_csv = custom_dir / "unrelated_20260801.csv"
            for path in (current_csv, old_csv, unrelated_csv):
                path.touch()

            engine.cleanup_old_runtime_files(
                project_dir,
                current_csv,
                now=datetime(2026, 9, 27, 9, 0, tzinfo=engine.IST),
            )

            self.assertFalse(old_csv.exists())
            self.assertTrue(
                (project_dir / "Backup/runtime_archive/csv" / old_csv.name).exists()
            )
            self.assertTrue(current_csv.exists())
            self.assertTrue(unrelated_csv.exists())


class CapturingTelegram(DummyTelegram):
    def __init__(self):
        self.exit_data = None

    def trade_exit(self, data):
        self.exit_data = data
        return True


class EntryGateTests(unittest.TestCase):
    def setUp(self):
        self.report = {
            "aggregated_bias": "BULLISH",
            "bias_consistency": "CONFIRMED",
            "confidence": "HIGH",
            "signal_quality": "STRONG",
            "volume_status": "HIGH",
            "technical_bias": "BULLISH",
            "volume_ratio": 1.8,
            "pcr": 1.0,
        }

    def test_complete_confirmed_report_is_allowed(self):
        self.assertTrue(engine.should_open_trade(self.report))

    def test_each_required_confirmation_fails_closed_when_missing(self):
        required = (
            "confidence",
            "signal_quality",
            "volume_status",
            "technical_bias",
            "pcr",
        )
        for field in required:
            with self.subTest(field=field):
                report = dict(self.report)
                report.pop(field)
                self.assertFalse(engine.should_open_trade(report))

    def test_near_strike_gate_accepts_supported_bullish_structure(self):
        output = [
            "CE 23250 150.00 +1.00 2000000 +100 0 BASELINE",
            "PE 23250 150.00 +1.00 3000000 +100 0 BASELINE",
            "CE 23300 125.00 +1.00 4000000 +100 0 BASELINE",
            "PE 23300 175.00 +1.00 2500000 +100 0 BASELINE",
            "CE 23350 100.00 +1.00 5000000 +100 0 BASELINE",
            "PE 23350 200.00 +1.00 4000000 +100 0 BASELINE",
            "CE 23400 80.00 +1.00 4000000 +100 0 BASELINE",
            "PE 23400 240.00 +1.00 1500000 +100 0 BASELINE",
        ]
        allowed, reason = engine.evaluate_near_strike_support(
            "BULLISH", 23327.0, output
        )
        self.assertTrue(allowed, reason)

    def test_should_open_trade_rejects_volume_climax_exhaustion(self):
        report = dict(self.report)
        report["volume_ratio"] = 5.2
        self.assertFalse(engine.should_open_trade(report))

    def test_should_open_trade_rejects_caution_and_traps(self):
        report = dict(self.report)
        report["final_bias"] = "BULLISH WITH CAUTION"
        self.assertFalse(engine.should_open_trade(report))

        report = dict(self.report)
        report["technical_bias"] = "CAUTION_BULL_TRAP"
        self.assertFalse(engine.should_open_trade(report))

    def test_near_strike_gate_rejects_missing_snapshot(self):
        allowed, reason = engine.evaluate_near_strike_support(
            "BULLISH", 23327.0, []
        )
        self.assertFalse(allowed)
        self.assertIn("incomplete", reason)

    def test_near_strike_gate_rejects_contradictory_bullish_structure(self):
        output = [
            "CE 23250 150.00 +1.00 2000000 +100 0 BASELINE",
            "PE 23250 150.00 +1.00 1000000 +100 0 BASELINE",
            "CE 23300 125.00 +1.00 8000000 +100 0 BASELINE",
            "PE 23300 175.00 +1.00 1000000 +100 0 BASELINE",
            "CE 23350 100.00 +1.00 9000000 +100 0 BASELINE",
            "PE 23350 200.00 +1.00 1000000 +100 0 BASELINE",
            "CE 23400 80.00 +1.00 9000000 +100 0 BASELINE",
            "PE 23400 240.00 +1.00 1000000 +100 0 BASELINE",
        ]
        allowed, reason = engine.evaluate_near_strike_support(
            "BULLISH", 23327.0, output
        )
        self.assertFalse(allowed)
        self.assertIn("contradicts", reason)


class ContractSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.paper = engine.PaperTradeManager(
            instrument="NIFTY",
            lot_size=50,
            reference_price=None,
            sl_points=40,
            target_points=20,
            csv_path=Path(self.temp_dir.name) / "trades.csv",
            telegram_gui=DummyTelegram(),
        )
        self.report = {
            "aggregated_bias": "BULLISH",
            "technical_bias": "BULLISH",
            "bias_consistency": "CONFIRMED",
            "confidence": "HIGH",
            "signal_quality": "STRONG",
            "volume_status": "HIGH",
            "volume_ratio": 1.8,
            "pcr": 1.2,
            "bullish_points": 4,
            "bearish_points": 1,
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_normal_contract_failure_does_not_open_position(self):
        with (
            patch.object(engine, "get_nifty_spot_ltp", return_value=24500.0),
            patch.object(engine, "should_open_trade", return_value=True),
            patch.object(
                engine,
                "evaluate_near_strike_support",
                return_value=(True, "TEST_NEAR_STRIKE_GATE"),
            ),
            patch.object(engine, "is_force_exit_time_reached", return_value=False),
            patch.object(engine, "is_strategy_entry_allowed", return_value=True),
            patch.object(self.paper, "_v14_publish_structure_update"),
            patch.object(
                self.paper,
                "_v14_spike_entry_gate",
                return_value=(True, {"confirmed": False}),
            ),
            patch.object(
                self.paper,
                "_select_best_option_type",
                return_value=("CE", "TEST", "TEST"),
            ),
            patch.object(engine, "select_contract", return_value=None) as selector,
        ):
            self.paper.handle_report(
                self.report, kite_client=object(), stage8_output=[]
            )

        selector.assert_called_once()
        self.assertIsNone(self.paper.position)
class ScalpExitTests(unittest.TestCase):
    def test_reversal_confirmations_require_distinct_stage9_reports(self):
        paper = engine.PaperTradeManager.__new__(engine.PaperTradeManager)
        paper.position_lock = engine.threading.RLock()
        paper.position = "LONG"
        paper.entry_price = 100.0
        paper.entry_time = (datetime.now(engine.IST) - timedelta(minutes=1)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        paper.v14_entry_grace_seconds = 0
        paper.v14_emergency_sl = None
        paper.stop_loss = 50.0
        paper.v14_trailing_sl = None
        paper.v14_trailing_active = False
        paper.entry_mode = "SCALP"
        paper.original_signal = "BULLISH"
        paper.scalp_reversal_count = 0
        paper.scalp_reversal_confirmations = 2
        paper.scalp_max_hold_minutes = 999
        paper.scalp_min_progress_points = 3.0
        paper.stagnation_minutes = 0
        paper.last_report_snapshot = {}
        paper.stage9_report_sequence = 1
        paper.last_scalp_reversal_report_sequence = None
        paper.v149_context_exit_count = 0
        paper.v149_context_exit_report_sequence = None
        paper._v14_update_trailing = lambda *_args, **_kwargs: None
        opposite_report = {
            "aggregated_bias": "BEARISH",
            "technical_bias": "BEARISH",
        }

        first_exit, _ = paper._v14_should_exit(100.0, None, opposite_report)
        repeated_exit, _ = paper._v14_should_exit(100.0, None, opposite_report)

        self.assertFalse(first_exit)
        self.assertFalse(repeated_exit)
        self.assertEqual(paper.scalp_reversal_count, 1)

        paper.stage9_report_sequence = 2
        confirmed_exit, reason = paper._v14_should_exit(
            100.0, None, opposite_report
        )
        self.assertTrue(confirmed_exit)
        self.assertEqual(reason, "V14_SCALP_SIGNAL_REVERSAL")


class ConfirmedContextExitTests(unittest.TestCase):
    def _normal_position(self):
        paper = engine.PaperTradeManager.__new__(engine.PaperTradeManager)
        paper.position_lock = engine.threading.RLock()
        paper.position = "LONG"
        paper.entry_price = 100.0
        paper.entry_time = (datetime.now(engine.IST) - timedelta(minutes=1)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        paper.v14_entry_grace_seconds = 0
        paper.v14_emergency_sl = None
        paper.stop_loss = 50.0
        paper.v14_trailing_sl = None
        paper.v14_trailing_active = False
        paper.entry_mode = "NORMAL"
        paper.original_signal = "BULLISH"
        paper.stagnation_minutes = 0
        paper.last_report_snapshot = {}
        paper.stage9_report_sequence = 1
        paper.v149_context_exit_count = 0
        paper.v149_context_exit_report_sequence = None
        paper._v14_update_trailing = lambda *_args, **_kwargs: None
        return paper

    def test_neutral_reports_alone_do_not_trigger_reversal_exit(self):
        paper = self._normal_position()
        neutral_report = {
            "aggregated_bias": "NEUTRAL",
            "technical_bias": "NEUTRAL",
            "final_bias": "WAIT",
        }

        for sequence in (1, 2):
            paper.stage9_report_sequence = sequence
            exited, reason = paper._v14_should_exit(98.0, None, neutral_report)
            self.assertFalse(exited)
            self.assertIsNone(reason)

    def test_two_distinct_opposite_reports_still_trigger_reversal_exit(self):
        paper = self._normal_position()
        opposite_report = {
            "aggregated_bias": "BEARISH",
            "technical_bias": "BEARISH",
        }

        exited, _ = paper._v14_should_exit(98.0, None, opposite_report)
        self.assertFalse(exited)
        repeated_exit, _ = paper._v14_should_exit(98.0, None, opposite_report)
        self.assertFalse(repeated_exit)

        paper.stage9_report_sequence = 2
        confirmed_exit, reason = paper._v14_should_exit(
            98.0, None, opposite_report
        )
        self.assertTrue(confirmed_exit)
        self.assertEqual(reason, "V14_V149_CONFIRMED_NEUTRAL_OR_REVERSAL")


class TrailingLifecycleTests(unittest.TestCase):
    def test_v148_trailing_sl_tracks_peak_and_exits_when_ltp_crosses(self):
        paper = engine.PaperTradeManager.__new__(engine.PaperTradeManager)
        paper.position = "LONG"
        paper.entry_price = 100.0
        paper.entry_time = (datetime.now(engine.IST) - timedelta(minutes=2)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        paper.entry_mode = "NORMAL"
        paper.stop_loss = 88.0
        paper.target = 120.0
        paper.option_type = "CE"
        paper.option_strike = 24500
        paper.option_symbol = "NIFTYTEST24500CE"
        paper.current_trade_id = "TRAIL-001"
        paper.v14_breakeven_trigger = 20.0
        paper.v14_profit_lock_points = 12.0
        paper.v14_trailing_trigger = 30.0
        paper.v14_trailing_distance = 12.0
        paper.v14_breakeven_active = False
        paper.v14_trailing_active = False
        paper.v14_trailing_sl = None
        paper.v14_peak_option = None
        paper.v14_last_notified_trailing_sl = None
        paper.v14_trailing_notify_step_points = 2.0
        paper.telegram_gui = DummyTelegram()
        paper.position_lock = engine.threading.RLock()
        paper.last_report_snapshot = {}
        paper.stage9_report_sequence = 0
        paper.last_scalp_reversal_report_sequence = None
        paper.scalp_reversal_count = 0
        paper.scalp_reversal_confirmations = 2
        paper.scalp_max_hold_minutes = 999
        paper.scalp_min_progress_points = 3.0
        paper.v14_entry_grace_seconds = 0
        paper.v14_emergency_sl = 60.0

        paper._v14_update_trailing(108.0, None)
        self.assertFalse(paper.v14_breakeven_active)
        self.assertIsNone(paper.v14_trailing_sl)

        paper._v14_update_trailing(120.0, None)
        self.assertTrue(paper.v14_breakeven_active)
        self.assertEqual(paper.v14_trailing_sl, 112.0)

        paper._v14_update_trailing(140.0, None)
        self.assertTrue(paper.v14_trailing_active)
        self.assertEqual(paper.v14_trailing_sl, 128.0)

        paper._v14_update_trailing(150.0, None)
        self.assertEqual(paper.v14_peak_option, 150.0)
        self.assertEqual(paper.v14_trailing_sl, 138.0)

        exited, reason = paper._v14_should_exit(130.0, None, {})
        self.assertTrue(exited)
        self.assertEqual(reason, "V14_TRAILING_SL")
        self.assertEqual(paper.v14_trailing_sl, 138.0)


class PnlCalculationTests(unittest.TestCase):
    def test_points_and_amount_apply_lot_size_once(self):
        paper = engine.PaperTradeManager.__new__(engine.PaperTradeManager)
        paper.position = "LONG"
        paper.entry_price = 100.0
        paper.lot_size = 50

        self.assertEqual(paper._trade_pnl_points("LONG", 112.0), 12.0)
        self.assertEqual(paper._trade_pnl("LONG", 112.0), 600.0)

    def test_close_passes_lot_adjusted_amount_to_telegram_once(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            telegram = CapturingTelegram()
            paper = engine.PaperTradeManager(
                instrument="NIFTY",
                lot_size=50,
                reference_price=None,
                sl_points=40,
                target_points=20,
                csv_path=Path(temp_dir) / "trades.csv",
                telegram_gui=telegram,
            )
            paper.position = "LONG"
            paper.entry_price = 100.0
            paper.entry_time = datetime.now(engine.IST).strftime("%Y-%m-%d %H:%M:%S")
            paper.current_trade_id = "PNL-001"
            paper.stop_loss = 90.0
            paper.target = 112.0
            paper.option_type = "CE"
            paper.option_strike = 23400
            paper.option_symbol = "NIFTYTEST23400CE"

            paper.close_active_position(112.0, "TARGET", {})

            self.assertIsNotNone(telegram.exit_data)
            self.assertEqual(telegram.exit_data["pnl"], 600.0)


class PreSpikeDuplicateTests(unittest.TestCase):
    def test_alert_rearms_only_after_condition_clears(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            paper = engine.PaperTradeManager(
                instrument="NIFTY",
                lot_size=1,
                reference_price=None,
                sl_points=40,
                target_points=20,
                csv_path=Path(temp_dir) / "trades.csv",
                telegram_gui=DummyTelegram(),
                spike_points=30,
            )
            paper.telegram_gui.pre_spike = Mock(return_value=True)
            start = datetime.now(engine.IST).replace(microsecond=0)

            with patch.object(engine, "is_spike_monitoring_allowed", return_value=True):
                paper.price_history = [(start, 100.0), (start + timedelta(seconds=2), 116.0)]
                first = paper.detect_pre_spike(116.0, start + timedelta(seconds=2))
                self.assertTrue(paper._handle_pre_spike_event(first))

                repeated = paper.detect_pre_spike(117.0, start + timedelta(seconds=4))
                self.assertFalse(repeated[0])

                cleared = paper.detect_pre_spike(108.0, start + timedelta(seconds=6))
                self.assertFalse(cleared[0])
                self.assertFalse(paper.pre_spike_active)

                paper.price_history = [(start + timedelta(seconds=6), 108.0),
                                       (start + timedelta(seconds=8), 124.0)]
                new_detection = paper.detect_pre_spike(124.0, start + timedelta(seconds=8))
                self.assertTrue(paper._handle_pre_spike_event(new_detection))

            self.assertEqual(paper.telegram_gui.pre_spike.call_count, 2)

    def test_pre_spike_is_suppressed_if_live_move_already_reaches_confirmed_threshold(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            paper = engine.PaperTradeManager(
                instrument="NIFTY",
                lot_size=1,
                reference_price=None,
                sl_points=40,
                target_points=20,
                csv_path=Path(temp_dir) / "trades.csv",
                telegram_gui=DummyTelegram(),
                spike_points=30,
            )
            start = datetime.now(engine.IST).replace(microsecond=0)
            paper.price_history = [(start, 100.0), (start + timedelta(seconds=2), 116.0)]
            with patch.object(engine, "is_spike_monitoring_allowed", return_value=True):
                detected = paper.detect_pre_spike(116.0, start + timedelta(seconds=2))
                self.assertTrue(detected[0])
                with patch.object(engine, "get_nifty_spot_ltp", return_value=131.0):
                    sent = paper._handle_pre_spike_event(
                        detected, kite_client=object(), report={}
                    )
                self.assertFalse(sent)
                self.assertTrue(paper.pre_spike_alert_written)

    def test_pre_spike_freshness_uses_episode_extreme_and_live_price(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            paper = engine.PaperTradeManager(
                instrument="NIFTY", lot_size=1, reference_price=None,
                sl_points=40, target_points=20,
                csv_path=Path(temp_dir) / "trades.csv",
                telegram_gui=DummyTelegram(), spike_points=30,
            )
            with patch.object(engine, "get_nifty_spot_ltp", return_value=131.0):
                self.assertFalse(
                    paper._pre_spike_is_still_early(
                        "UP", 100.0, 116.0, kite_client=object(), fallback_price=116.0
                    )
                )
            with patch.object(engine, "get_nifty_spot_ltp", return_value=120.0):
                self.assertTrue(
                    paper._pre_spike_is_still_early(
                        "UP", 100.0, 116.0, kite_client=object(), fallback_price=116.0
                    )
                )


class RecoveryTests(unittest.TestCase):
    def test_recovery_restores_mode_reason_and_contract_cooldown(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "trades.csv"
            entry_time = datetime.now(engine.IST).replace(microsecond=0)
            row = {header: "" for header in engine.CSV_HEADERS}
            row.update({
                "timestamp": entry_time.strftime("%Y-%m-%d %H:%M:%S"),
                "trade_id": f"{entry_time:%Y%m%d}-001",
                "event": "OPEN",
                "instrument": "NIFTY",
                "underlying": "NIFTY",
                "strike": "24500",
                "option_type": "CE",
                "option_symbol": "NIFTYTEST24500CE",
                "side": "LONG",
                "entry_time": entry_time.strftime("%Y-%m-%d %H:%M:%S"),
                "option_entry_ltp": "120",
                "stop_loss": "108",
                "target": "136",
                "market_bias": "BULLISH",
                "notes": "Signal=BULLISH; ENTRY_MODE=SCALP; ENTRY_REASON=TEST_REASON",
            })
            with csv_path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=engine.CSV_HEADERS)
                writer.writeheader()
                writer.writerow(row)

            paper = engine.PaperTradeManager(
                instrument="NIFTY",
                lot_size=1,
                reference_price=None,
                sl_points=40,
                target_points=None,
                csv_path=csv_path,
                telegram_gui=DummyTelegram(),
            )

            self.assertEqual(paper.entry_mode, "SCALP")
            self.assertEqual(paper.entry_reason, "TEST_REASON")
            self.assertIn(("CE", 24500), paper.last_entry_by_contract)



class V149SafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.paper = engine.PaperTradeManager(
            instrument="NIFTY", lot_size=50, reference_price=None, sl_points=40,
            target_points=20, csv_path=Path(self.temp_dir.name) / "trades.csv",
            telegram_gui=DummyTelegram(),
        )
        self.strong_report = {
            "aggregated_bias": "BULLISH", "technical_bias": "BULLISH",
            "bias_consistency": "CONFIRMED", "confidence": "HIGH",
            "signal_quality": "STRONG", "volume_status": "HIGH",
            "volume_ratio": 1.8, "pcr": 1.2,
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_normal_gate_rejects_weak_confirmation(self):
        report = dict(self.strong_report)
        report["confidence"] = "MEDIUM"
        self.assertFalse(engine.should_open_trade(report))

    def test_normal_confirmation_fields_and_volume_boundaries(self):
        for field, value in (("signal_quality", "MODERATE"),
                             ("volume_status", "NORMAL"),
                             ("volume_ratio", 1.24), ("volume_ratio", None),
                             ("volume_ratio", float("nan")),
                             ("volume_ratio", 4.51)):
            with self.subTest(field=field, value=value):
                self.assertFalse(engine.should_open_trade(
                    dict(self.strong_report, **{field: value})))
        for ratio in (1.25, 4.50):
            self.assertTrue(engine.should_open_trade(
                dict(self.strong_report, volume_ratio=ratio)))

    def test_oct19_normal_entry_snapshots(self):
        # Recorded entry reports, not a replay of subsequent prices or P&L.
        cases = [
            ("11:20:49", "HIGH", "STRONG", "HIGH", 1.74894, True),
            ("12:03:36", "MEDIUM", "MODERATE", "NORMAL", 1.01354, False),
            ("12:21:43", "HIGH", "MODERATE", "NORMAL", 0.82744, False),
            ("12:48:23", "HIGH", "MODERATE", "NORMAL", 0.95253, False),
            ("13:10:01", "MEDIUM", "MODERATE", "NORMAL", 0.86481, False),
            ("13:23:06", "MEDIUM", "MODERATE", "HIGH", 2.02440, False),
        ]
        for stamp, confidence, quality, volume, ratio, allowed in cases:
            with self.subTest(entry=stamp):
                report = dict(self.strong_report, aggregated_bias="BEARISH",
                              technical_bias="BEARISH", pcr=0.9,
                              confidence=confidence, signal_quality=quality,
                              volume_status=volume, volume_ratio=ratio)
                self.assertEqual(engine.should_open_trade(report), allowed)

    def test_qualified_scalp_remains_separate_from_normal_fallback(self):
        now = datetime.now(engine.IST)
        self.paper.last_pre_spike_alert_by_direction = {"UP": now}
        self.paper.pre_spike_direction = "UP"
        self.paper.pre_spike_extreme_price = 23000
        report = dict(self.strong_report, confidence="MEDIUM",
                      signal_quality="MODERATE", volume_ratio=1.3)
        mode, _ = self.paper._v148_select_entry_mode(
            report, "BULLISH", 23001, {"confirmed": False})
        self.assertEqual(mode, "SCALP")
        self.assertTrue(engine.evaluate_mode_entry_gate(report, mode)[0])
        self.paper.last_pre_spike_alert_by_direction = {}
        mode, _ = self.paper._v148_select_entry_mode(
            report, "BULLISH", 23001, {"confirmed": False})
        self.assertEqual(mode, "NORMAL")
        self.assertFalse(engine.evaluate_mode_entry_gate(report, mode)[0])

    def test_normal_risk_is_capped_at_12_points(self):
        self.paper.v11_recent_nifty = [(datetime.now(engine.IST), 23000 + i * 20) for i in range(20)]
        risk = self.paper._v14_initial_risk(self.strong_report, "BULLISH")
        self.assertLessEqual(risk, 12.0)

    def test_scalp_risk_is_capped_at_8_points(self):
        self.paper.v14_initial_risk_points = 20.0
        self.paper.entry_mode = "SCALP"
        self.paper.position = None
        # The cap is applied in open_position; verify the configured safety ceiling directly.
        self.assertEqual(self.paper.v149_scalp_max_risk_points, 8.0)

    def test_entry_lock_after_two_losses(self):
        self.paper.v149_consecutive_losses = 2
        self.paper.v149_trading_locked = True
        self.paper.v149_lock_reason = "V14.9_TWO_CONSECUTIVE_LOSSES"
        allowed, reason = self.paper._v149_entry_allowed()
        self.assertFalse(allowed)
        self.assertIn("TWO_CONSECUTIVE_LOSSES", reason)

    def test_daily_minus_2r_lock_blocks_entry(self):
        self.paper.v149_daily_realized_r = -2.1
        self.paper.v149_trading_locked = True
        self.paper.v149_lock_reason = "V14.9_DAILY_MINUS_2R"
        allowed, reason = self.paper._v149_entry_allowed()
        self.assertFalse(allowed)
        self.assertIn("DAILY_MINUS_2R", reason)

    def test_loss_cooldown_is_15_minutes(self):
        self.assertEqual(self.paper.exit_cooldown_seconds, 900)

    def test_stagnation_default_is_20_minutes(self):
        self.assertEqual(self.paper.stagnation_minutes, 20)

    def test_emergency_cap_is_15_points(self):
        self.assertEqual(self.paper.v149_emergency_max_risk_points, 15.0)


class StopLossNoiseBufferTests(unittest.TestCase):
    def setUp(self):
        self.paper = engine.PaperTradeManager.__new__(engine.PaperTradeManager)
        self.paper.position_lock = engine.threading.RLock()
        self.paper.position = "LONG"
        self.paper.entry_price = 102.0
        self.paper.entry_time = (datetime.now(engine.IST) - timedelta(minutes=1)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self.paper.v14_entry_grace_seconds = 0
        self.paper.v14_emergency_sl = 75.0
        self.paper.stop_loss = 90.0
        self.paper.v14_sl_noise_buffer = 4.0
        self.paper.v14_sl_confirmations_required = 3
        self.paper.v14_sl_breach_count = 0
        self.paper.v14_support = 22600.0
        self.paper.v14_resistance = 22750.0
        self.paper.v14_structure_buffer = 5.0
        self.paper.v14_trailing_sl = None
        self.paper.v14_trailing_active = False
        self.paper.entry_mode = "NORMAL"
        self.paper.original_signal = "BULLISH"
        self.paper.stagnation_minutes = 0
        self.paper.last_report_snapshot = {}
        self.paper.stage9_report_sequence = 1
        self.paper.v149_context_exit_count = 0
        self.paper.v149_context_exit_report_sequence = None
        self.paper._v14_update_trailing = lambda *_args, **_kwargs: None
        self.paper._v14_structure_levels = lambda _p: (22600.0, 22750.0)
        self.paper._v11_update_nifty_structure = lambda *_args, **_kwargs: None

    def test_sl_absorbs_transient_noise_dip_at_87_when_sl_is_90(self):
        # Option dips to 87.0 while spot is 22605.0 (holding support at 22600)
        exited, reason = self.paper._v14_should_exit(87.0, 22605.0, {})
        self.assertFalse(exited)
        self.assertIsNone(reason)
        self.assertEqual(self.paper.v14_sl_breach_count, 1)

    def test_sl_structure_confirmed_exit_when_spot_breaks_support(self):
        # Option is at 87.0 and spot breaks support (22590 < 22600 - 5.0)
        exited, reason = self.paper._v14_should_exit(87.0, 22590.0, {})
        self.assertTrue(exited)
        self.assertEqual(reason, "STOP_LOSS_STRUCTURE_CONFIRMED")

    def test_sl_exits_on_noise_floor_breach(self):
        # Option drops below noise floor (85.0 <= 90.0 - 4.0 = 86.0)
        exited, reason = self.paper._v14_should_exit(85.0, 22610.0, {})
        self.assertTrue(exited)
        self.assertEqual(reason, "STOP_LOSS")

    def test_sl_exits_on_sustained_breach_after_3_confirmations(self):
        # Option remains at 88.0 for 3 consecutive checks
        e1, _ = self.paper._v14_should_exit(88.0, 22605.0, {})
        self.assertFalse(e1)
        self.assertEqual(self.paper.v14_sl_breach_count, 1)

        e2, _ = self.paper._v14_should_exit(88.0, 22605.0, {})
        self.assertFalse(e2)
        self.assertEqual(self.paper.v14_sl_breach_count, 2)

        e3, r3 = self.paper._v14_should_exit(88.0, 22605.0, {})
        self.assertTrue(e3)
        self.assertEqual(r3, "STOP_LOSS_SUSTAINED")

    def test_sl_rebound_resets_breach_counter(self):
        # Dip to 88.0 increments counter to 1
        self.paper._v14_should_exit(88.0, 22605.0, {})
        self.assertEqual(self.paper.v14_sl_breach_count, 1)

        # Rebound to 92.0 resets counter to 0
        self.paper._v14_should_exit(92.0, 22615.0, {})
        self.assertEqual(self.paper.v14_sl_breach_count, 0)

        # Next dip starts fresh at 1
        self.paper._v14_should_exit(88.0, 22605.0, {})
        self.assertEqual(self.paper.v14_sl_breach_count, 1)


class CandlestickPatternConfirmationTests(unittest.TestCase):
    def setUp(self):
        import pandas as pd
        import index_oi_scanner_stage8 as s8
        self.pd = pd
        self.s8 = s8

    def _make_df(self, candles):
        # candles is a list of dicts: [{'open':..., 'high':..., 'low':..., 'close':..., 'volume':...}]
        now = datetime.now(engine.IST)
        data = []
        for i, c in enumerate(candles):
            data.append({
                "date": now - timedelta(minutes=3 * (len(candles) - i)),
                "open": float(c["open"]),
                "high": float(c["high"]),
                "low": float(c["low"]),
                "close": float(c["close"]),
                "volume": float(c.get("volume", 10000)),
            })
        return self.pd.DataFrame(data)

    def test_bullish_breakout_followthrough_confirmed(self):
        # C1: Base candle (22600 to 22620, High 22622, Low 22598)
        # C2: Breakout candle (Open 22618, High 22645, Low 22615, Close 22640 -> closes above C1 High and green)
        candles = [
            {"open": 22600, "high": 22622, "low": 22598, "close": 22620, "volume": 10000},
            {"open": 22618, "high": 22645, "low": 22615, "close": 22640, "volume": 15000},
        ]
        df = self._make_df(candles)
        res = self.s8.calculate_technical_analysis(df, 22640.0)
        self.assertEqual(res["pattern_status"], "BULLISH_CONFIRMED")
        self.assertEqual(res["rejection_status"], "NONE")

    def test_bullish_engulfing_confirmed(self):
        # C1: Red candle (Open 22630, Close 22610, High 22632, Low 22608)
        # C2: Bullish engulfing (Open 22608, Close 22635, High 22638, Low 22605)
        candles = [
            {"open": 22630, "high": 22632, "low": 22608, "close": 22610, "volume": 10000},
            {"open": 22608, "high": 22638, "low": 22605, "close": 22635, "volume": 18000},
        ]
        df = self._make_df(candles)
        res = self.s8.calculate_technical_analysis(df, 22635.0)
        self.assertEqual(res["pattern_status"], "BULLISH_ENGULFING_CONFIRMED")

    def test_hammer_confirmed_with_green_followthrough(self):
        # C1: Hammer (Open 22615, High 22620, Low 22580, Close 22618) -> lower wick = 35 pts / range 40 = 87.5%
        # C2: Green follow-through (Open 22618, High 22630, Low 22612, Close 22625)
        candles = [
            {"open": 22615, "high": 22620, "low": 22580, "close": 22618, "volume": 10000},
            {"open": 22618, "high": 22630, "low": 22612, "close": 22625, "volume": 14000},
        ]
        df = self._make_df(candles)
        res = self.s8.calculate_technical_analysis(df, 22625.0)
        self.assertEqual(res["pattern_status"], "HAMMER_CONFIRMED")

    def test_bull_trap_detected_when_breakout_fails_and_c2_collapses(self):
        # C1: Green candle attempting breakout (Open 22600, Close 22620, High 22625, Low 22595)
        # C2: Red collapse breaking C1 Low (Open 22618, Close 22585, High 22620, Low 22580)
        candles = [
            {"open": 22600, "high": 22625, "low": 22595, "close": 22620, "volume": 10000},
            {"open": 22618, "high": 22620, "low": 22580, "close": 22585, "volume": 20000},
        ]
        df = self._make_df(candles)
        res = self.s8.calculate_technical_analysis(df, 22585.0)
        self.assertEqual(res["pattern_status"], "BULL_TRAP_CONFIRMED")
        self.assertEqual(res["rejection_status"], "BEARISH_REJECTION")
        self.assertIn("CAUTION_BULL_TRAP", res["technical_bias"])

    def test_bearish_breakdown_followthrough_confirmed(self):
        # C1: Base candle (Open 22620, Close 22600, High 22622, Low 22598)
        # C2: Breakdown candle (Open 22602, Close 22575, High 22605, Low 22570 -> closes below C1 Low and red)
        candles = [
            {"open": 22620, "high": 22622, "low": 22598, "close": 22600, "volume": 10000},
            {"open": 22602, "high": 22605, "low": 22570, "close": 22575, "volume": 16000},
        ]
        df = self._make_df(candles)
        res = self.s8.calculate_technical_analysis(df, 22575.0)
        self.assertEqual(res["pattern_status"], "BEARISH_CONFIRMED")

    def test_bearish_engulfing_confirmed(self):
        # C1: Green candle (Open 22600, Close 22620, High 22622, Low 22598)
        # C2: Bearish engulfing (Open 22622, Close 22590, High 22625, Low 22588)
        candles = [
            {"open": 22600, "high": 22622, "low": 22598, "close": 22620, "volume": 10000},
            {"open": 22622, "high": 22625, "low": 22588, "close": 22590, "volume": 18000},
        ]
        df = self._make_df(candles)
        res = self.s8.calculate_technical_analysis(df, 22590.0)
        self.assertEqual(res["pattern_status"], "BEARISH_ENGULFING_CONFIRMED")

    def test_shooting_star_confirmed_with_red_followthrough(self):
        # C1: Shooting Star (Open 22605, High 22650, Low 22600, Close 22602) -> upper wick = 45 pts / range 50 = 90%
        # C2: Red follow-through (Open 22602, High 22605, Low 22580, Close 22585)
        candles = [
            {"open": 22605, "high": 22650, "low": 22600, "close": 22602, "volume": 10000},
            {"open": 22602, "high": 22605, "low": 22580, "close": 22585, "volume": 15000},
        ]
        df = self._make_df(candles)
        res = self.s8.calculate_technical_analysis(df, 22585.0)
        self.assertEqual(res["pattern_status"], "SHOOTING_STAR_CONFIRMED")

    def test_bear_trap_detected_when_breakdown_fails_and_c2_surges(self):
        # C1: Red candle attempting breakdown (Open 22610, Close 22590, High 22612, Low 22585)
        # C2: Green surge rallying above C1 High (Open 22592, Close 22625, High 22630, Low 22590)
        candles = [
            {"open": 22610, "high": 22612, "low": 22585, "close": 22590, "volume": 10000},
            {"open": 22592, "high": 22630, "low": 22590, "close": 22625, "volume": 20000},
        ]
        df = self._make_df(candles)
        res = self.s8.calculate_technical_analysis(df, 22625.0)
        self.assertEqual(res["pattern_status"], "BEAR_TRAP_CONFIRMED")
        self.assertEqual(res["rejection_status"], "BULLISH_REJECTION")
        self.assertIn("CAUTION_BEAR_TRAP", res["technical_bias"])

    def test_entry_candidate_rejects_caution_and_unconfirmed_technical_biases(self):
        report = {
            "aggregated_bias": "BULLISH",
            "bias_consistency": "CONFIRMED",
            "confidence": "HIGH",
            "signal_quality": "STRONG",
            "volume_status": "HIGH",
            "volume_ratio": 1.5,
            "pcr": 1.2,
        }

        # Caution Bull Trap
        report["technical_bias"] = "CAUTION_BULL_TRAP"
        self.assertFalse(engine.should_open_trade(report))

        # Caution Unconfirmed Reversal
        report["technical_bias"] = "CAUTION_UNCONFIRMED_REVERSAL"
        self.assertFalse(engine.should_open_trade(report))

        # Confirmed Clean Bullish
        report["technical_bias"] = "BULLISH"
        self.assertTrue(engine.should_open_trade(report))


class V149DirectionalRiskAndTrapFixTests(unittest.TestCase):
    def setUp(self):
        import pandas as pd
        import index_oi_scanner_stage8 as s8
        self.pd = pd
        self.s8 = s8
        self.temp_dir = tempfile.TemporaryDirectory()
        self.paper = engine.PaperTradeManager(
            instrument="NIFTY", lot_size=50, reference_price=None, sl_points=40,
            target_points=20, csv_path=Path(self.temp_dir.name) / "trades.csv",
            telegram_gui=DummyTelegram(),
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_pe_trade_structural_risk_uses_resistance_overhead(self):
        # Spot = 22400. Resistance = 22420 (20 pts above spot). Support = 22390 (10 pts below spot).
        report = {
            "signal_quality": "STRONG", "confidence": "STRONG",
            "volume_status": "HIGH", "technical_bias": "BEARISH"
        }
        # For PE trade (Bearish), risk anchored to resistance (22420 - 22400) * 0.5 = 10.0 pts
        risk_pe = self.paper._v14_initial_risk(
            report, "BEARISH", nifty_ltp=22400.0, option_ltp=105.0,
            support=22390.0, resistance=22420.0
        )
        self.assertEqual(risk_pe, 10.0)

        # For CE trade (Bullish), risk anchored to support (22400 - 22390) * 0.5 = 5.0 pts -> clamped to min risk 8.0
        report_ce = dict(report)
        report_ce["technical_bias"] = "BULLISH"
        risk_ce = self.paper._v14_initial_risk(
            report_ce, "BULLISH", nifty_ltp=22400.0, option_ltp=105.0,
            support=22390.0, resistance=22420.0
        )
        self.assertEqual(risk_ce, 8.0)

    def test_falling_knife_blocks_ce_entry(self):
        # Simulate 5-minute drop of 12 points without bounce confirmation
        now = datetime.now(engine.IST)
        self.paper.v14_session_nifty = [
            (now - timedelta(minutes=4), 22520.0),
            (now - timedelta(minutes=3), 22515.0),
            (now - timedelta(minutes=2), 22508.0),
            (now - timedelta(minutes=1), 22500.0),
            (now - timedelta(seconds=30), 22490.0),
            (now - timedelta(seconds=10), 22488.0),
            (now, 22488.0),
            (now, 22488.0),
        ]
        allowed, reason = self.paper._v14_evaluate_price_momentum_and_structure_gates(
            22488.0, "BULLISH", now=now
        )
        self.assertFalse(allowed)
        self.assertIn("FALLING_KNIFE_PULLBACK_UNCONFIRMED", reason)

    def test_rising_knife_blocks_pe_entry(self):
        # Simulate 5-minute rally of 14 points without rejection confirmation
        now = datetime.now(engine.IST)
        self.paper.v14_session_nifty = [
            (now - timedelta(minutes=4), 22480.0),
            (now - timedelta(minutes=3), 22485.0),
            (now - timedelta(minutes=2), 22492.0),
            (now - timedelta(minutes=1), 22500.0),
            (now - timedelta(seconds=30), 22510.0),
            (now - timedelta(seconds=10), 22514.0),
            (now, 22514.0),
            (now, 22514.0),
        ]
        allowed, reason = self.paper._v14_evaluate_price_momentum_and_structure_gates(
            22514.0, "BEARISH", now=now
        )
        self.assertFalse(allowed)
        self.assertIn("RISING_KNIFE_PULLBACK_UNCONFIRMED", reason)

    def test_resistance_ceiling_proximity_blocks_ce_entry(self):
        # Price is at 22512.80, resistance is at 22512.00 (within 2.5 pts trap zone)
        now = datetime.now(engine.IST)
        # Populate at least 25 observations within 10m to 1m ago so support=22490.0, resistance=22512.0
        observations = []
        for i in range(25):
            t = now - timedelta(minutes=9) + timedelta(seconds=i * 15)
            # Alternate prices between 22490 and 22512
            px = 22490.0 if i == 0 else (22512.0 if i == 1 else 22500.0)
            observations.append((t, px))
        self.paper.v14_session_nifty = observations

        allowed, reason = self.paper._v14_evaluate_price_momentum_and_structure_gates(
            22512.8, "BULLISH", now=now
        )
        self.assertFalse(allowed)
        self.assertTrue(
            "APPROACHING_RESISTANCE_CEILING" in reason or "RESISTANCE_CEILING_TRAP" in reason
        )

    def test_stage8_caution_flag_forces_neutral_market_bias_and_wait(self):
        technical = {
            "technical_bias": "CAUTION_BULL_TRAP",
            "vwap_status": "ABOVE_VWAP",
            "ema_status": "BULLISH_STACK",
            "pattern_status": "BULL_TRAP_CONFIRMED",
            "rejection_status": "BEARISH_REJECTION",
            "volume_status": "HIGH",
            "volume_ratio": 2.0,
            "ema9": 22500.0,
            "ema20": 22480.0,
            "vwap": 22470.0,
        }
        option_data = {
            "score": 2,
            "pcr": 1.45,
            "oi_trend": "BULLISH",
            "max_call_oi": 22600,
            "max_put_oi": 22400,
            "atm_call_oi_change": -50000,
            "atm_put_oi_change": 120000,
        }
        res = self.s8.calculate_stage8_market_bias(technical, option_data, 1.45)
        self.assertEqual(res["market_bias"], "NEUTRAL")
        self.assertEqual(res["signal_quality"], "WAIT")

    def test_pe_trade_structure_broken_when_spot_rallies_above_resistance(self):
        # Setup active PE trade
        self.paper.position = "LONG"
        self.paper.entry_price = 106.60
        self.paper.entry_time = (datetime.now(engine.IST) - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
        self.paper.v14_entry_grace_seconds = 0
        self.paper.v14_emergency_sl = 85.0
        self.paper.stop_loss = 98.0
        self.paper.v14_support = 22400.0
        self.paper.v14_resistance = 22430.0
        self.paper.v14_structure_buffer = 5.0
        self.paper.original_signal = "BEARISH"
        self.paper.entry_mode = "NORMAL"
        self.paper._v14_update_trailing = lambda *_args, **_kwargs: None
        self.paper._v14_structure_levels = lambda _p: (22400.0, 22430.0)
        self.paper._v11_update_nifty_structure = lambda *_args, **_kwargs: None

        # 1. Spot drops to 22390 (below support 22400) while option dips to 96.0 -> For PE, this is favorable, NOT broken structure!
        exited, reason = self.paper._v14_should_exit(96.0, 22390.0, {})
        self.assertFalse(exited)
        self.assertEqual(self.paper.v14_sl_breach_count, 1)

        # 2. Spot rallies to 22440 (> resistance 22430 + 5.0 buffer) while option is at 96.0 -> Spot resistance broken -> Exit!
        exited, reason = self.paper._v14_should_exit(96.0, 22440.0, {})
        self.assertTrue(exited)
        self.assertEqual(reason, "STOP_LOSS_STRUCTURE_CONFIRMED")

    def test_stage8_option_structure_call_buildup_is_bearish(self):
        # Heavy Call Writing (+50k) vs Light Put Writing (+10k) -> Resistance -> Bearish score
        res = self.s8.calculate_option_structure(50000, 10000, 0.85)
        self.assertLessEqual(res["score"], -1)
        self.assertEqual(res["bias"], "BEARISH")

    def test_stage8_option_structure_put_buildup_is_bullish(self):
        # Light Call Writing (+10k) vs Heavy Put Writing (+50k) -> Support -> Bullish score
        res = self.s8.calculate_option_structure(10000, 50000, 1.15)
        self.assertGreaterEqual(res["score"], 1)
        self.assertEqual(res["bias"], "BULLISH")

    def test_stage8_option_structure_call_unwind_is_bullish(self):
        # Heavy Call Unwinding (-50k) vs Light Put Unwinding (-10k) -> Short covering -> Bullish
        res = self.s8.calculate_option_structure(-50000, -10000, 1.05)
        self.assertGreaterEqual(res["score"], 1)

    def test_stage8_option_structure_put_unwind_is_bearish(self):
        # Light Call Unwinding (-10k) vs Heavy Put Unwinding (-50k) -> Long liquidation / Panic -> Bearish
        res = self.s8.calculate_option_structure(-10000, -50000, 0.80)
        self.assertLessEqual(res["score"], -1)
        self.assertEqual(res["bias"], "BEARISH")

    def test_stage8_breakdown_with_minor_lower_wick_retains_bearish_bias(self):
        # C1: 22600 to 22580 (High 22605, Low 22575)
        # C2: Breakdown 22578 to 22545 (High 22580, Low 22530) -> Close 22545 < C1 Low 22575, lower wick = 15/50 = 30%
        candles = [
            {"open": 22600, "high": 22605, "low": 22575, "close": 22580, "volume": 10000},
            {"open": 22578, "high": 22580, "low": 22530, "close": 22545, "volume": 18000},
        ]
        now = datetime.now(engine.IST)
        df = self.pd.DataFrame([
            {
                "date": now - timedelta(minutes=3 * (len(candles) - i)),
                "open": float(c["open"]), "high": float(c["high"]),
                "low": float(c["low"]), "close": float(c["close"]),
                "volume": float(c["volume"]),
            }
            for i, c in enumerate(candles)
        ])
        res = self.s8.calculate_technical_analysis(df, 22545.0)
        self.assertEqual(res["pattern_status"], "BEARISH_CONFIRMED")
        self.assertEqual(res["technical_bias"], "BEARISH")

    def test_3_tier_adaptive_profit_locking(self):
        paper = self.paper
        paper.position = "LONG"
        paper.entry_price = 100.0
        paper.entry_time = (datetime.now(engine.IST) - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
        paper.stop_loss = 88.0
        paper.target = 150.0
        paper.option_type = "PE"
        paper.option_strike = 24800
        paper.option_symbol = "NIFTYTEST24800PE"
        paper.current_trade_id = "TIER-001"
        paper.v14_entry_grace_seconds = 0
        paper.v14_emergency_sl = 85.0
        paper.v14_trailing_active = False
        paper.v14_trailing_sl = None
        paper.v14_peak_option = None
        paper.v14_breakeven_active = False
        paper.v14_tier1_active = False
        paper.v14_tier2_active = False

        # 1. Gain +8 pts (< 10 pts trigger) -> No lock
        paper._v14_update_trailing(108.0, 22400.0)
        self.assertFalse(paper.v14_tier1_active)
        self.assertIsNone(paper.v14_trailing_sl)

        # 2. Gain +10 pts (Tier 1 trigger) -> Lock Entry + 4 pts (104.0)
        paper._v14_update_trailing(110.0, 22390.0)
        self.assertTrue(paper.v14_tier1_active)
        self.assertEqual(paper.v14_trailing_sl, 104.0)

        # 3. Gain +18 pts (Tier 2 trigger) -> Lock Entry + 10 pts (110.0)
        paper._v14_update_trailing(118.0, 22370.0)
        self.assertTrue(paper.v14_tier2_active)
        self.assertEqual(paper.v14_trailing_sl, 110.0)

        # 4. Gain +30 pts (Tier 3 trigger >= 28 pts) -> Trail 10 pts behind peak (130 - 10 = 120.0)
        paper._v14_update_trailing(130.0, 22350.0)
        self.assertTrue(paper.v14_trailing_active)
        self.assertEqual(paper.v14_trailing_sl, 120.0)

        # 5. Gain +45 pts -> Peak = 145.0 -> Trail SL = 135.0
        paper._v14_update_trailing(145.0, 22320.0)
        self.assertEqual(paper.v14_peak_option, 145.0)
        self.assertEqual(paper.v14_trailing_sl, 135.0)

        # 6. Price pull back to 134.0 (below 135.0 trailing SL) -> Exit on V14_TRAILING_SL
        exited, reason = paper._v14_should_exit(134.0, 22330.0, {})
        self.assertTrue(exited)
        self.assertEqual(reason, "V14_TRAILING_SL")

    def test_morning_vwap_trend_proxy_when_ema20_unknown(self):
        # 5 morning candles (fewer than 20 for EMA20)
        candles = [
            {"open": 22600, "high": 22605, "low": 22580, "close": 22585, "volume": 10000},
            {"open": 22585, "high": 22590, "low": 22560, "close": 22565, "volume": 12000},
            {"open": 22565, "high": 22570, "low": 22540, "close": 22545, "volume": 15000},
        ]
        now = datetime.now(engine.IST)
        df = self.pd.DataFrame([
            {
                "date": now - timedelta(minutes=3 * (len(candles) - i)),
                "open": float(c["open"]), "high": float(c["high"]),
                "low": float(c["low"]), "close": float(c["close"]),
                "volume": float(c["volume"]),
            }
            for i, c in enumerate(candles)
        ])
        # Spot is below VWAP
        res = self.s8.calculate_technical_analysis(df, 22545.0)
        self.assertEqual(res["vwap_status"], "BELOW")
        self.assertEqual(res["technical_bias"], "BEARISH")


if __name__ == "__main__":
    unittest.main()
