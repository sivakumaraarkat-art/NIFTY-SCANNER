"""Offline scanner transport/aggregation regressions; no strategy thresholds changed."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch
import index_oi_scanner_stage9 as stage9


def block(bias):
    return ["STAGE 8 - MARKET BIAS\n",
            "REPORT_JSON: " + json.dumps(dict(market_bias=bias, confidence="HIGH",
                signal_quality="STRONG",volume_ratio=1.5,volume_status="HIGH",
                technical_bias="BULLISH",pcr=1.2)) + "\n",
            "STAGE 8 IS ANALYSIS ONLY.\n"]


class Stage9AuditTests(unittest.TestCase):
    def run_wrapper(self, lines, rc=0):
        proc=Mock()
        proc.stdout=iter(lines)
        proc.wait.return_value=rc
        proc.poll.return_value=rc
        with patch.object(stage9.subprocess,'Popen',return_value=proc), \
             patch.object(stage9,'print_stage9_report',return_value='BULLISH') as report, \
             redirect_stdout(io.StringIO()):
            result=stage9.run_wrapper(30,0,3,2,[])
        return result,report

    def test_invalid_cycle_does_not_reemit_previous_trade_report(self):
        _,report=self.run_wrapper(block('BULLISH')*3+block(None))
        self.assertEqual(report.call_count,1)

    def test_invalid_cycle_requires_fresh_confirmation_window(self):
        _,report=self.run_wrapper(block('BULLISH')*3+block(None)+block('BULLISH')*2)
        self.assertEqual(report.call_count,1)

    def test_nonzero_child_exit_is_returned(self):
        result,_=self.run_wrapper([],rc=7)
        self.assertEqual(result,7)

    def test_valid_window_rule_unchanged(self):
        result,report=self.run_wrapper(block('BULLISH')*4)
        self.assertEqual(result,0)
        self.assertEqual(report.call_count,2)
        self.assertEqual(report.call_args.args[:3],(['BULLISH']*3,
             stage9.parse_stage8_block(block('BULLISH')),2))

    def test_nonstring_bias_is_invalid_instead_of_crashing(self):
        _,report=self.run_wrapper(block('BULLISH')*3+block(123))
        self.assertEqual(report.call_count,1)


if __name__=='__main__':unittest.main()
