import copy
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import backtest_production_replay as replay

# F2: a trimmed, redacted copy of the 19 Oct log and the config of that day,
# so the tests no longer depend on logs/ retention or today's live config.
FIXTURES=Path(__file__).resolve().parent/'test_fixtures'
LOG=FIXTURES/'stage10_output_20261019_trimmed.log'
CONFIG=FIXTURES/'production_config_20261019.json'


class ProductionReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshots, _, _ = replay.parse_log(LOG)
        cls.winner=next(s for s in cls.snapshots if str(s['time'])=='2026-10-19 12:03:36')

    def run_replay(self, snapshots, policy='continuation', order='monitor_first'):
        with tempfile.TemporaryDirectory() as temp:
            result=replay.replay(snapshots,policy,order,Path(temp)/'run',config_path=CONFIG)
            return result

    def test_production_checks_retain_winner_but_strict_does_not(self):
        data=[s for s in self.snapshots if datetime(2026,10,19,12,3,36)<=s['time']<=datetime(2026,10,19,12,4,36)]
        before=copy.deepcopy(data)
        candidate=self.run_replay(data)
        strict=self.run_replay(data,'strict')
        self.assertEqual(candidate['trades'],1)
        self.assertAlmostEqual(candidate['points'],22.6)
        self.assertEqual(strict['trades'],0)
        for method in ('evaluate_near_strike_support','_v14_spike_entry_gate',
                       '_v14_evaluate_price_momentum_and_structure_gates',
                       'select_contract','validate_weekly_nifty_expiry_for_trade',
                       '_v14_initial_risk','_v14_should_exit','_v14_update_trailing'):
            self.assertGreater(candidate['coverage'].get(method,0),0,method)
        self.assertEqual(data,before)
        self.assertEqual(candidate['entries_without_structure'],1)

    def test_near_strike_rejection_cannot_be_bypassed(self):
        with patch.object(replay.engine,'evaluate_near_strike_support',return_value=(False,'TEST_BLOCK')):
            result=self.run_replay([self.winner])
        self.assertEqual(result['trades'],0)
        self.assertIsNone(result['unresolved'])
        self.assertNotIn('evaluate_mode_entry_gate',result['coverage'])

    def test_momentum_rejection_cannot_be_bypassed(self):
        with patch.object(replay.engine.PaperTradeManager,
                          '_v14_evaluate_price_momentum_and_structure_gates',
                          return_value=(False,'TEST_BLOCK')):
            result=self.run_replay([self.winner])
        self.assertIsNone(result['unresolved'])
        self.assertNotIn('validate_weekly_nifty_expiry_for_trade',result['coverage'])

    def test_broker_never_reuses_quotes_across_snapshots_or_expiries(self):
        broker=replay.SnapshotBroker()
        broker.advance(self.winner)
        key=next(iter(self.winner['chain']))
        symbol='NFO:'+broker.cache[key]
        self.assertIn(symbol,broker.ltp([symbol]))
        next_snapshot=dict(self.winner,chain={})
        broker.advance(next_snapshot)
        self.assertEqual(broker.ltp([symbol]),{})
        self.assertEqual(broker.ltp(['NFO:REPLAY_2099-01-01_23050_PE']),{})

    def test_state_and_global_patches_are_restored(self):
        old_clock=replay.engine.datetime
        old_gate=replay.engine.evaluate_mode_entry_gate
        first=self.run_replay([self.winner])
        second=self.run_replay([self.winner])
        self.assertEqual(first,second)
        self.assertIs(replay.engine.datetime,old_clock)
        self.assertIs(replay.engine.evaluate_mode_entry_gate,old_gate)
        self.assertIsNotNone(first['unresolved'])

    def test_factory_uses_production_runtime_overrides(self):
        result=self.run_replay([self.winner],'strict')
        self.assertEqual(result['effective']['v14_trailing_trigger'],30)
        self.assertEqual(result['effective']['v14_trailing_distance'],12)
        # run_stage10 sets the distance from contracts.search_points (200 in the config).
        self.assertEqual(result['effective']['normal_max_strike_distance_points'],200)

    def test_real_production_target_and_stop_paths_execute(self):
        # Synthetic prices test code paths; these are not historical evidence.
        for price,reason in ((140,'TARGET_FAST'),(90,'V14_EMERGENCY_SL')):
            next_snapshot=copy.deepcopy(self.winner)
            next_snapshot['time']=datetime(2026,10,19,12,4,36)
            next_snapshot['chain'][('2026-10-19',23050,'PE')]['price']=price
            with tempfile.TemporaryDirectory() as temp:
                folder=Path(temp)/'run'
                result=replay.replay([self.winner,next_snapshot],'continuation','monitor_first',folder,config_path=CONFIG)
                self.assertEqual(result['trades'],1)
                self.assertIn(reason,(folder/'trades.csv').read_text())

    def test_cutoff_uses_production_force_exit_with_observed_quote(self):
        first=copy.deepcopy(self.winner)
        first['time']=datetime(2026,10,19,15,19,36)
        data=[first]
        for minute in range(20,26):
            s=copy.deepcopy(first)
            s['time']=datetime(2026,10,19,15,minute,0)
            data.append(s)
        result=self.run_replay(data)
        self.assertEqual(result['coverage']['market_close_position'],1)
        self.assertIsNone(result['unresolved'])
        self.assertEqual(result['trades'],1)

    def test_network_block_is_not_swallowed_by_production_exception_handlers(self):
        with self.assertRaises(replay.NoNetworkError):
            try:
                replay.forbid_network()
            except Exception:
                self.fail('Network block was swallowed')


if __name__=='__main__':
    unittest.main()
