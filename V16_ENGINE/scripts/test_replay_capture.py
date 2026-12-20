import copy
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import replay_capture as capture
import shadow_continuation as shadow
import backtest_production_replay as replay

FIXTURES=Path(__file__).resolve().parent/'test_fixtures'


class CaptureTests(unittest.TestCase):
    def test_ema9_variant_separates_recorded_setups_and_preserves_strict(self):
        strict=Mock(return_value=(False,'STRICT_REJECT'))
        broker=SimpleNamespace(snapshot={})
        with patch.object(replay,'continuation_gate',return_value=(True,'CONTINUATION_CONFIRMED')):
            for bias,spot,ema,expected in [('BULLISH',23300.55,23297.96,False),
                                          ('BEARISH',22981.20,23000.63,True),
                                          ('BULLISH',105,100,True),
                                          ('BEARISH',95.01,100,False)]:
                broker.snapshot=dict(spot=spot,ema9=ema)
                report=dict(aggregated_bias=bias)
                self.assertEqual(shadow.shadow_gate('continuation_ema9_5',None,broker,strict,report,'NORMAL')[0],expected)
                self.assertTrue(shadow.shadow_gate('continuation',None,broker,strict,report,'NORMAL')[0])
            strict.return_value=(True,'NORMAL_ENTRY_GATE_CLEAR')
            broker.snapshot={}
            self.assertEqual(shadow.shadow_gate('continuation_ema9_5',None,broker,strict,{},'NORMAL'),strict.return_value)

    def test_proxy_preserves_response_and_exception_when_logging_fails(self):
        response={'NSE:NIFTY 50':{'last_price':23000}}
        client=Mock();client.ltp.return_value=response
        sink=Mock();sink.emit.side_effect=OSError('disk')
        broker=capture.CapturedBroker(client,sink)
        self.assertIs(broker.ltp(['NSE:NIFTY 50']),response)
        error=RuntimeError('broker failed')
        client.ltp.side_effect=error
        with self.assertRaises(RuntimeError) as raised:broker.ltp(['NSE:NIFTY 50'])
        self.assertIs(raised.exception,error)

    def test_journal_concurrent_producers_preserve_sequence_and_footer(self):
        with tempfile.TemporaryDirectory() as temp:
            journal=capture.Journal(temp)
            journal.emit('session_start',initial_position=None)
            threads=[threading.Thread(target=lambda:[journal.emit('test',value=i) for i in range(30)]) for _ in range(3)]
            for thread in threads:thread.start()
            for thread in threads:thread.join()
            journal.close();journal.close()
            events=shadow.read_journal(journal.path)
            self.assertEqual(len(events),92)
            self.assertEqual(events[-1]['kind'],'session_end')

    def test_queue_overflow_returns_promptly_and_is_counted(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(threading.Thread,'start'):
                journal=capture.Journal(temp,capacity=1)
            try:
                self.assertTrue(journal.emit('first'))
                self.assertFalse(journal.emit('second'))
                self.assertEqual(journal.dropped,1)
            finally:journal.handle.close()

    def test_sampling_retains_old_contracts_and_does_not_touch_position(self):
        obj=object.__new__(capture.Capture)
        obj.last_cache=None;obj.retained=set();obj.spot=23000
        obj.paper=SimpleNamespace(option_symbol=None,position=None)
        obj.cache_provider=lambda:{('2026-10-19',23000,'PE'):'OLD',
                                   ('2026-10-19',23500,'PE'):'NEW'}
        obj.emit=Mock()
        obj.broker=Mock();obj.broker.ltp.side_effect=lambda symbols:{s:{'last_price':100} for s in symbols}
        obj.sample_options_once();obj.spot=23500;obj.sample_options_once()
        self.assertEqual(obj.broker.ltp.call_args.args[0],['NFO:NEW','NFO:OLD'])
        self.assertIsNone(obj.paper.position)

    def test_capture_setup_failure_keeps_original_broker(self):
        broker=object()
        with patch.object(capture,'Capture',side_effect=OSError('disk')):
            result=capture.start_capture(broker,None,SimpleNamespace(),'',None,None)
        self.assertIs(result.broker,broker)

    def test_incomplete_or_dropped_journal_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'bad.jsonl'
            event=dict(schema=1,seq=1,kind='session_start',received_at='2026-10-19T06:00:00+00:00',monotonic_ns=1)
            p.write_text(json.dumps(event)+'\n')
            with self.assertRaises(ValueError):shadow.read_journal(p)
            event.update(kind='session_end',seq=3)
            with p.open('a') as f:f.write(json.dumps(event)+'\n')
            with self.assertRaises(ValueError):shadow.read_journal(p)

    def test_shadow_rejects_stale_quotes(self):
        broker=shadow.JournalBroker()
        t=datetime(2026,10,19,6,0,tzinfo=timezone.utc)
        broker.consume(dict(kind='quotes',received_at=t.isoformat(),quotes={'NFO:X':{'last_price':100}}))
        self.assertEqual(broker.ltp(['NFO:X'])['NFO:X']['last_price'],100)
        broker.now=t+timedelta(seconds=6)
        self.assertEqual(broker.ltp(['NFO:X']),{})

    def test_dense_shadow_stream_uses_structure_and_keeps_continuation(self):
        snapshots,_,_=replay.parse_log(FIXTURES/'stage10_output_20261019_trimmed.log')
        s=next(s for s in snapshots if str(s['time'])=='2026-10-19 12:03:36')
        start=s['time'].replace(tzinfo=replay.engine.IST)-timedelta(minutes=11)
        args=replay.engine.apply_runtime_config(replay.engine.build_arg_parser().parse_args(
            ['--config-path',str(FIXTURES/'production_config_20261019.json')]))
        events=[]
        def event(kind,t,**kw):
            events.append(dict(kind=kind,received_at=t.isoformat(),**kw))
        event('session_start',start,args=vars(args))
        contracts=[dict(expiry=k[0],strike=k[1],kind=k[2],symbol=f'TEST{k[1]}{k[2]}') for k in s['chain']]
        event('instrument_cache',start,contracts=contracts)
        for i in range(331):
            t=start+timedelta(seconds=2*i)
            event('quotes',t,quotes={'NSE:NIFTY 50':{'last_price':s['spot']}})
            event('spot_sample',t,price=s['spot'])
        quotes={'NFO:'+c['symbol']:{'last_price':s['chain'][(c['expiry'],c['strike'],c['kind'])]['price']} for c in contracts}
        event('quotes',t,quotes=quotes)
        event('stage9_complete',t,report=s['report'],stage8_lines=s['stage8_lines'])
        t+=timedelta(seconds=60)
        event('quotes',t,quotes={'NSE:NIFTY 50':{'last_price':s['spot']},'NFO:TEST23050PE':{'last_price':140}})
        event('option_sample',t,requested=['NFO:TEST23050PE'])
        with tempfile.TemporaryDirectory() as temp:
            observed=[]
            strict=shadow.run_shadow(events,'strict',Path(temp)/'strict')
            candidate=shadow.run_shadow(events,'continuation',Path(temp)/'candidate',observer=observed.append)
            ema=shadow.run_shadow(events,'continuation_ema9_5',Path(temp)/'ema')
        self.assertEqual(strict['trades'],0)
        self.assertEqual(candidate['trades'],1)
        self.assertEqual(candidate['entries_without_structure'],0)
        self.assertAlmostEqual(candidate['points'],29.65)
        self.assertEqual(ema['points'],candidate['points'])
        self.assertEqual([e['event'] for e in observed],['entry','exit'])
        self.assertEqual(observed[0]['strike'],23050)
        self.assertEqual(observed[0]['entry'],110.35)
        self.assertAlmostEqual(observed[1]['pnl'],29.65)


if __name__=='__main__':unittest.main()
