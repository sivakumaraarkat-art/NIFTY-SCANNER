"""Paper desk tests with a scripted fake feed (no network, no Kite).

Run:  .venv\\Scripts\\python.exe -m unittest discover -s paper_desk\\tests -v
"""
import contextlib
import io
import json
import math
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

import engine  # noqa: E402
import signals  # noqa: E402
import v16_rules  # noqa: E402
from feed import IST, IndexSetup  # noqa: E402

TUE = date(2026, 12, 22)        # a normal NSE trading day
NEXT_TUE = date(2026, 12, 29)


def at(h, m, day=TUE):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


def chain_frame(name, spot, step, rows):
    """rows: [(strike, type, ltp, oi)] -> a chain frame like KiteFeed.chain."""
    return pd.DataFrame([dict(strike=s, type=t, symbol=f"{name}{s}{t}", ltp=l, volume=1000, oi=o,
                              bid=l - 0.1, ask=l + 0.1, oi_change=0) for s, t, l, o in rows])


class FakeFeed:
    kind = "TEST"

    def __init__(self):
        self.prices = {}

    def status(self):
        return {"connected": True}

    def option_quotes(self, items):
        return {sym: (self.prices[sym], self.prices[sym] - 0.1, self.prices[sym] + 0.1)
                for _, sym in items if sym in self.prices}


class Stub:
    def __init__(self, chain):
        self.chain = chain


def good_report(bias="BULLISH", spot=25800.0, **kw):
    r = dict(index="NIFTY", spot=spot, atm=25800, final_bias=bias, aggregated_bias=bias,
             bias_consistency="CONFIRMED", technical_bias=bias, confidence="MEDIUM",
             signal_quality="MODERATE", pcr=1.05, bullish_points=6 if bias == "BULLISH" else 1,
             bearish_points=1 if bias == "BULLISH" else 6, volume_status="NORMAL", volume_ratio=1.1)
    r.update(kw)
    return r


class DeskCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        engine.DATA_DIR = Path(self.tmp.name)
        self.feed = FakeFeed()
        self.desk = engine.PaperDesk(self.feed, mode="TEST", clock_gates=True)
        self.desk.holidays = {"2026-12-25"}
        self.desk.day = TUE
        self.out = contextlib.redirect_stdout(io.StringIO())
        self.out.__enter__()

    def tearDown(self):
        self.out.__exit__(None, None, None)
        self.tmp.cleanup()

    def add_index(self, name="NIFTY", expiry=NEXT_TUE, lot=65, rows=None, spot=25800.0, step=50):
        ex = "NFO" if name == "NIFTY" else "BFO"
        self.desk.setups[name] = IndexSetup(name=name, exchange=ex, spot_symbol="x", step=step,
                                            expiry=expiry, lot_size=lot)
        rows = rows or [(25700, "CE", 160.0, 900000), (25800, "CE", 120.0, 800000),
                        (25900, "PE", 150.0, 700000), (25800, "PE", 115.0, 950000)]
        self.desk.signals[name] = Stub(chain_frame(name, spot, step, rows))


