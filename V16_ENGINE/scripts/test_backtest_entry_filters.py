import copy
import unittest
from datetime import datetime, timedelta

from backtest_entry_filters import accepts, metrics, simulate


KEY = ('2026-10-19', 23050, 'PE')


def snapshot(seconds=0, price=110, delta=0.35, ratio=1.014):
    return dict(time=datetime(2026, 10, 19, 12, 0)+timedelta(seconds=seconds),
                spot=23000, expiry=KEY[0], ema9=23000, ema20=23020,
                chain={KEY:dict(price=price, delta=delta, oi=100, doi=10)},
                report=dict(aggregated_bias='BEARISH', technical_bias='BEARISH',
                            final_bias='BEARISH', bias_consistency='STRONG',
                            confidence='MEDIUM', signal_quality='MODERATE',
                            volume_status='NORMAL', volume_ratio=ratio, pcr=0.9))


class FilterBacktestTests(unittest.TestCase):
    def test_continuation_keeps_medium_setup_without_lowering_volume_floor(self):
        s = snapshot()
        self.assertTrue(accepts('selective_continuation', s, KEY))
        self.assertFalse(accepts('strict', s, KEY))
        self.assertFalse(accepts('selective_continuation', snapshot(ratio=.827), KEY))
        self.assertFalse(accepts('selective_continuation', snapshot(delta=-.8), KEY))

    def test_continuation_requires_alignment_consistency_and_quote(self):
        for change in ('ema', 'consistency', 'quote', 'pcr'):
            s = snapshot()
            if change == 'ema': s['ema9'] = 23030
            if change == 'consistency': s['report']['bias_consistency'] = 'CONFIRMED'
            if change == 'quote': s['chain'] = {}
            if change == 'pcr': s['report']['pcr'] = 1.5
            with self.subTest(change=change):
                self.assertFalse(accepts('selective_continuation', s, KEY))

    def test_exit_uses_observed_quote_and_does_not_peek_at_future(self):
        start = snapshot()
        before = copy.deepcopy(start)
        trades, unresolved = simulate([start], 'selective_continuation')
        self.assertEqual(trades, [])
        self.assertEqual(len(unresolved), 1)
        trades, unresolved = simulate([start, snapshot(30, 135)], 'selective_continuation')
        self.assertEqual(trades[0]['pnl'], 25)
        self.assertEqual(trades[0]['entry_time'], str(start['time']))
        self.assertEqual(start, before)

    def test_quote_gap_censors_instead_of_fabricating_a_fill(self):
        trades, unresolved = simulate([snapshot(), snapshot(120, 140)], 'base')
        self.assertFalse(trades)
        self.assertEqual(unresolved[0]['reason'], 'QUOTE_GAP_OVER_90S')

    def test_different_expiry_cannot_close_the_open_contract(self):
        other = snapshot(30, 140)
        other['chain'] = {('2026-10-26', 23050, 'PE'): other['chain'][KEY]}
        trades, unresolved = simulate([snapshot(), other], 'base')
        self.assertFalse(trades)
        self.assertEqual(len(unresolved), 1)

    def test_loss_cooldown_prevents_immediate_reentry(self):
        trades, unresolved = simulate([snapshot(), snapshot(30, 95),
                                       snapshot(60, 110), snapshot(90, 140)], 'base')
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]['pnl'], -15)
        self.assertFalse(unresolved)

    def test_costs_and_drawdown(self):
        self.assertEqual(metrics([{'pnl': 10}, {'pnl': -5}, {'pnl': 1}], 2),
                         dict(trades=3, wins=1, points=0, max_drawdown=8))


if __name__ == '__main__':
    unittest.main()
