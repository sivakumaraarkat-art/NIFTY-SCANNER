"""SENSEX Hero-Zero: alert-only line, 'no setup' message and 'scan problem' message (23-Dec-2026)."""
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.scanners import sensex_hero_zero_expiry_scanner as scan  # noqa: E402
from telegram_alerts import hero_zero_cards as cards  # noqa: E402

CRON = ["--force", "--min-prem", "8.0", "--max-prem", "15.0", "--lots", "4", "--capital", "1500.0"]


class Kite:
    TRANSACTION_TYPE_BUY, ORDER_TYPE_LIMIT, GTT_TYPE_SINGLE = "BUY", "LIMIT", "single"

    def __init__(self, ltp=12.0, options_fail=False):
        self.ltp, self.options_fail, self.placed = ltp, options_fail, []

    def quote(self, keys):
        if keys == ["BSE:SENSEX"]:
            return {keys[0]: {"last_price": 82900.0, "ohlc": {"open": 82500.0, "high": 83000.0, "low": 82400.0}}}
        if keys == ["NSE:INDIA VIX"]:
            return {keys[0]: {"last_price": 13.4}}
        if self.options_fail:
            raise RuntimeError("Too many requests")
        return {k: {"last_price": self.ltp, "oi": 2_000_000, "volume": 9_000_000,
                    "depth": {"buy": [{"price": self.ltp - 0.1}], "sell": [{"price": self.ltp + 0.1}]}} for k in keys}

    def get_gtts(self):
        return []

    def place_gtt(self, **kw):
        self.placed.append(kw)
        return {"trigger_id": 1}


@pytest.fixture
def run(monkeypatch, tmp_path):
    sent = []
    options = [{"tradingsymbol": f"SENSEX26D24{k}{t}", "name": "SENSEX", "instrument_type": t, "strike": float(k),
                "expiry": date.today(), "lot_size": 20} for k in (82800, 82900, 83000) for t in ("CE", "PE")]
    monkeypatch.setattr(scan, "_send_hero_zero_tg", lambda text: sent.append(text) or True)
    monkeypatch.setattr(scan, "get_nfo_instruments", lambda kite: options if kite else [])
    monkeypatch.setattr(scan, "ROOT", tmp_path)
    monkeypatch.setattr(scan, "KITE_RETRY_SECONDS", 0)

    def go(kite, *flags):
        monkeypatch.setattr(scan, "get_kite_client", lambda: kite)
        monkeypatch.setattr(sys, "argv", ["scan", *CRON, *flags])
        scan.main()
        return sent
    return go


def test_cron_alert_says_no_order_was_placed(run):
    kite = Kite()
    sent = run(kite, "--no-gtt")
    assert len(sent) == 1 and kite.placed == []
    assert "ALERT ONLY" in sent[0] and "NRML, not MIS" in sent[0]


def test_line_is_absent_when_an_order_is_placed(run):
    kite = Kite()
    sent = run(kite, "--auto-gtt")
    assert len(kite.placed) == 1 and "ALERT ONLY" not in sent[0]


def test_no_setup_sends_one_message_and_no_order(run):
    kite = Kite(ltp=40.0)
    sent = run(kite, "--no-gtt")
    assert len(sent) == 1 and kite.placed == []
    assert "NO SETUP" in sent[0].upper() and "₹8–15" in sent[0]


@pytest.mark.parametrize("kite", [None, Kite(options_fail=True), Kite(ltp=0.0)])
def test_a_failed_scan_is_never_called_no_setup(run, kite):
    sent = run(kite, "--no-gtt")
    assert len(sent) == 1 and "SCAN PROBLEM" in sent[0].upper()


@pytest.mark.parametrize("kite", [None, Kite(), Kite(ltp=40.0)])
def test_dry_run_sends_nothing(run, kite):
    assert run(kite, "--no-gtt", "--dry-run") == []


def test_nifty_card_is_unchanged():
    c = {"option_type": "PE", "ltp": 30.0, "sl": None, "t1": 60.0, "t2": 120.0, "strike": 25900}
    assert "ALERT ONLY" not in cards.render_scan("NIFTY", [c], "02:30 PM")
