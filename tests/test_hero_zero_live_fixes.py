"""Hero-Zero fixes 1-3 (19-Dec-2026): real stop, expiry-afternoon sentinel, grading real fills."""
import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "scanners"))

import gtt_fill_sentinel as sentinel  # noqa: E402
import hero_zero_350pm_summary as summary  # noqa: E402
from telegram_alerts import hero_zero_cards  # noqa: E402


def _system_alert(monkeypatch, tmp_path, index, option_symbol):
    """A Hero-Zero alert file from today: the sentinel only protects buys that match a system alert."""
    monkeypatch.setattr(sentinel, "LOG_DIR", tmp_path)
    monkeypatch.setattr(sentinel, "SWING_FILE", tmp_path / "none.json")
    (tmp_path / f"{index}_hero_zero_{datetime.now():%Y%m%d}_143020.json").write_text(
        json.dumps({"candidates": [{"option_symbol": option_symbol}]}), encoding="utf-8")


# ── 1. stop level ────────────────────────────────────────────
def test_stop_is_half_the_fill_on_the_tick():
    sl, sl_limit, t1, t2 = sentinel.hero_zero_exit_levels(12.75)
    assert sl == 6.35 and t1 == 25.5 and t2 == 51.0          # old rule gave 4.75 (-63%)
    assert sl_limit < sl


def test_cheap_premiums_still_get_a_real_stop():
    for fill in (8.0, 5.0, 1.0):                                # old rule gave a Rs0 stop at or below Rs8
        sl, sl_limit, _, _ = sentinel.hero_zero_exit_levels(fill)
        assert 0 < sl <= fill - 0.5 and sl >= fill * 0.5 - 0.05
        assert sl_limit >= 0.05
    for fill in (0.6, 3.3, 12.75, 24.75):
        for level in sentinel.hero_zero_exit_levels(fill):
            assert abs(round(level / 0.05) * 0.05 - level) < 1e-9


def test_only_real_index_options_count_as_hero_zero():
    assert sentinel.is_hero_zero_option("SENSEX26D1783800CE")
    assert sentinel.is_hero_zero_option("NIFTY26DEC25750PE")
    assert sentinel.is_hero_zero_option("BANKNIFTY26DEC55000PE")   # unchanged: still an index option
    assert not sentinel.is_hero_zero_option("NIFTYBEES")
    assert not sentinel.is_hero_zero_option("GALLANTT")


# ── 2. expiry-afternoon sentinel ─────────────────────────────
def test_hero_zero_mode_only_on_expiry_days():
    assert sentinel.expiry_indices_today(datetime(2026, 12, 22, 14, 40)) == ["NIFTY"]
    assert sentinel.expiry_indices_today(datetime(2026, 12, 24, 14, 40)) == ["SENSEX"]
    assert sentinel.expiry_indices_today(datetime(2026, 12, 23, 14, 40)) == []


def test_hero_zero_mode_leaves_other_positions_alone(monkeypatch, tmp_path):
    _system_alert(monkeypatch, tmp_path, "sensex", "SENSEX26D2484000PE")
    class Kite:
        TRANSACTION_TYPE_SELL, ORDER_TYPE_LIMIT, GTT_TYPE_OCO = "SELL", "LIMIT", "two-leg"
        placed = []

        def positions(self):
            return {"net": [
                {"tradingsymbol": "GALLANTT", "quantity": 50, "product": "CNC", "exchange": "NSE", "average_price": 560.0},
                {"tradingsymbol": "SENSEX26D2484000PE", "quantity": 80, "product": "NRML", "exchange": "BFO",
                 "average_price": 12.75, "last_price": 12.9}]}

        def get_gtts(self):
            return []

        def place_gtt(self, **kw):
            self.placed.append(kw)
            return {"trigger_id": 1}

    kite = Kite()
    orig_load, orig_save, orig_send = sentinel.load_state, sentinel.save_state, sentinel.send_telegram
    sentinel.load_state, sentinel.save_state, sentinel.send_telegram = (lambda: {"attached_ocos": {}}), (lambda s: None), (lambda m: True)
    try:
        sentinel.check_and_attach_oco(kite, hero_zero_only=True)
    finally:
        sentinel.load_state, sentinel.save_state, sentinel.send_telegram = orig_load, orig_save, orig_send
    assert [p["tradingsymbol"] for p in kite.placed] == ["SENSEX26D2484000PE"]
    assert kite.placed[0]["trigger_values"] == [6.35, 25.5]


