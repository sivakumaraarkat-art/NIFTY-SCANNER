"""25-Dec-2026 intraday rules: 4% move in the trade's direction, doubled T2, no entries from 11:00."""
import json
from datetime import datetime

import pytest

from src.scanners import run_options_intraday_scan_powerful_sl as scan
from src.scanners import strategy_rules as R


class Kite:
    prices = {"UP5": 105, "UP4": 104, "UP3": 103.9, "DOWN5": 95, "FLAT": 100}

    def quote(self, keys):
        return {k: {"last_price": self.prices[k[4:]], "ohlc": {"close": 100}} for k in keys if k[4:] in self.prices}


def test_targets():
    assert R.intraday_targets(100, 13.6) == (118.36, 163.92)      # usual stop: T2 about +64%
    assert R.intraday_targets(100, 8) == (114.0, 148.0)           # floors


def test_only_strong_moves_in_the_trade_direction_pass():
    c = [("UP5", "BULLISH", 95), ("UP4", "BULLISH", 91), ("UP3", "BULLISH", 98, {"n": 1}), ("DOWN5", "BEARISH", 95),
         ("DOWN5", "BULLISH", 98, {}), ("UP5", "BEARISH", 95), ("FLAT", "BULLISH", 98, {}), ("NOPRICE", "BULLISH", 98)]
    assert scan.keep_strong_movers(Kite(), c) == [(*c[0], {"move_pct": 5.0}), (*c[1], {"move_pct": 4.0}), (*c[3], {"move_pct": 5.0})]


def test_no_prices_means_no_trades():
    assert scan.keep_strong_movers(None, [("UP5", "BULLISH", 95)]) == []


def test_filter_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(R, "INTRADAY_MIN_MOVE_PCT", 0.0)
    assert scan.keep_strong_movers(None, [("FLAT", "BULLISH", 95)]) == [("FLAT", "BULLISH", 95)]


@pytest.mark.parametrize("movers,resolved", [([("UP3", "BULLISH", 98)], None), ([("UP3", "BULLISH", 98), ("UP5", "BULLISH", 95)], ["UP5"])])
def test_whole_scan_uses_the_filter_and_target(monkeypatch, tmp_path, movers, resolved):
    seen, sent = [], []
    cand = {"symbol": "UP5", "option_symbol": "UP526DEC100CE", "option_type": "CE", "strike": 100, "entry_price": 100.0, "ltp": 100.0, "sl": 86.4,
            "powerful_sl": 86.4, "sl_risk": 13.6, "sl_risk_pct": 13.6, "t1": 118.36, "t2": 163.92, "score": 95, "lot_size": 10, "recommended_qty": 1}
    for name, f in dict(cleanup_old_logs=lambda *a, **k: None, is_trading_day=lambda: True, get_kite_client=Kite, get_nfo_instruments=lambda k: [],
                        get_market_regime_and_vix=lambda k: ("NEUTRAL", 0.0, 12.0), get_latest_news_symbols=lambda d: [],
                        get_live_market_movers=lambda *a, **k: movers, refresh_trade_state=lambda *a, **k: None,
                        get_time_based_risk_adjustment=lambda: {"phase": "MORNING", "sl_multiplier": 1.0, "size_multiplier": 1.0},
                        resolve_all_candidates=lambda c, **k: seen.append([x[0] for x in c]) or [dict(cand)],
                        send_options_telegram_alerts=lambda r, **k: sent.extend(r)).items():
        monkeypatch.setattr(scan, name, f)
    monkeypatch.setattr(scan, "ROOT", tmp_path)
    monkeypatch.setattr(scan.save_execution_log, "__defaults__", (tmp_path / "logs",))
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(R, "intraday_entry_allowed", lambda t: True)
    monkeypatch.setattr(scan, "now_ist", lambda: datetime(2026, 12, 30, 10, 20))      # after 14:30 the scan uses other targets
    monkeypatch.setattr(scan.sys, "argv", ["scan", "--use-news-candidates", "--min-score", "90"])
    scan.main()
    assert seen == ([resolved] if resolved else [])
    assert [round(x["t2"], 2) for x in sent] == ([163.92] if resolved else [])
    assert len(list((tmp_path / "logs").glob("*.json"))) == 1
