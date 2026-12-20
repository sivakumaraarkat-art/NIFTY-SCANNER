import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import live_shadow_signals as live


class SignalTests(unittest.TestCase):
    def test_recovery_suppresses_history_but_not_new_signals_or_failures(self):
        cutoff = datetime(2026,10,21,10,40,tzinfo=live.IST)
        for kind in ('entry', 'exit'):
            for seconds, expected in ((-60, True), (0, True), (1, False)):
                event = dict(event=kind, observed_at=(cutoff+timedelta(seconds=seconds)).isoformat())
                self.assertEqual(live.historical_recovery_event(event, cutoff), expected)
                self.assertFalse(live.historical_recovery_event(event, None))
        self.assertFalse(live.historical_recovery_event(dict(event='halted'), cutoff))

    def events(self):
        t=datetime(2026,10,21,9,15,tzinfo=live.IST)
        return [dict(kind=k,schema=1,seq=i+1,monotonic_ns=i,
                     received_at=(t+timedelta(seconds=i)).isoformat())
                for i,k in enumerate(('session_start','spot_sample','option_sample','session_end'))]

    def read(self,events):
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                return datetime(2026,10,21,9,15,10,tzinfo=live.IST)
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'capture.jsonl'
            path.write_text(''.join(json.dumps(e)+'\n' for e in events))
            with patch.object(live,'verify_sources'),patch.object(live,'datetime',Clock):
                return list(live.JournalTail(path))

    def test_stream_preserves_order_and_stops_at_footer(self):
        self.assertEqual(self.read(self.events()),self.events())

    def test_drops_and_sequence_holes_halt(self):
        for field,value in [('dropped',1),('seq',99)]:
            events=self.events()
            events[1][field]=value
            with self.assertRaises(ValueError):self.read(events)

    def test_long_sample_gap_halts(self):
        events=self.events()
        events[2]['kind']='spot_sample'
        events[2]['received_at']='2026-10-21T09:16:00+05:30'
        with self.assertRaises(ValueError):self.read(events)

    def test_source_and_initial_position_checks(self):
        with self.assertRaises(ValueError):
            live.verify_sources(dict(kind='session_start',initial_position='LONG'))
        with self.assertRaises(ValueError):
            live.verify_sources(dict(kind='session_start',hashes={}))

    def test_messages_are_test_only_and_show_coverage_warning(self):
        event=dict(event='entry',policy='continuation_ema9_5',observed_at='2026-10-21T10:00:00+05:30',
                   id='test',strike=23050,kind='PE',entry=110.35,stop=98.35,target=131.95,
                   expiry='2026-10-26',mode='NORMAL',structure_available=False)
        text=live.format_signal(event)
        self.assertIn('TEST / SHADOW ONLY',text)
        self.assertIn('DATA LIMITED',text)
        self.assertIn('No order placed',text)

    def test_delivery_attempt_deduplicated_even_after_timeout(self):
        import telegram_gui
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(telegram_gui,'get_telegram_gui',
                              return_value=SimpleNamespace(configured=True,bot_token='fake',chat_ids=['fake'])):
                with patch('requests.post',side_effect=TimeoutError()) as post:
                    path=Path(temp)/'delivery.json'
                    live.send_once('test','entry1',path)
                    live.send_once('test','entry1',path)
                    self.assertEqual(post.call_count,1)
                    self.assertIn('delivery_uncertain',path.read_text())


if __name__=='__main__':unittest.main()