# ── 3. grading real fills ────────────────────────────────────
ORDERS = [
    {"tradingsymbol": "SENSEX26D1783800CE", "exchange": "BFO", "status": "COMPLETE", "transaction_type": "BUY",
     "filled_quantity": 80, "average_price": 12.75, "exchange_timestamp": "2026-12-17 14:41:05"},
    {"tradingsymbol": "SENSEX26D1783800CE", "exchange": "BFO", "status": "COMPLETE", "transaction_type": "SELL",
     "filled_quantity": 80, "average_price": 6.10, "exchange_timestamp": "2026-12-17 15:02:40"},
    {"tradingsymbol": "SENSEX26D1783700CE", "exchange": "BFO", "status": "REJECTED", "transaction_type": "BUY",
     "filled_quantity": 0, "average_price": 0},
    {"tradingsymbol": "GALLANTT", "exchange": "NSE", "status": "COMPLETE", "transaction_type": "BUY",
     "filled_quantity": 50, "average_price": 560},
]


def test_real_fills_use_zerodha_orders():
    fills = summary.collect_real_fills(ORDERS, "SENSEX")
    assert list(fills) == ["SENSEX26D1783800CE"]
    ev = summary.evaluate_real_fill(fills["SENSEX26D1783800CE"], None,
                                    [{"tradingsymbol": "SENSEX26D1783800CE", "lot_size": 20}])
    assert ev["source"] == "LIVE" and ev["entry_price"] == 12.75 and ev["exit_price"] == 6.10
    assert ev["pnl"] == round((6.10 - 12.75) * 80, 2) and ev["fill_time"] == "14:41"
    assert ev["net_pnl"] < ev["pnl"]


