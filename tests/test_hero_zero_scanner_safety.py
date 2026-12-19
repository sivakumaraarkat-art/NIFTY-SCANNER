from datetime import date
from unittest.mock import patch

import src.scanners.nifty_hero_zero_expiry_scanner as nifty
import src.scanners.sensex_hero_zero_expiry_scanner as sensex
from src.scanners.run_hero_zero_smart import build_scanner_args


class MockKite:
    TRANSACTION_TYPE_BUY = "BUY"
    ORDER_TYPE_LIMIT = "LIMIT"
    GTT_TYPE_SINGLE = "single"

    def __init__(self, *, ltp=20.0, oi=5_000_000, volume=10_000_000):
        self.ltp = ltp
        self.oi = oi
        self.volume = volume
        self.gtt_payload = None
        self.deleted_gtts = []

    def quote(self, symbols):
        quotes = {}
        for symbol in symbols:
            if symbol == "NSE:NIFTY 50":
                quotes[symbol] = {
                    "last_price": 25_700.0,
                    "ohlc": {"open": 25_700.0, "high": 25_800.0, "low": 25_600.0},
                }
            elif symbol == "BSE:SENSEX":
                quotes[symbol] = {
                    "last_price": 84_500.0,
                    "ohlc": {"open": 84_500.0, "high": 84_600.0, "low": 84_400.0},
                }
            else:
                quotes[symbol] = {
                    "last_price": self.ltp,
                    "oi": self.oi,
                    "volume": self.volume,
                    "depth": {"buy": [{"price": self.ltp - 0.1}], "sell": [{"price": self.ltp + 0.1}]},
                }
        return quotes

    def get_gtts(self):
        return []

    def place_gtt(self, **payload):
        self.gtt_payload = payload
        return {"trigger_id": 12345}

    def delete_gtt(self, gtt_id):
        self.deleted_gtts.append(gtt_id)


def _options(name, expiry, strikes):
    return [
        {
            "name": name,
            "tradingsymbol": symbol,
            "strike": strike,
            "instrument_type": option_type,
            "expiry": expiry,
            "lot_size": lot_size,
        }
        for symbol, strike, option_type, lot_size in strikes
    ]


def test_public_resolver_api_remains_list_compatible_and_marks_fallback():
    nifty_candidates = nifty.resolve_nifty_hero_zero_candidates(None, single_best=False)
    sensex_candidates = sensex.resolve_sensex_hero_zero_candidates(None, single_best=False)

    assert isinstance(nifty_candidates, list)
    assert isinstance(sensex_candidates, list)
    assert len(nifty_candidates) == len(sensex_candidates) == 2
    assert all(c["is_fallback"] and not c["is_tradable"] for c in nifty_candidates + sensex_candidates)
    assert all(c["oi"] == 0 and c["volume"] == 0 for c in nifty_candidates + sensex_candidates)


def test_resolvers_return_status_when_requested_and_accept_liquid_contracts():
    today = date.today()
    kite = MockKite()
    sensex_kite = MockKite(ltp=10.0)
    nifty_options = _options("NIFTY", today, [
        ("NIFTY26DEC25800CE", 25_800.0, "CE", 65),
        ("NIFTY26DEC25600PE", 25_600.0, "PE", 65),
    ])
    sensex_options = _options("SENSEX", today, [
        ("SENSEX26DEC84700CE", 84_700.0, "CE", 20),
        ("SENSEX26DEC84300PE", 84_300.0, "PE", 20),
    ])

    with patch.object(nifty, "get_nfo_instruments", return_value=nifty_options), patch.object(
        sensex, "get_nfo_instruments", return_value=sensex_options
    ):
        n_candidates, n_fallback = nifty.resolve_nifty_hero_zero_candidates(
            kite, single_best=False, include_fallback_status=True
        )
        s_candidates, s_fallback = sensex.resolve_sensex_hero_zero_candidates(
            sensex_kite, single_best=False, include_fallback_status=True
        )

    assert not n_fallback and len(n_candidates) == 2
    assert not s_fallback and len(s_candidates) == 2
    assert all(c["is_tradable"] and not c["is_fallback"] for c in n_candidates + s_candidates)


