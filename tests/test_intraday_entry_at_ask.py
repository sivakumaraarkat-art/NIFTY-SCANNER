"""Stock options (intraday and BTST) are recorded at the ask (what a buyer pays), not at an old last trade."""
from datetime import date, timedelta

import pytest

from src.scanners import options_data_provider as O


class Kite:
    def __init__(self, last, bid, ask):
        self.q = {"last_price": last, "oi": 100000, "volume": 5000, "ohlc": {"open": last, "high": last * 1.2, "low": 1, "close": last},
                  "depth": {"buy": [{"price": bid}], "sell": [{"price": ask}]}}

    def quote(self, keys):
        return {k: dict(self.q) if k.startswith("NFO:") else {"last_price": 1000.0, "ohlc": {"close": 990.0}} for k in keys}

    def ltp(self, key):
        return {key: {"last_price": 1000.0}}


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


def test_btst_entry_uses_the_ask(monkeypatch):
    c = resolve(monkeypatch, 28.2, 28.0, 28.4, is_btst=True)
    assert c["entry_price"] == c["ltp"] == 28.4


def test_no_live_stock_price_means_no_trade(monkeypatch):
    monkeypatch.setattr(Kite, "ltp", lambda self, key: {})
    assert resolve(monkeypatch, 28.2, 28.0, 28.4) is None


def test_one_lot_over_the_risk_budget_is_skipped(monkeypatch):
    assert resolve(monkeypatch, 28.2, 28.0, 28.4, account_size=100000.0) is None


def test_btst_batch_keeps_one_per_sector_and_the_night_limit():
    from src.scanners.btst_batch import select_candidates
    c = [{"symbol": s, "option_symbol": s + "CE", "option_type": "CE", "score": n, "gap_risk": 9000.0}
         for s, n in (("TCS", 98), ("INFY", 97), ("SBIN", 96), ("ITC", 95), ("LT", 94))]
    assert [x["symbol"] for x in select_candidates(c, [], max_total_gap_risk=30000.0)] == ["TCS", "SBIN", "ITC"]


def test_missing_ask_is_still_skipped(monkeypatch):
    assert resolve(monkeypatch, 28.2, 28.0, 0) is None
