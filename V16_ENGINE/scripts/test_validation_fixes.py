"""Offline regression checks; no broker calls or notification side effects."""
import ast
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import unittest
import pandas as pd
from audit_morning_gates import load_gate_functions

ROOT = Path(__file__).resolve().parent
IST = ZoneInfo('Asia/Kolkata')


class Clock(datetime):
    value = datetime(2026, 10, 14, 9, 21, 5, tzinfo=IST)

    @classmethod
    def now(cls, tz=None):
        return cls.value if tz else cls.value.replace(tzinfo=None)


def scanner_functions():
    names = {'get_3minute_candles', 'calculate_vwap', 'calculate_ema',
             'calculate_technical_analysis'}
    tree = ast.parse((ROOT / 'index_oi_scanner_stage8.py').read_text())
    ns = dict(pd=pd, datetime=Clock, timedelta=timedelta, IST=IST,
              CANDLE_INTERVAL='3minute', _CANDLE_CACHE={},
              time=SimpleNamespace(sleep=lambda seconds: None))
    exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef)
                                 and n.name in names], type_ignores=[]), 'scanner', 'exec'), ns)
    return ns


def candle(day, hour, minute, price=100):
    return dict(date=datetime(2026, 10, day, hour, minute, tzinfo=IST),
                open=price, high=price, low=price, close=price, volume=100)


class FixTests(unittest.TestCase):
    def setUp(self):
        Clock.value = datetime(2026, 10, 14, 9, 21, 5, tzinfo=IST)

    def test_confidence_and_other_guards(self):
        gate = load_gate_functions(ROOT / 'NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py')['evaluate_entry_gate']
        report = dict(aggregated_bias='BEARISH', bias_consistency='CONFIRMED',
                      confidence='MEDIUM', signal_quality='MODERATE', volume_status='NORMAL',
                      volume_ratio=1, technical_bias='BEARISH', final_bias='BEARISH', pcr=1.03)
        self.assertTrue(gate(report)[0])
        for field, value, reason in [('confidence','LOW','CONFIDENCE_BELOW_MEDIUM'),
                                     ('volume_status','LOW','VOLUME_NOT_CONFIRMED'),
                                     ('pcr',1.36,'PCR_CONTRADICTS_DIRECTION'),
                                     ('technical_bias','BULLISH','TECHNICAL_BIAS_MISMATCH'),
                                     ('final_bias','BEARISH WITH CAUTION','FINAL_BIAS_CAUTION')]:
            self.assertEqual(gate(dict(report, **{field:value})), (False,reason))

        # The V14.9 PCR tolerance is intentionally broad: 0.65-1.35 is
        # accepted for either directional bias; only values beyond the
        # directional extreme should block an entry.
        self.assertTrue(gate(dict(report, pcr=1.20))[0])
        self.assertFalse(gate(dict(report, pcr=1.36))[0])
        bullish = dict(report, aggregated_bias='BULLISH', technical_bias='BULLISH',
                       final_bias='BULLISH')
        self.assertTrue(gate(dict(bullish, pcr=0.70))[0])
        self.assertFalse(gate(dict(bullish, pcr=0.64))[0])

    def test_vwap_session_and_warmup(self):
        ns = scanner_functions()
        historical = [candle(13, 10, i, 500) for i in range(25)]
        result = ns['calculate_technical_analysis'](pd.DataFrame(historical),100)
        self.assertIsNone(result['vwap'])
        self.assertIsNotNone(result['ema20'])
        result = ns['calculate_technical_analysis'](pd.DataFrame(historical+[candle(14,9,15,100)]),100)
        self.assertEqual(result['vwap'],100)

    def test_cache_boundary_and_copy(self):
        ns = scanner_functions()
        calls=[]
        def fetch(*args):
            calls.append(args)
            return [candle(14,9,m) for m in (15,18,21)]
        kite=SimpleNamespace(historical_data=fetch)
        first=ns['get_3minute_candles'](kite,1)
        self.assertEqual(len(first),2)
        first.loc[first.index[-1],'volume']=999
        self.assertEqual(ns['get_3minute_candles'](kite,1).iloc[-1]['volume'],100)
        self.assertEqual(len(calls),1)
        Clock.value=datetime(2026,10,14,9,24,5,tzinfo=IST)
        self.assertEqual(len(ns['get_3minute_candles'](kite,1)),3)
        self.assertEqual(len(calls),2)

    def test_rate_limit_is_bounded_and_stale_rejected(self):
        ns=scanner_functions(); calls=[]
        def fail(*args):
            calls.append(1)
            raise RuntimeError('Too many requests')
        with self.assertRaisesRegex(RuntimeError,'Too many requests'):
            ns['get_3minute_candles'](SimpleNamespace(historical_data=fail),1)
        self.assertEqual(len(calls),3)
        self.assertFalse(ns['_CANDLE_CACHE'])
        with self.assertRaisesRegex(RuntimeError,'STALE_CANDLE_DATA'):
            ns['get_3minute_candles'](SimpleNamespace(historical_data=lambda *a:[candle(14,9,15)]),1)

    def test_syntax(self):
        for path in ROOT.glob('*.py'):
            ast.parse(path.read_text(encoding='utf-8-sig'))


if __name__ == '__main__':
    unittest.main()