def test_live_sensex_scan_with_no_qualifying_contracts_returns_no_candidate():
    today = date.today()
    live_but_empty = MockKite(ltp=20.0, oi=5_000_000, volume=10_000_000)
    options = _options("SENSEX", today, [("SENSEX26DEC84700CE", 84_700.0, "CE", 20)])

    with patch.object(sensex, "get_nfo_instruments", return_value=options):
        candidates, is_fallback = sensex.resolve_sensex_hero_zero_candidates(
            live_but_empty, single_best=False, include_fallback_status=True
        )

    assert candidates == []
    assert not is_fallback


def test_liquidity_rejections_produce_non_tradable_fallbacks():
    today = date.today()
    illiquid = MockKite(ltp=20.0, oi=1, volume=1)
    n_opts = _options("NIFTY", today, [("NIFTY26DEC25800CE", 25_800.0, "CE", 65)])
    s_opts = _options("SENSEX", today, [("SENSEX26DEC84700CE", 84_700.0, "CE", 20)])

    with patch.object(nifty, "get_nfo_instruments", return_value=n_opts), patch.object(
        sensex, "get_nfo_instruments", return_value=s_opts
    ):
        n_candidates, n_fallback = nifty.resolve_nifty_hero_zero_candidates(
            illiquid, single_best=False, include_fallback_status=True
        )
        s_candidates, s_fallback = sensex.resolve_sensex_hero_zero_candidates(
            illiquid, single_best=False, include_fallback_status=True
        )

    assert n_fallback
    assert not s_fallback
    assert s_candidates == []
    assert all(not c["is_tradable"] for c in n_candidates)


def test_nifty_gtt_uses_nrml_and_does_not_delete_existing_triggers():
    kite = MockKite()
    candidate = {"option_symbol": "NIFTY26DEC25800CE", "ltp": 20.0, "total_shares": 65, "recommended_qty": 1}
    with patch.object(nifty, "_send_hero_zero_tg"):
        trigger_id = nifty.deploy_automated_nifty_gtt(kite, candidate)

    assert trigger_id == 12345
    assert kite.gtt_payload["orders"][0]["product"] == "NRML"
    assert kite.deleted_gtts == []


def test_sensex_gtt_refuses_fallback_before_kite_order_call():
    kite = MockKite()
    fallback = {"option_symbol": "SENSEX_SYNTHETIC", "is_fallback": True, "is_tradable": False}
    assert sensex.deploy_automated_sensex_gtt(kite, fallback) is None
    assert kite.gtt_payload is None


def test_sensex_gtt_uses_nrml_and_preserves_other_gtts():
    kite = MockKite(ltp=10.0)
    candidate = {"option_symbol": "SENSEX26DEC84700CE", "ltp": 10.0, "total_shares": 20, "recommended_qty": 1}
    with patch.object(sensex, "_send_hero_zero_tg"):
        trigger_id = sensex.deploy_automated_sensex_gtt(kite, candidate)

    assert trigger_id == 12345
    assert kite.gtt_payload["orders"][0]["product"] == "NRML"
    assert kite.deleted_gtts == []


def test_wrapper_strips_symbol_and_wrapper_only_flags_from_child_args():
    cron_args = [
        "--symbol", "SENSEX", "--min-prem", "8.0", "--max-prem", "15.0",
        "--lots", "4", "--capital", "1500", "--no-gtt",
    ]
    child_args = build_scanner_args(
        cron_args, symbol="SENSEX", force=False, auto_gtt=False, verbose=False
    )

    assert "SENSEX" not in child_args
    assert "--symbol" not in child_args
    assert "--no-gtt" in child_args
    assert child_args == [
        "--min-prem", "8.0", "--max-prem", "15.0", "--lots", "4",
        "--capital", "1500.0", "--no-gtt",
    ]