class Stage9Tests(unittest.TestCase):
    def test_warming_up_until_three_cycles(self):
        self.assertEqual(signals.stage9_vote(["BULLISH", "BULLISH"], {})["bias_consistency"], "WARMING_UP")

    def test_two_of_three_confirms_and_three_is_strong(self):
        last = {"pcr": 1.0, "technical_bias": "BULLISH", "volume_status": "NORMAL"}
        v = signals.stage9_vote(["BULLISH", "NEUTRAL", "BULLISH"], last)
        self.assertEqual((v["final_bias"], v["bias_consistency"]), ("BULLISH", "CONFIRMED"))
        v = signals.stage9_vote(["BEARISH"] * 3, dict(last, technical_bias="BEARISH"))
        self.assertEqual((v["final_bias"], v["bias_consistency"]), ("BEARISH", "STRONG"))

    def test_caution_on_low_volume_or_trap(self):
        v = signals.stage9_vote(["BULLISH"] * 3, {"pcr": 1.0, "technical_bias": "BULLISH", "volume_status": "LOW"})
        self.assertEqual(v["final_bias"], "BULLISH WITH CAUTION")
        v = signals.stage9_vote(["BULLISH"] * 3, {"pcr": 1.0, "technical_bias": "CAUTION_BULL_TRAP",
                                                   "volume_status": "HIGH"})
        self.assertTrue(v["conflict"])

    def test_pcr_conflict_and_short_squeeze_override(self):
        base = {"technical_bias": "BULLISH", "volume_status": "HIGH"}
        self.assertFalse(signals.stage9_vote(["BULLISH"] * 3, dict(base, pcr=0.75))["conflict"])
        self.assertTrue(signals.stage9_vote(["BULLISH"] * 3, dict(base, pcr=0.50))["conflict"])

    def test_technical_combination_matches_stage8(self):
        spot = dict(ema9=2, ema20=1, ema_status="BULLISH", rejection_status="NONE", pattern_status="NONE")
        fut = dict(vwap=1, volume=10, average_volume=8, volume_ratio=1.25, vwap_status="ABOVE",
                   volume_status="NORMAL", is_climax=False)
        self.assertEqual(signals.combine_technicals(spot, fut)["technical_bias"], "BULLISH")
        self.assertEqual(signals.combine_technicals(dict(spot, rejection_status="BEARISH_REJECTION"), fut)
                         ["technical_bias"], "CAUTION_BULL_TRAP")
        self.assertEqual(signals.combine_technicals(spot, dict(fut, vwap_status="BELOW"))["technical_bias"],
                         "NEUTRAL")


class AccountingTests(DeskCase):
    def test_charges_are_reasonable(self):
        c = engine.charges("NFO", 120 * 65, 150 * 65)
        self.assertTrue(45 < c < 75, c)          # brokerage 40 + STT + fees

    def test_sizing_fits_30k(self):
        lots, _ = self.desk.lots_for(150, 13.5, 65)
        self.assertEqual(lots, 1)                 # 3% risk budget: 900 / 877 -> 1 lot
        lots, why = self.desk.lots_for(500, 45, 65)
        self.assertEqual(lots, 0)                 # 32,500 per lot > 30k cash
        self.assertIn("cash", why)

    def test_nifty_risk_is_exactly_v16(self):
        pos = engine.Position(trade_id="t", strategy="V16", index="NIFTY", exchange="NFO", option_symbol="X",
                              option_type="CE", option_strike=25800, expiry=str(NEXT_TUE), lots=1, lot_size=65,
                              entry_price=150, entry_time=at(10, 0).isoformat(), stop_loss=0, target=0,
                              v14_initial_risk_points=0)
        engine.setup_v16_risk(pos, 150.0, good_report(), 1.0)
        self.assertAlmostEqual(pos.v14_initial_risk_points, 13.5)
        self.assertAlmostEqual(pos.stop_loss, 136.5)
        self.assertAlmostEqual(pos.target, 150 + 13.5 * v16_rules.TARGET_R)

    def test_sensex_scaling(self):
        pos = engine.Position(trade_id="t", strategy="V16", index="SENSEX", exchange="BFO", option_symbol="X",
                              option_type="CE", option_strike=85000, expiry=str(NEXT_TUE), lots=1, lot_size=20,
                              entry_price=100, entry_time=at(10, 0).isoformat(), stop_loss=0, target=0,
                              v14_initial_risk_points=0)
        engine.setup_v16_risk(pos, 100.0, good_report(), 3.0)
        self.assertAlmostEqual(pos.v14_initial_risk_points, 24.0)   # 9% = 9 -> clamped up to 8x3


