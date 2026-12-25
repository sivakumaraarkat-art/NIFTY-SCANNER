"""15:50 Hero-Zero summary: only prices after the alert count, and a buy GTT that never triggered is not a trade."""
from datetime import datetime, timedelta

import pytest

from src.scanners import hero_zero_350pm_summary as S
from src.scanners import nifty_hero_zero_expiry_scanner as N
from telegram_alerts import hero_zero_cards

ALERT = datetime(2026, 12, 22, 14, 30, 19)


def bars(*rows):
    t = datetime(2026, 12, 22, 14, 29)
    return [{"date": t + timedelta(minutes=i), "open": o, "high": h, "low": l, "close": c} for i, (o, h, l, c) in enumerate(rows)]


def grade(monkeypatch, rows, gtt=True, sl=None):
    def candles(kite, sym, token, day, start):
        return [b for b in bars(*rows) if b["date"] >= start]
    monkeypatch.setattr(S, "kite_minute_candles", candles)
    c = {"symbol": "NIFTY", "option_symbol": "NIFTY26D2225400PE", "strike": 25400, "option_type": "PE", "entry_price": 25.6,
         "t1": 51.2, "t2": 102.4, "sl": sl, "no_stop": sl is None, "lot_size": 65, "recommended_qty": 2, "_gtt": gtt}
    return S.evaluate_candidate_performance(c, None, ALERT, [])


def test_trigger_never_reached_is_not_a_trade(monkeypatch):
    ev = grade(monkeypatch, [(33, 60, 25, 25), (24, 26.5, 18, 18), (17, 17.3, 0.05, 0.05)])
    assert ev["not_bought"] and ev["pnl"] == 0 and ev["peak_high"] == 17.3
    text = hero_zero_cards.render_summary("NIFTY", [dict(ev, source="PAPER", alert_time="14:30")], "Tue")
    assert "not bought" in text and "3,3" not in text


def test_prices_before_the_alert_never_count(monkeypatch):
    ev = grade(monkeypatch, [(33, 60, 25, 25), (24, 55, 18, 18), (17, 20, 1, 1)], gtt=False)
    assert not ev["t1_hit"] and ev["pnl"] == pytest.approx((1 - 25.6) * 130)


def test_filled_gtt_is_graded_from_its_fill(monkeypatch):
    ev = grade(monkeypatch, [(30, 30, 30, 30), (25, 26, 24, 25), (26, 28, 26, 27), (30, 54, 30, 50)])
    assert ev["entry_price"] == 26.9 and ev["t1_hit"] and ev["pnl"] == pytest.approx(26.9 * 130)


def test_same_prices_as_the_real_order():
    sent = {}

    class Kite:
        TRANSACTION_TYPE_BUY, ORDER_TYPE_LIMIT, GTT_TYPE_SINGLE = "BUY", "LIMIT", "single"

        def get_gtts(self):
            return []

        def place_gtt(self, **k):
            sent.update(k)
            raise RuntimeError("test stops here")

    old, N._send_hero_zero_tg = N._send_hero_zero_tg, lambda *a, **k: True
    try:
        for ltp in (8.05, 12.0, 25.6, 28.55, 41.3, 54.95):
            N.deploy_automated_nifty_gtt(Kite(), {"option_symbol": "X", "ltp": ltp, "total_shares": 130})
            assert (sent["trigger_values"][0], sent["orders"][0]["price"]) == S.gtt_buy_prices(ltp)
    finally:
        N._send_hero_zero_tg = old