def test_every_alert_is_graded_from_its_own_time(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    for hhmm, sym, px in (("140000", "SENSEX26D1783900CE", 9.0), ("143000", "SENSEX26D1783800CE", 12.0),
                          ("150500", "SENSEX26D1783700CE", 12.0)):
        (logs / f"sensex_hero_zero_20260106_{hhmm}.json").write_text(json.dumps(
            {"scan_time": f"2026-01-06T{hhmm[:2]}:{hhmm[2:4]}:00", "is_fallback": False, "gtt_deployed": hhmm == "143000",
             "candidates": [{"option_symbol": sym, "ltp": px, "entry_price": px}]}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(summary, "ROOT", tmp_path)
    alerts = summary.load_day_alerts("SENSEX", date(2026, 1, 6))
    assert [a["option_symbol"] for a in alerts] == ["SENSEX26D1783900CE", "SENSEX26D1783800CE", "SENSEX26D1783700CE"]
    assert alerts[1]["_alert_time"].strftime("%H:%M") == "14:30" and alerts[1]["_gtt"]


def test_summary_message_separates_real_and_paper():
    live = summary.evaluate_real_fill(summary.collect_real_fills(ORDERS, "SENSEX")["SENSEX26D1783800CE"], None, [])
    paper = {"source": "PAPER", "option_symbol": "SENSEX26D1783700CE", "alert_time": "15:05", "entry_price": 12.0,
             "pnl": -480.0, "sl_hit": True, "sl_time": "15:05"}
    text = hero_zero_cards.render_summary("SENSEX", [live, paper], "Thu 17 Dec 2026")
    assert "Real trades" in text and "Alerts graded on paper" in text
    assert "SENSEX 83800CE" in text and "bought 14:41" in text and "alert 15:05" in text


def test_kite_candles_are_saved_and_reused_after_expiry(tmp_path, monkeypatch):
    monkeypatch.setattr(summary, "ROOT", tmp_path)
    day = date(2026, 1, 6)
    bars = [{"date": datetime(2026, 1, 6, 14, m), "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 100}
            for m in range(0, 60)]

    class Kite:
        calls = 0

        def historical_data(self, token, start, end, interval):
            Kite.calls += 1
            assert interval == "minute" and start.hour == 9 and end.hour == 15
            return bars

    first = summary.kite_minute_candles(Kite(), "SENSEX26106 83800CE".replace(" ", ""), 123, day, datetime(2026, 1, 6, 14, 30))
    assert len(first) == 30 and Kite.calls == 1

    class ExpiredKite:
        def historical_data(self, *a):
            raise AssertionError("must not call Kite: Kite rejects expired tokens")

    again = summary.kite_minute_candles(ExpiredKite(), "SENSEX2610683800CE", None, day)
    assert len(again) == 60 and again[0]["date"] == datetime(2026, 1, 6, 14, 0)


# ── 4. NIFTY runs without a stop (1-year backtest 20-Dec-2026) ──
class _GttKite:
    TRANSACTION_TYPE_SELL, ORDER_TYPE_LIMIT, GTT_TYPE_OCO, GTT_TYPE_SINGLE = "SELL", "LIMIT", "two-leg", "single"

    def __init__(self, positions, gtts=()):
        self._pos, self._gtts, self.placed = positions, list(gtts), []

    def positions(self):
        return {"net": self._pos}

    def get_gtts(self):
        return self._gtts

    def place_gtt(self, **kw):
        self.placed.append(kw)
        return {"trigger_id": 1000 + len(self.placed)}


def _no_side_effects(monkeypatch, tmp_path):
    monkeypatch.setattr(sentinel, "STATE_FILE", tmp_path / "state.json")
    sent = []
    monkeypatch.setattr(sentinel, "send_telegram", sent.append)
    return sent


def test_nifty_fill_gets_a_target_only_gtt(monkeypatch, tmp_path):
    _system_alert(monkeypatch, tmp_path, "nifty", "NIFTY26D2225900PE")
    sent = _no_side_effects(monkeypatch, tmp_path)
    kite = _GttKite([{"tradingsymbol": "NIFTY26D2225900PE", "quantity": 130, "product": "NRML", "exchange": "NFO",
                      "average_price": 30.0, "last_price": 30.5}])
    sentinel.check_and_attach_oco(kite, hero_zero_only=True)
    assert len(kite.placed) == 1
    g = kite.placed[0]
    assert g["trigger_type"] == "single" and g["trigger_values"] == [60.0]
    assert g["orders"][0]["transaction_type"] == "SELL" and g["orders"][0]["quantity"] == 130
    assert "No stop by design" in sent[0]


def test_sensex_fill_keeps_its_oco_stop(monkeypatch, tmp_path):
    _system_alert(monkeypatch, tmp_path, "sensex", "SENSEX26D2484000PE")
    _no_side_effects(monkeypatch, tmp_path)
    kite = _GttKite([{"tradingsymbol": "SENSEX26D2484000PE", "quantity": 80, "product": "NRML", "exchange": "BFO",
                      "average_price": 12.0, "last_price": 12.1}])
    sentinel.check_and_attach_oco(kite, hero_zero_only=True)
    assert kite.placed[0]["trigger_type"] == "two-leg" and kite.placed[0]["trigger_values"] == [6.0, 24.0]


def test_existing_nifty_target_gtt_is_not_duplicated(monkeypatch, tmp_path):
    _no_side_effects(monkeypatch, tmp_path)
    live_target = {"type": "single", "status": "active", "condition": {"tradingsymbol": "NIFTY26D2225900PE"},
                   "orders": [{"transaction_type": "SELL", "quantity": 130, "price": 60.0}]}
    kite = _GttKite([{"tradingsymbol": "NIFTY26D2225900PE", "quantity": 130, "product": "NRML", "exchange": "NFO",
                      "average_price": 30.0, "last_price": 30.5}], [live_target])
    sentinel.check_and_attach_oco(kite, hero_zero_only=True)
    assert kite.placed == []


def test_stock_with_a_single_sell_gtt_still_gets_its_oco(monkeypatch, tmp_path):
    monkeypatch.setattr(sentinel, "find_system_alert", lambda sym, now=None: {
        "source": "Swing", "when": "2026-12-21T09:32:00", "entry": 560.0, "sl": 530.0, "target": 620.0})
    _no_side_effects(monkeypatch, tmp_path)
    manual = {"type": "single", "status": "active", "condition": {"tradingsymbol": "GALLANTT"},
              "orders": [{"transaction_type": "SELL", "quantity": 50, "price": 600.0}]}
    kite = _GttKite([{"tradingsymbol": "GALLANTT", "quantity": 50, "product": "CNC", "exchange": "NSE",
                      "average_price": 560.0}], [manual])
    sentinel.check_and_attach_oco(kite)
    assert kite.placed and kite.placed[0]["trigger_type"] == "two-leg"


def test_no_stop_scan_card_says_so():
    c = {"option_type": "PE", "ltp": 30.0, "sl": None, "no_stop": True, "t1": 60.0, "t2": 120.0, "strike": 25900,
         "recommended_qty": 2, "lot_size": 65, "total_shares": 130, "capital_needed": 3900, "max_risk": 3900,
         "option_symbol": "NIFTY26D2225900PE", "spot_price": 25910}
    text = hero_zero_cards.render_scan("NIFTY", [c], "02:30 PM")
    assert "Max loss (premium)" in text and "No stop" in text and "🛑 no stop" in text   # ladder design
