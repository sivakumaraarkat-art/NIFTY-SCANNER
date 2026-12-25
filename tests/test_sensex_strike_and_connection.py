"""SENSEX Hero-Zero picks the nearest strike on the trend side and retries Kite (24-Dec-2026)."""
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.scanners import options_data_provider as odp  # noqa: E402
from src.scanners import sensex_hero_zero_expiry_scanner as scan  # noqa: E402

# 10-Dec-2026 14:30: SENSEX 84,041 near the day's low; the busiest strike in the band was the far one
CHAIN = {("PE", 83700): (10.9, 208_000_000), ("PE", 83800): (14.6, 150_000_000),
         ("CE", 84200): (14.3, 200_000_000), ("CE", 84300): (9.0, 300_000_000)}


class Kite:
    def __init__(self, last=84041.0, open_=84600.0, high=84804.0, low=83906.0):
        self.spot = {"last_price": last, "ohlc": {"open": open_, "high": high, "low": low}}

    def quote(self, keys):
        if keys == ["BSE:SENSEX"]:
            if self.spot["last_price"] is None:
                raise RuntimeError("timeout")
            return {keys[0]: self.spot}
        out = {}
        for (t, k), (ltp, vol) in CHAIN.items():
            out[f"BFO:SX{k}{t}"] = {"last_price": ltp, "volume": vol, "oi": 5_000_000,
                                    "depth": {"buy": [{"price": ltp - .05}], "sell": [{"price": ltp + .05}]}}
        return {k: v for k, v in out.items() if k in keys}


@pytest.fixture(autouse=True)
def chain(monkeypatch):
    rows = [{"tradingsymbol": f"SX{k}{t}", "name": "SENSEX", "instrument_type": t, "strike": float(k),
             "expiry": date.today(), "lot_size": 20} for t, k in CHAIN]
    monkeypatch.setattr(scan, "get_nfo_instruments", lambda kite: rows)
    monkeypatch.setattr(scan, "KITE_RETRY_SECONDS", 0)


def test_weak_day_picks_the_nearest_put_not_the_busiest():
    assert [c["option_symbol"] for c in scan.resolve_sensex_hero_zero_candidates(Kite())] == ["SX83800PE"]


def test_strong_day_picks_the_nearest_call():
    k = Kite(last=84041.0, open_=83500.0, high=84100.0, low=83400.0)
    assert [c["option_symbol"] for c in scan.resolve_sensex_hero_zero_candidates(k)] == ["SX84200CE"]


def test_side_follows_the_range_even_when_the_open_disagrees():
    k = Kite(last=84041.0, open_=83950.0, high=84804.0, low=83906.0)      # above the open, but near the low
    assert scan.resolve_sensex_hero_zero_candidates(k)[0]["option_type"] == "PE"


@pytest.mark.parametrize("price", [None, 0.0])
def test_no_live_index_price_means_no_alert(price):
    errors = []
    assert scan.resolve_sensex_hero_zero_candidates(Kite(last=price), quote_errors=errors) == []
    assert errors


def test_connection_is_retried(monkeypatch):
    replies = [None, None, "kite"]
    monkeypatch.setattr(scan, "get_kite_client", lambda: replies.pop(0))
    assert scan.connect_kite() == "kite"
    monkeypatch.setattr(scan, "get_kite_client", lambda: None)
    assert scan.connect_kite() is None


def test_shared_client_retries_a_timeout(monkeypatch):
    calls = []

    class Client:
        def __init__(self, api_key):
            pass

        def set_access_token(self, token):
            pass

        def profile(self):
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("Read timed out")

    monkeypatch.setenv("ZERODHA_ACCESS_TOKEN", "t" * 32)
    monkeypatch.setenv("ZERODHA_API_KEY", "k" * 16)
    monkeypatch.setattr(odp, "KiteConnect", Client)
    assert isinstance(odp.get_kite_client(retry_delay=0), Client) and len(calls) == 3
