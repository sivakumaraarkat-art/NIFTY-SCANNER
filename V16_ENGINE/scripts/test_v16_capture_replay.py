"""Capture replay and the nightly comparison's check against the live trades."""
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import v16_capture_replay as vcr
import v16_nightly_compare as nightly


def event(kind, second, **data):
    return dict(kind=kind, received_at=f"2026-12-21T04:00:{second:02d}.000000+00:00",
                dropped=0, writer_errors=0, **data)


def write(folder, events, name="20261221T033006_abc.jsonl"):
    path = Path(folder) / name
    path.write_text("\n".join(json.dumps(e) for e in events) + '\n{"half', encoding="utf-8")
    return path


REPORT = dict(aggregated_bias="NEUTRAL", current_price=None)
TRADE = dict(entry_time="2026-12-21 10:00:00", exit_time="2026-12-21 10:05:00",
             strike=25650, kind="PE", entry=120.0, exit=130.0, reason="TARGET_FAST")


class CaptureReplayTests(unittest.TestCase):
    def test_report_gets_only_the_quotes_live_fetched_for_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = lambda p: {"NFO:X": {"last_price": p}}
            path = write(tmp, [
                event("quotes", 1, source="MainThread", quotes=row(1.0)),
                event("stage9_input", 2, report=REPORT, stage8_lines=[]),
                event("quotes", 3, source="replay-options", quotes=row(2.0)),
                event("quotes", 4, source="MainThread", quotes=row(3.0)),
                event("stage9_complete", 5, report=dict(REPORT, current_price=25600.0)),
                event("quotes", 6, source="MainThread", quotes=row(4.0)),
                event("session_end", 7)])
            self.assertEqual(vcr.find_captures(Path(tmp), "20261221"), [path])
            self.assertEqual(vcr.find_captures(Path(tmp), "20261220"), [])
            events, quality = vcr.load_events([path])
        report = next(e for e in events if e["kind"] == "stage9_input")
        self.assertEqual(report["spot_used"], 25600.0)
        self.assertEqual(report["quotes_used"], [row(3.0)])
        self.assertTrue(quality["ended"])

    def test_broker_returns_no_stale_price(self):
        clock = vcr.bpr.ReplayClock
        start = vcr._ist("2026-12-21T04:00:00+00:00")
        with patch.object(clock, "value", start):
            broker = vcr.CaptureBroker(clock)
            broker.update("NFO:X", 100.0, start)
            self.assertEqual(broker.ltp("NFO:X"), {"NFO:X": {"last_price": 100.0}})
            clock.value = start + timedelta(seconds=vcr.MAX_QUOTE_AGE_SECONDS + 1)
            self.assertEqual(broker.ltp(["NFO:X", "NFO:Y"]), {})

    def test_overextended_block_expires_only_after_the_limit(self):
        start = vcr._ist("2026-12-21T04:00:00+00:00")

        class Paper:
            pre_spike_extreme_price = 25700.0

            def sample_spike_fast(self, price, now=None, **kw):
                return (False,)

            def _v148_select_entry_mode(self, report, bias, ltp, gate):
                return ("NORMAL" if self.pre_spike_extreme_price is None else "BLOCKED", "")
        paper = Paper()
        new = vcr.overextended_expiry(paper, 60)
        new["sample_spike_fast"](25700.0, start)
        select = lambda: new["_v148_select_entry_mode"]({}, "BEARISH", 25600.0, None)[0]
        with patch.object(vcr.engine, "datetime", vcr.bpr.ReplayClock), \
                patch.object(vcr.bpr.ReplayClock, "value", start + timedelta(minutes=59)):
            self.assertEqual(select(), "BLOCKED")
            vcr.bpr.ReplayClock.value = start + timedelta(minutes=60)
            self.assertEqual(select(), "NORMAL")
        self.assertEqual(paper.pre_spike_extreme_price, 25700.0)

    def test_mismatch(self):
        self.assertIsNone(vcr.mismatch([], []))
        self.assertIsNone(vcr.mismatch([TRADE], [dict(TRADE, strike="25650", exit=129.0)]))
        self.assertIn("live took 0", vcr.mismatch([], [TRADE]))
        self.assertIn("replay 25700PE", vcr.mismatch([TRADE], [dict(TRADE, strike=25700)]))
        self.assertIsNotNone(vcr.mismatch([TRADE], [dict(TRADE, entry_time="2026-12-21 10:02:00")]))

    def test_live_trades_reads_only_closes(self):
        fields = ["event", "entry_time", "exit_time", "strike", "option_type",
                  "option_entry_ltp", "option_exit_ltp", "reason"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.csv"
            self.assertIsNone(vcr.live_trades(path))
            with path.open("w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(fields)
                w.writerow(["SPIKE_ALERT"] + [""] * 7)
                w.writerow(["OPEN", TRADE["entry_time"], "", 25650, "PE", 120, "", ""])
                w.writerow(["CLOSE", TRADE["entry_time"], TRADE["exit_time"], 25650, "PE", 120, 130, "TARGET_FAST"])
            self.assertEqual(vcr.live_trades(path), [TRADE])


class NightlyCheckTests(unittest.TestCase):
    def run_main(self, live, replayed, captures=("c",)):
        """Run main() for one day; returns (printed text, saved history rows)."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "stage10_output_20261221.log").write_bytes(b"x" * 500_001)
            history, out = tmp / "compare" / "h.csv", io.StringIO()
            with patch.object(nightly, "LOG_DIR", tmp), patch.object(nightly, "HISTORY", history), \
                    patch.object(vcr, "find_captures", return_value=list(captures)), \
                    patch.object(vcr, "load_events", return_value=([], dict(files=1))), \
                    patch.object(vcr, "live_trades", return_value=live), \
                    patch.object(nightly, "replay_capture_day", return_value=replayed), \
                    patch.object(nightly, "replay_day", return_value=replayed), \
                    patch("sys.argv", ["x", "--day", "20261221", "--no-telegram"]), redirect_stdout(out):
                self.assertEqual(nightly.main(), 0)
                return out.getvalue(), nightly.load_history()

    def test_matching_day_is_counted(self):
        text, rows = self.run_main([TRADE], [TRADE])
        self.assertIn("Replay matches the live trades", text)
        self.assertEqual({r["variant"] for r in rows}, set(nightly.VARIANTS))

    def test_mismatch_and_missing_capture_are_not_counted(self):
        text, rows = self.run_main([], [TRADE, TRADE])
        self.assertIn("Not counted: live took 0 trade(s), the replay took 2", text)
        self.assertEqual(rows, [])
        text, rows = self.run_main([TRADE], [TRADE], captures=())
        self.assertIn("approximate", text)
        self.assertNotIn("Cand C (overextended block ends after 60 min): <code>1</code>", text)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
