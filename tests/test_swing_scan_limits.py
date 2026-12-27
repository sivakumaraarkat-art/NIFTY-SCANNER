"""Bearish-day score, total money limit and honest stop fills (23-Dec-2026)."""
import importlib.util
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import run_swing_trade_system as run  # noqa: E402
from configuration.swing_trade_settings import load_settings  # noqa: E402
from telegram_alerts import swing_trade_alert_sender as sender  # noqa: E402
from trade_selection.swing_scan_limits import fit_to_capital  # noqa: E402

pick = lambda s, cost, score=80: {"symbol": s, "capital_required": cost, "score": score}
held = lambda s, price, qty: {"symbol": s, "entry_price": price, "quantity": qty}


def test_picks_are_taken_in_order_until_the_money_is_used():
    fits, out = fit_to_capital([pick("A", 30000), pick("B", 35000), pick("C", 20000)], [held("H", 500, 80)], 100000)
    assert [c["symbol"] for c in fits] == ["A", "C"] and [c["symbol"] for c in out] == ["B"]


def test_limit_can_be_used_exactly_and_held_stock_costs_nothing():
    fits, out = fit_to_capital([pick("H", 30000), pick("A", 60000)], [held("H", 500, 80)], 100000)
    assert len(fits) == 2 and not out


def test_already_over_the_limit_takes_nothing_new():
    assert fit_to_capital([pick("A", 1000)], [held("H", 1000, 143)], 100000)[0] == []


@pytest.fixture
def scan(monkeypatch):
    """The real main() with the network, news, registry and Telegram replaced."""
    got = {}

    def go(nifty, open_trades=()):
        monkeypatch.setattr(run, "create_zerodha_client", lambda s: SimpleNamespace(quote=lambda k: {"NSE:NIFTY 50": nifty}))
        for name, value in {
            "verify_connection": lambda c: None, "load_nse_cap_snapshot": lambda: {},
            "load_nse_equity_universe": lambda c, s: [{"tradingsymbol": x} for x in ("TCS", "ITC")],
            "classify_symbol_by_cap_segment": lambda *a: "LARGE",
            "prefilter_by_quote_liquidity": lambda **k: [{"symbol": "TCS"}, {"symbol": "ITC"}],
            "HistoricalMarketDataDownloader": lambda c, s: SimpleNamespace(
                download_universe=lambda x: {"TCS": pd.DataFrame(), "ITC": pd.DataFrame()}),
            "rank_liquid_stocks": lambda **k: [{"symbol": "TCS"}, {"symbol": "ITC"}],
            "add_technical_indicators": lambda d: d,
            "generate_setup_candidates": lambda f, s: [
                {"symbol": x, "setup": "TREND PULLBACK", "score": sc, "entry": 500.0, "stop_loss": 480.0, "atr": 13.0,
                 "high_20d": 510.0, "reasons": []} for x, sc in (("TCS", 80), ("ITC", 100))],
            "enrich_candidates_with_news": lambda r: r, "load_active_trades": lambda: list(open_trades),
            "register_swing_candidates": lambda r, **k: got.update(registered=[c["symbol"] for c in r]) or r,
        }.items():
            monkeypatch.setattr(run, name, value)
        monkeypatch.delenv("CONTROLLED_SYMBOLS", raising=False)
        for k, v in {"INITIAL_CAPITAL": "100000", "MINIMUM_CANDIDATE_SCORE": "80", "MAX_TOTAL_EXPOSURE": "1.0",
                     "SWING_PLAN": "old"}.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(sender, "resolve_telegram_credentials", lambda s: ("t", "c"))
        monkeypatch.setattr(sender, "fetch_daily_fii_dii_summary", lambda: {})
        monkeypatch.setattr(sender, "format_institutional_flow_header", lambda x: "")
        monkeypatch.setattr(sender, "_post_telegram_message", lambda t, c, text: got.update(text=text))
        run.main()
        return got

    return go


WEAK = {"last_price": 24800, "ohlc": {"open": 24950, "close": 25000}}
FIRM = {"last_price": 25100, "ohlc": {"open": 25000, "close": 25000}}


def test_weak_nifty_keeps_only_high_scores(scan):
    got = scan(WEAK)
    assert got["registered"] == ["ITC"] and "NIFTY is weak" in got["text"] and "TCS" not in got["text"]


def test_firm_nifty_keeps_both(scan):
    got = scan(FIRM)
    assert got["registered"] == ["ITC", "TCS"] and "weak" not in got["text"]


def test_full_portfolio_says_so_and_registers_nothing(scan):
    got = scan(FIRM, [held("SBIN", 1000, 143)])
    assert "registered" not in got
    assert "No new picks today" in got["text"] and "2 more left out" in got["text"] and "1,00,000" in got["text"].replace("100,000", "1,00,000")


@pytest.mark.parametrize("bad", ["0", "-1", "100"])
def test_wrong_total_setting_stops_the_scan(monkeypatch, bad):
    monkeypatch.setenv("MAX_TOTAL_EXPOSURE", bad)
    with pytest.raises(ValueError, match="MAX_TOTAL_EXPOSURE"):
        load_settings()


# SWING_MONITOR_FILE lets the same checks run on the VM's older version of the monitor.
spec = importlib.util.spec_from_file_location(
    "monitor_under_test", os.getenv("SWING_MONITOR_FILE") or ROOT / "src/scanners/swing_trade_exit_monitor.py")
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


def stop_exit(day_open, low, ltp, days_ago=7):
    trade = {"symbol": "X", "entry_price": 100.0, "stop_loss": 95.0, "target_1": 110.0, "target_2": 120.0,
             "entry_date": f"{datetime.now() - timedelta(days=days_ago):%Y-%m-%d}"}
    kite = SimpleNamespace(quote=lambda k: {"NSE:X": {"last_price": ltp, "ohlc": {"open": day_open, "high": 99, "low": low, "close": 97}}})
    return monitor.evaluate_swing_exit(trade, monitor.get_live_quotes(kite, ["X"])["X"], check_emergency_news=False)


def test_day_opening_below_the_stop_sells_at_the_open():
    assert stop_exit(92.0, 90.0, 91.0)[:2] == (True, 92.0)


def test_stop_touched_during_the_day_sells_at_the_stop():
    assert stop_exit(98.0, 94.0, 94.5)[:2] == (True, 95.0)


def test_missing_open_keeps_the_stop_price():
    assert stop_exit(0, 94.0, 94.5)[1] == 95.0


def test_entry_day_sells_at_the_current_price():
    assert stop_exit(98.0, 90.0, 91.0, days_ago=0)[:2] == (True, 91.0)
    assert stop_exit(98.0, 90.0, 95.0, days_ago=0)[:2] == (True, 95.0)
    assert stop_exit(98.0, 90.0, 96.0, days_ago=0)[0] is False        # recovered above the stop by the check: still held
