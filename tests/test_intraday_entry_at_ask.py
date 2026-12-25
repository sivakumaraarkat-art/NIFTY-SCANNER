"""Intraday stock options are recorded at the ask (what a buyer pays), not at an old last trade."""
from datetime import date, timedelta

import pytest

from src.scanners import options_data_provider as O


class Kite:
    def __init__(self, last, bid, ask):
        self.q = {"last_price": last, "oi": 100000, "volume": 5000, "ohlc": {"open": last, "high": last * 1.2, "low": 1, "close": last},
                  "depth": {"buy": [{"price": bid}], "sell": [{"price": ask}]}}

    def quote(self, keys):
        return {k: dict(self.q) if k.startswith("NFO:") else {"last_price": 1000.0, "ohlc": {"close": 990.0}} for k in keys}


def resolve(monkeypatch, last, bid, ask, **k):
    monkeypatch.setattr(O, "get_realized_vol", lambda *a, **kw: 30.0)
    exp = date.today() + timedelta(days=12)
    inst = [{"name": "ABC", "tradingsymbol": "ABCX1000CE", "strike": 1000.0, "expiry": exp, "instrument_type": "CE", "segment": "NFO-OPT", "exchange": "NFO", "lot_size": 500}]
    return O.resolve_option_candidate(Kite(last, bid, ask), inst, "ABC", "BULLISH", sentiment_score=92, **k)


@pytest.mark.parametrize("last,bid,ask", [(26.6, 28.0, 28.4), (29.6, 28.1, 28.4), (28.4, 28.1, 28.4)])
def test_intraday_entry_stop_and_targets_use_the_ask(monkeypatch, last, bid, ask):
    c = resolve(monkeypatch, last, bid, ask)
    assert c["entry_price"] == c["ltp"] == ask
    assert c["sl"] < bid and ask * 0.08 <= ask - c["sl"] <= ask * 0.136
    assert c["t1"] >= round(ask * 1.14, 2) - 0.01 and c["t2"] >= round(ask * 1.48, 2) - 0.01
    assert c["capital_needed"] == round(c["total_shares"] * ask, 2)


def test_btst_entry_is_unchanged(monkeypatch):
    c = resolve(monkeypatch, 28.2, 28.0, 28.4, is_btst=True)
    assert c is None or c["entry_price"] == 28.2


def test_missing_ask_is_still_skipped(monkeypatch):
    assert resolve(monkeypatch, 28.2, 28.0, 0) is None