class V16FlowTests(DeskCase):
    def test_entry_then_target_exit_with_charges(self):
        self.add_index()
        self.desk._v16_entry("NIFTY", good_report(), at(10, 0))
        self.assertEqual(len(self.desk.positions), 1)
        p = self.desk.positions[0]
        self.assertEqual((p.option_type, p.lots, p.lot_size), ("CE", 1, 65))
        self.assertTrue(110 <= p.entry_price <= 220)
        self.feed.prices[p.option_symbol] = p.target + 1
        self.desk.monitor(at(10, 6))
        self.assertEqual(len(self.desk.positions), 0)
        t = self.desk.trades[-1]
        self.assertEqual(t["reason"], "TARGET")
        self.assertAlmostEqual(t["net_pnl"], t["gross_pnl"] - t["charges"], places=2)
        self.assertGreater(t["net_pnl"], 0)

    def test_stop_then_cooldown_and_contract_ban(self):
        self.add_index()
        self.desk._v16_entry("NIFTY", good_report(), at(10, 0))
        p = self.desk.positions[0]
        self.feed.prices[p.option_symbol] = p.stop_loss - 0.5
        self.desk.monitor(at(10, 3))
        self.assertIn(self.desk.trades[-1]["reason"], ("V16_STOP", "V16_EMERGENCY_SL"))
        self.desk._v16_entry("NIFTY", good_report(), at(10, 10))      # inside the 15-minute cooldown
        self.assertEqual(len(self.desk.positions), 0)
        self.desk._v16_entry("NIFTY", good_report(), at(10, 20))      # stopped contract banned for the day
        self.assertEqual(len(self.desk.positions), 1)
        self.assertNotEqual(self.desk.positions[0].option_strike, p.option_strike)

    def test_two_losses_lock_the_index(self):
        self.add_index(rows=[(25700, "CE", 160.0, 900000), (25750, "CE", 140.0, 800000)])
        for minute in (0, 20):
            self.desk._v16_entry("NIFTY", good_report(), at(11, minute))
            p = self.desk.positions[0]
            self.feed.prices[p.option_symbol] = p.stop_loss - 0.5
            self.desk.monitor(at(11, minute + 2))
        self.assertEqual([t["strike"] for t in self.desk.trades], [25700, 25750])
        self.assertEqual(self.desk.session("NIFTY").locked, "2 losses in a row")
        self.desk._v16_entry("NIFTY", good_report(), at(13, 0))
        self.assertEqual(self.desk.positions, [])

    def test_gates_block_weak_or_late_signals(self):
        self.add_index()
        for report, now in [(good_report(final_bias="BULLISH WITH CAUTION"), at(10, 0)),
                            (good_report(bias_consistency="WEAK"), at(10, 0)),
                            (good_report(confidence="LOW"), at(10, 0)),
                            (good_report(signal_quality="WEAK"), at(10, 0)),
                            (good_report(technical_bias="NEUTRAL"), at(10, 0)),
                            (good_report(), at(15, 0)),                       # V16: none from 15:00
                            (good_report(), at(10, 0, date(2026, 12, 26))),   # Saturday
                            (good_report(), at(10, 0, date(2026, 12, 25)))]:  # holiday
            self.desk._v16_entry("NIFTY", report, now)
        self.assertEqual(self.desk.positions, [])

    def test_bearish_buys_put_and_stagnation_and_force_exit(self):
        self.add_index()
        self.desk._v16_entry("NIFTY", good_report("BEARISH"), at(10, 0))
        p = self.desk.positions[0]
        self.assertEqual(p.option_type, "PE")
        self.feed.prices[p.option_symbol] = p.entry_price + 1
        self.desk.monitor(at(10, 21))
        self.assertEqual(self.desk.trades[-1]["reason"], "V16_STAGNATION")
        self.desk.session("NIFTY").last_entry_by_contract.clear()
        self.desk._v16_entry("NIFTY", good_report("BULLISH"), at(15, 0) .replace(hour=14, minute=50))
        p = self.desk.positions[0]
        self.feed.prices[p.option_symbol] = p.entry_price
        self.desk.monitor(at(15, 25))
        self.assertEqual(self.desk.trades[-1]["reason"], "FORCE_EXIT_1525")

    def test_profit_lock_from_v16_rules(self):
        self.add_index()
        self.desk._v16_entry("NIFTY", good_report(), at(10, 0))
        p = self.desk.positions[0]
        risk = p.v14_initial_risk_points
        self.feed.prices[p.option_symbol] = p.entry_price + 1.7 * risk     # past tier 2 (1.6R)
        self.desk.monitor(at(10, 5))
        self.assertTrue(p.v14_tier2_active)
        self.feed.prices[p.option_symbol] = p.entry_price + 0.5 * risk     # falls back through +0.8R lock
        self.desk.monitor(at(10, 7))
        self.assertEqual(self.desk.trades[-1]["reason"], "V14_PROFIT_LOCK")
        self.assertGreater(self.desk.trades[-1]["r"], 0)

    def test_state_survives_restart(self):
        self.add_index()
        self.desk._v16_entry("NIFTY", good_report(), at(10, 0))
        again = engine.PaperDesk(self.feed, mode="TEST", clock_gates=True)
        self.assertEqual(len(again.positions), 1)
        self.assertEqual(again.positions[0].trade_id, self.desk.positions[0].trade_id)


    def test_simulated_positions_not_restored(self):
        sim = engine.PaperDesk(self.feed, mode="SIMULATED", clock_gates=True)
        sim.holidays, sim.day = {"2026-12-25"}, TUE
        sim.setups, sim.signals = self.desk.setups, self.desk.signals
        self.add_index()
        sim.setups, sim.signals = self.desk.setups, self.desk.signals
        sim._v16_entry("NIFTY", good_report(), at(10, 0))
        self.assertEqual(len(sim.positions), 1)
        self.assertEqual(engine.PaperDesk(self.feed, mode="SIMULATED", clock_gates=True).positions, [])


