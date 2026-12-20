import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
import cloud_observer_watchdog as watchdog


class WatchdogTests(unittest.TestCase):
    def test_launchers_excluded_real_duplicates_still_detected(self):
        script = str(watchdog.ROOT / 'scripts/live_shadow_signals.py')
        commands = [
            ['/usr/bin/flock', '-n', '/tmp/shadow.lock', '/usr/bin/nice', '-n', '10', '/venv/bin/python', script],
            ['/usr/bin/nice', '-n', '10', '/venv/bin/python', script, '--worker', 'continuation'],
            ['/venv/bin/python', script],
            ['/usr/bin/python3.12', '-u', script],
            ['/venv/bin/python', script, '--worker', 'continuation'],
            ['/venv/bin/python', script, '--worker', 'continuation_ema9_5'],
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for pid, args in enumerate(commands, 1):
                path = root / str(pid)
                path.mkdir()
                (path / 'cmdline').write_bytes(('\0'.join(args) + '\0').encode())
                (path / 'stat').write_text(f'{pid} (process) S 0')
            counts = watchdog.process_counts(root)
            self.assertEqual(counts, dict(supervisor=2, continuation=1, continuation_ema9_5=1))
            self.assertIn('supervisor', watchdog.assess(counts)[0])

    def test_date_and_cutoff_guards(self):
        for day,hour,minute,expected in [(21,9,11,False),(21,9,12,True),
                                        (21,15,24,True),(21,15,25,False),(22,10,0,False)]:
            self.assertEqual(watchdog.active(datetime(2026,10,day,hour,minute,tzinfo=watchdog.IST)),expected)

    def test_process_identity_and_zombies(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            for pid,policy,state in [(1,None,'S'),(2,'continuation','S'),(3,'continuation_ema9_5','Z')]:
                path=root/str(pid);path.mkdir()
                args=['python',str(watchdog.ROOT/'scripts/live_shadow_signals.py')]
                if policy:args+=['--worker',policy]
                (path/'cmdline').write_bytes(('\0'.join(args)+'\0').encode())
                (path/'stat').write_text(f'{pid} (python) {state} 0')
            counts=watchdog.process_counts(root)
            self.assertEqual(counts,dict(supervisor=1,continuation=1,continuation_ema9_5=0))
            self.assertIn('continuation_ema9_5',watchdog.assess(counts)[0])

    def test_same_incident_keeps_delivery_key_and_recurrence_gets_new_key(self):
        now=datetime(2026,10,21,10,0,tzinfo=watchdog.IST)
        good=dict(supervisor=1,continuation=1,continuation_ema9_5=1)
        bad=dict(good,continuation=0)
        with tempfile.TemporaryDirectory() as temp,patch.object(watchdog,'notify',return_value=True) as notify:
            directory=Path(temp)
            watchdog.check(now,good,directory)
            notify.assert_not_called()
            watchdog.check(now,bad,directory)
            first=notify.call_args.args[1]
            watchdog.check(now,bad,directory)
            self.assertEqual(notify.call_args.args[1],first)
            watchdog.check(now,good,directory)
            watchdog.check(now,bad,directory)
            self.assertNotEqual(notify.call_args.args[1],first)


if __name__ == '__main__':unittest.main()
