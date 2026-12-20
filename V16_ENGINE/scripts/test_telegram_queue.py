import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

# Ensure repo root is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import scripts.telegram_gui as telegram_gui


class _SuccessfulResponse:
    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return {"ok": True}


class TelegramQueueTests(unittest.TestCase):
    def test_send_returns_before_http_delivery_finishes(self):
        delivery_started = threading.Event()
        release_delivery = threading.Event()

        def slow_post(*_args, **_kwargs):
            delivery_started.set()
            release_delivery.wait(timeout=2)
            return _SuccessfulResponse()

        gui = telegram_gui.TelegramGUI("token", "chat")
        with patch.object(telegram_gui.requests, "post", side_effect=slow_post):
            started = time.monotonic()
            self.assertTrue(gui.send("test"))
            elapsed = time.monotonic() - started

            self.assertLess(elapsed, 0.1)
            self.assertTrue(delivery_started.wait(timeout=1))
            release_delivery.set()
            self.assertTrue(gui.wait_until_idle(timeout=1))

    def test_send_sync_reports_actual_delivery_result(self):
        gui = telegram_gui.TelegramGUI("token", "chat")
        with patch.object(
            telegram_gui.requests,
            "post",
            return_value=_SuccessfulResponse(),
        ) as post:
            self.assertTrue(gui.send_sync("validation"))

        post.assert_called_once()

    def test_paper_entry_includes_detailed_trade_context(self):
        gui = telegram_gui.TelegramGUI("token", "chat")
        data = {
            "trade_id": "20260911-001",
            "entry_mode": "NORMAL",
            "option_type": "CE",
            "strike": 23800,
            "expiry": "15SEP2026",
            "option_symbol": "NIFTY26SEP23800CE",
            "entry_price": 118.5,
            "target": 154.5,
            "stop_loss": 93.5,
            "nifty_ltp": 23475,
            "support": 23420,
            "resistance": 23480,
            "bias": "BULLISH",
            "consistency": "CONFIRMED",
            "confidence": "HIGH",
            "quality": "STRONG",
            "volume": "HIGH",
            "volume_ratio": 1.6,
            "trade_profile": "NORMAL_V14_8",
            "pcr": 1.12,
            "entry_reason": "V14.9 confirmation gates",
            "entry_time": "10:15:00 AM",
        }

        with patch.object(gui, "send", return_value=True) as send:
            self.assertTrue(gui.paper_entry(data))

        message = send.call_args.args[0]
        # price-ladder design (20-Dec-2026)
        self.assertIn("NEW TRADE · NIFTY 23,800 CE", message)
        self.assertIn("#20260911-001", message)
        self.assertIn("expiry 15SEP2026", message)
        self.assertIn("🔵 <b>₹118.50</b>  BUY", message)
        self.assertIn("🎯 <b>₹154.50</b>  Target  <i>+36.00 pts</i>", message)
        self.assertIn("🛑 <b>₹93.50</b>  SL  <i>-25.00 pts</i>", message)
        self.assertLess(message.index("₹154.50"), message.index("₹118.50"))   # target above buy
        self.assertLess(message.index("₹118.50"), message.index("₹93.50"))    # buy above stop
        self.assertIn("🧱 23,420.00", message)
        self.assertIn("volume HIGH (1.6x)", message)
        self.assertIn("PCR 1.12", message)
        self.assertIn("💡 V14.9 confirmation gates", message)
        self.assertIn("Paper trade", message)

    def test_trade_exit_displays_points_and_lot_adjusted_amount(self):
        gui = telegram_gui.TelegramGUI("token", "chat")
        with patch.object(gui, "send", return_value=True) as send:
            self.assertTrue(gui.trade_exit({
                "position": "LONG",
                "entry_price": 100,
                "exit_price": 112,
                "pnl": 600,
                "lot_size": 50,
            }))

        message = send.call_args.args[0]
        self.assertIn("Points: <b>+12.00 pts</b>", message)
        self.assertIn("NET P&L: <b>+₹600.00</b>", message)
        self.assertNotIn("₹30,000.00", message)

    def test_eod_summary_displays_csv_pnl_as_rupee_amounts(self):
        gui = telegram_gui.TelegramGUI("token", "chat")
        data = {
            "trade_date": "12-Sep-2026",
            "open_pnl": 50,
            "trades": [{
                "option_type": "CE",
                "strike": 23400,
                "entry_price": 100,
                "exit_price": 112,
                "entry_time": "2026-09-12 10:00:00",
                "exit_time": "2026-09-12 10:05:00",
                "pnl": 600,
                "lot_size": 50,
                "exit_reason": "TARGET",
            }],
        }

        with patch.object(gui, "send", return_value=True) as send:
            self.assertTrue(gui.session_summary(data))

        message = send.call_args.args[0]
        self.assertIn("+₹600.00", message)
        self.assertIn("Gross +:", message)
        self.assertIn("Gross -:", message)
        self.assertIn("Closed:", message)
        self.assertIn("NET P&L: <b>+₹650.00</b>", message)
        self.assertNotIn("OPTION PREMIUM POINTS", message)
        self.assertNotIn("₹+30,000.00", message)


if __name__ == "__main__":
    unittest.main()
