"""New 10-day swing plan (27-Dec-2026). Uses temporary files only; nothing is sent."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.scanners import swing_trade_exit_monitor as mon
from telegram_alerts import swing_trade_alert_sender as cards
from trade_selection import active_swing_trade_registry as reg
from trade_selection import strong_calm_plan as plan
from trade_selection.swing_candidate_ranker import rank_trade_candidates

TODAY = date(2026, 12, 28)
SETTINGS = SimpleNamespace(initial_capital=100000, risk_per_trade=0.01, minimum_candidate_score=80, minimum_stock_price=20,
                           maximum_stock_price=999999, max_position_fraction=0.35, signal_only=True)


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(reg, "ACTIVE_TRADES_FILE", tmp_path / "active.json")
    monkeypatch.setattr(reg, "CLOSED_TRADES_FILE", tmp_path / "closed.json")
    monkeypatch.setattr(reg, "DB_DIR", tmp_path)


def market(n=100, days=270):
    dates = pd.bdate_range(end="2026-12-25", periods=days)
    data, quotes = {}, {}
    for k in range(n):
        rng = np.random.default_rng(k)
        c = 500 * np.exp(np.cumsum(rng.normal((k - n / 2) / n * 0.004, 0.012, days)))
        data[f"S{k:03}"] = pd.DataFrame({"date": dates, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1e6})
        quotes[f"S{k:03}"] = {"open": c[-1] * 1.001, "ltp": c[-1] * 1.002}
    return data, quotes


def picks():
    data, quotes = market()
    ranked = rank_trade_candidates(plan.select(data, quotes, TODAY), SETTINGS)
    return plan.finish([c for c in ranked if c["quantity"] > 0])


def test_picks_ten_best_in_order_without_targets():
    got = picks()
    assert [c["place"] for c in got] == sorted(c["place"] for c in got) and 1 <= len(got) <= 10
    for c in got:
        assert c["target_1"] is None and c["plan"] == plan.PLAN and 0 <= c["score"] <= 100
        assert c["stop_loss"] == pytest.approx(max(c["entry"] - 1.5 * c["atr"], c["entry"] * 0.8))
        assert c["capital_required"] <= 35000


def test_todays_part_formed_candle_is_ignored():
    data, quotes = market()
    before = [c["symbol"] for c in plan.select(data, quotes, TODAY)]
    for s, d in data.items():
        data[s] = pd.concat([d, pd.DataFrame([{"date": pd.Timestamp(TODAY), "open": 1, "high": 9999, "low": 1, "close": 5, "volume": 1}])])
    assert [c["symbol"] for c in plan.select(data, quotes, TODAY)] == before


def test_bad_price_missing_quote_and_too_few_stocks():
    data, quotes = market()
    best = plan.select(data, quotes, TODAY)[0]["symbol"]
    quotes[best]["open"] *= 0.5
    assert best not in [c["symbol"] for c in plan.select(data, quotes, TODAY)]
    del quotes[best]
    assert best not in [c["symbol"] for c in plan.select(data, quotes, TODAY)]
    with pytest.raises(RuntimeError):
        plan.select(dict(list(data.items())[:50]), quotes, TODAY)


def test_switch_back_to_old_rules(monkeypatch):
    monkeypatch.delenv("SWING_PLAN", raising=False)
    assert plan.enabled()
    monkeypatch.setenv("SWING_PLAN", "old")
    assert not plan.enabled()


def trade(day=0, **kw):
    """A trade now on trading day `day`."""
    d = datetime.now()
    while reg.calculate_trading_days_elapsed(d.strftime("%Y-%m-%d")) < day:
        d -= timedelta(days=1)
    return {"symbol": "X", "entry_price": 100.0, "stop_loss": 95.0, "entry_date": d.strftime("%Y-%m-%d"), "max_holding_days": 10, **kw}


def test_new_trades_exit_only_on_stop_or_day_10():
    new = dict(plan=plan.PLAN, target_1=None, target_2=None)
    q = lambda **k: {"ltp": 150.0, "open": 149.0, "high": 160.0, "low": 148.0, **k}  # noqa: E731
    assert not mon.evaluate_swing_exit(trade(7, **new), q(), False)[0]
    assert mon.evaluate_swing_exit(trade(7, **new), q(low=94.0, open=99.0, ltp=94.5), False)[1] == 95.0
    assert mon.evaluate_swing_exit(trade(7, **new), q(low=90.0, open=92.0, ltp=91.0), False)[1] == 92.0
    assert not mon.evaluate_swing_exit(trade(9, **new), q(), False)[0]
    out = mon.evaluate_swing_exit(trade(10, **new), q(), False)
    assert out[0] and out[1] == 150.0 and "TIME" in out[2]


def test_old_trades_keep_their_targets():
    old = trade(3, target_1=110.0, target_2=120.0)
    ok, price, why = mon.evaluate_swing_exit(old, {"ltp": 111.0, "open": 105.0, "high": 112.0, "low": 104.0}, False)
    assert ok and price == 110.0 and "TARGET 1" in why


def test_registry_saves_plan_and_monitor_reads_it(monkeypatch):
    saved = reg.register_swing_candidates(picks()[:2])
    assert len(saved) == 2 and all(t["plan"] == plan.PLAN and t["target_1"] is None for t in reg.load_active_trades())
    quotes = {t["symbol"]: {"ltp": t["entry_price"] * 1.5, "open": 0, "high": t["entry_price"] * 1.6, "low": t["entry_price"], "close": 1} for t in saved}
    monkeypatch.setattr(mon, "get_live_quotes", lambda *a: quotes)
    monkeypatch.setattr(mon, "fetch_company_news", lambda *a, **k: [])
    out = mon.monitor_active_swing_trades(kite_client=object(), send_telegram=False)
    assert out["exited"] == 0 and out["retained"] == 2


def test_real_stop_program_places_nothing_for_these_trades():
    from src.scanners import gtt_fill_sentinel as g
    assert g._alert("Swing", "2026-12-28T09:34:00", 100, 95, None) is None


def test_card_shows_day_10_and_no_target():
    text = cards.render_swing_scan([dict(c, friendly_reasons=c["reasons"]) for c in picks()], SETTINGS)
    assert "Sell on" in text and "Target" not in text and "Half at" not in text and "Paper trades" in text
    old = {"symbol": "OLD", "entry": 100, "stop_loss": 95, "target_1": 110, "target_2": 120, "target_3": 130, "quantity": 5, "score": 90}
    text = cards.render_swing_scan([old], SETTINGS)
    assert "Target 1" in text and "Half at" in text and "Sell on" not in text


@pytest.mark.parametrize("open_value,expect", [(0, True), (99000, False)])
def test_whole_scan(monkeypatch, tmp_path, open_value, expect):
    import run_swing_trade_system as run
    data, quotes = market()
    shift = pd.Timestamp(date.today()) - pd.Timestamp(TODAY)
    data = {s: d.assign(date=d["date"] + shift) for s, d in data.items()}
    kite = SimpleNamespace(quote=lambda keys: {k: {"last_price": 24000, "ohlc": {"open": 24500, "close": 25000}} if "NIFTY" in k else
                                               {"last_price": quotes[k[4:]]["ltp"], "ohlc": {"open": quotes[k[4:]]["open"]}} for k in keys})
    seen, sent = {}, []

    def downloader(client, settings):
        seen.update(days=settings.history_days, cache=settings.data_cache_dir.name)
        return SimpleNamespace(download_universe=lambda c: data)

    monkeypatch.delenv("SWING_PLAN", raising=False)
    monkeypatch.delenv("CONTROLLED_SYMBOLS", raising=False)
    for name, value in {"create_zerodha_client": lambda s: kite, "verify_connection": lambda c: None, "HistoricalMarketDataDownloader": downloader,
                        "load_nse_equity_universe": lambda c, s: [{"tradingsymbol": s} for s in data], "load_nse_cap_snapshot": dict,
                        "prefilter_by_quote_liquidity": lambda **k: [{"symbol": s} for s in data], "enrich_candidates_with_news": lambda c: c,
                        "send_swing_alerts": lambda c, s, n=None: sent.extend(c)}.items():
        monkeypatch.setattr(run, name, value)
    if open_value:
        reg.save_active_trades([{"symbol": "OLD", "status": "OPEN", "entry_price": open_value, "quantity": 1}])
    picks_ = run.main()
    assert seen == {"days": 400, "cache": "strong_calm"} and bool(picks_) == expect and sent == picks_
    assert sum(t["entry_price"] * t["quantity"] for t in reg.load_active_trades()) <= 100000


def test_no_picks_message_matches_the_plan(monkeypatch):
    monkeypatch.delenv("SWING_PLAN", raising=False)
    text = cards.render_swing_scan([], SETTINGS, notes=["limit used"])
    assert "No new picks today" in text and "Half at" not in text


@pytest.mark.parametrize("reason,title", [("10-DAY TIME HORIZON REACHED ⏱️ (10d)", "SOLD ON DAY 10"), ("STOP LOSS TRIGGERED 🛑", "STOPPED OUT"),
                                          ("TARGET 1 HIT (+5.5%+) 🎯", "TARGET HIT"), ("EMERGENCY EXIT: fraud", "EMERGENCY EXIT: FRAUD")])
def test_exit_titles(reason, title):
    t = {"symbol": "X", "entry_price": 100, "exit_price": 104, "quantity": 5, "pnl_amount": 20, "return_pct": 4, "holding_days": 10, "exit_reason": reason}
    assert title in cards.render_exit(t) and "HORIZON" not in cards.render_exit(t)