class HeroZeroTests(DeskCase):
    def hz_report(self, **kw):
        base = dict(pcr=1.2, bias_consistency="STRONG", confidence="HIGH",
                    signal_quality="STRONG", volume_status="HIGH", volume_ratio=1.8)
        base.update(kw)
        return good_report("BULLISH", **base)

    def test_only_on_expiry_day_in_window(self):
        rows = [(26200, "CE", 12.0, 500000), (26300, "CE", 6.0, 400000), (25800, "CE", 120.0, 800000)]
        self.add_index(expiry=TUE, rows=rows)
        self.desk._hz_entry("NIFTY", self.hz_report(), at(13, 30))     # before 14:00
        self.assertEqual(self.desk.positions, [])
        self.desk._hz_entry("NIFTY", self.hz_report(), at(14, 30))
        self.assertEqual(len(self.desk.positions), 1)
        p = self.desk.positions[0]
        self.assertEqual(p.strategy, "HERO_ZERO")
        self.assertTrue(5 <= p.entry_price <= 25)
        self.assertAlmostEqual(p.stop_loss, p.entry_price * 0.5)
        self.assertAlmostEqual(p.target, p.entry_price + 3 * p.entry_price * 0.5)

    def test_not_on_other_days_or_weak_momentum(self):
        rows = [(26200, "CE", 12.0, 500000)]
        self.add_index(expiry=NEXT_TUE, rows=rows)
        self.desk._hz_entry("NIFTY", self.hz_report(), at(14, 30))
        self.add_index(expiry=TUE, rows=rows)
        self.desk._hz_entry("NIFTY", self.hz_report(volume_status="NORMAL"), at(14, 30))
        self.assertEqual(self.desk.positions, [])


class ServerTests(unittest.TestCase):
    def test_json_clean_and_post_guard(self):
        import numpy as np
        import server
        self.assertEqual(server.clean({"a": float("nan"), "b": np.int64(3), "c": date(2026, 1, 2)}),
                         {"a": None, "b": 3, "c": "2026-01-02"})
        tmp = tempfile.TemporaryDirectory()
        engine.DATA_DIR = Path(tmp.name)

        class App:
            def control(self, body):
                return {"ok": True}

            def state(self):
                return {"x": 1}
        server.APP = App()
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_port}"
        try:
            req = urllib.request.Request(base + "/api/control", data=b'{"action":"start"}',
                                         headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req)
            self.assertEqual(ctx.exception.code, 403)
            req.add_header("X-Desk", "1")
            self.assertTrue(json.loads(urllib.request.urlopen(req).read())["ok"])
            self.assertEqual(json.loads(urllib.request.urlopen(base + "/api/state").read()), {"x": 1})
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(base + "/../feed.py")
        finally:
            httpd.shutdown()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
