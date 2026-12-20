"""Tests for the shared intraday/BTST rules added after the 19-Dec-2026 backtest."""
from datetime import date, datetime, time, timedelta

from src.scanners import strategy_rules as R
from src.scanners.backtest_scanner_fixes import simulate_btst, simulate_intraday
from src.scanners.intraday_trade_monitor import IST, observe_trades


def bar(ts, o, h, l, c):
    return {"date": ts, "open": o, "high": h, "low": l, "close": c}


# ── charges ──────────────────────────────────────────────────
def test_round_trip_charges_include_every_component():
    # 1 lot of 500 bought at 10, sold at 12
    ch = R.option_round_trip_charges(10.0, 12.0, 500)
    buy, sell = 5000.0, 6000.0
    exchange = (buy + sell) * R.NSE_TXN_PCT / 100
    sebi = (buy + sell) * R.SEBI_PER_CRORE / 1e7
    expected = 40 + exchange + sebi + sell * R.STT_SELL_PCT / 100 + buy * R.STAMP_BUY_PCT / 100 + (40 + exchange + sebi) * 0.18
    assert abs(ch - round(expected, 2)) < 0.01


def test_charges_zero_for_empty_trade():
    assert R.option_round_trip_charges(0, 10, 100) == 0.0
    assert R.option_round_trip_charges(10, 10, 0) == 0.0


def test_sensex_uses_bse_rate():
    assert R.exchange_for_symbol("SENSEX26D2484000PE") == "BFO"
    assert R.exchange_for_symbol("NIFTY26D2225750CE") == "NFO"


# ── scoring ──────────────────────────────────────────────────
def test_no_automatic_bonus_for_normal_spread_or_missing_depth():
    assert R.liquidity_score_adjustment(2.4, True) == 0
    assert R.liquidity_score_adjustment(0.0, False) == 0      # missing depth earns nothing
    assert R.liquidity_score_adjustment(0.8, True) == 2
    assert R.liquidity_score_adjustment(9.0, True) == -15
    assert R.legacy_score_bonus(2.4, 0.5) == 7                # what the old code added


# ── realised volatility ──────────────────────────────────────
def test_realized_vol_is_annualised_and_ignores_overnight_gaps():
    start = datetime(2026, 12, 1, 9, 15, tzinfo=IST)
    rows, px = [], 100.0
    for d in range(3):
        day = start + timedelta(days=d)
        px *= 1.10 if d else 1.0                              # 10% overnight gap each day
        for i in range(75):
            px *= 1.001 if i % 2 else 0.999                   # +-0.1% per bar
            rows.append(bar(day + timedelta(minutes=5 * i), px, px, px, px))
    rv = R.realized_vol_pct(rows)
    # per-bar sd ~0.1% -> 0.001 * sqrt(75*252) * 100 ~= 13.7%; the gaps must not inflate it
    assert 12.0 < rv < 15.5


# ── intraday ─────────────────────────────────────────────────
def test_entry_cutoff_and_direction_rules():
    assert R.intraday_entry_allowed(time(12, 59))
    assert not R.intraday_entry_allowed(time(13, 0))
    assert R.direction_allowed("PE", "BEARISH ⚠️")
    assert not R.direction_allowed("PE", "NEUTRAL ⚖️")


def test_time_stop_only_after_deadline_and_without_progress():
    t0 = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
    assert not R.time_stop_due(t0, t0 + timedelta(minutes=89), 100.0, 100.0, 90, 3.0)
    assert R.time_stop_due(t0, t0 + timedelta(minutes=90), 102.9, 100.0, 90, 3.0)
    assert not R.time_stop_due(t0, t0 + timedelta(minutes=90), 103.0, 100.0, 90, 3.0)


def test_simulated_time_stop_exits_flat_trade():
    t0 = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
    candles = [bar(t0 + timedelta(minutes=i), 100, 101, 99, 100.5) for i in range(200)]
    assert simulate_intraday(candles, t0, 100, 88, 114)[0] == "EOD_SQUARE_OFF"
    reason, px = simulate_intraday(candles, t0, 100, 88, 114, 90, 3.0)
    assert reason == "TIME_STOP" and px == 100.5


def test_monitor_applies_time_stop_and_records_charges():
    t0 = datetime(2026, 12, 18, 10, 0, tzinfo=IST)

    class FakeKite:
        def instruments(self, _):
            return [{"tradingsymbol": "ABC26DEC100CE", "instrument_token": 1}]

        def historical_data(self, *_):
            return [bar(t0 + timedelta(minutes=i), 10, 10.1, 9.9, 10.05) for i in range(120)]

    sig = {"option_symbol": "ABC26DEC100CE", "symbol": "ABC", "entry_price": 10.0, "t1": 11.4, "t2": 12.4,
           "stop_loss": 8.8, "lots": 1, "lot_size": 500, "signal_time": t0.isoformat(), "status": "OPEN",
           "trade_date": "20261218"}
    state = {"trades": {}}
    observe_trades(state, {"ABC26DEC100CE": dict(sig)}, FakeKite(), t0 + timedelta(minutes=119))
    tr = state["trades"]["ABC26DEC100CE"]
    assert tr["close_reason"] == "TIME_STOP"
    assert tr["charges"] > 0 and abs(tr["net_pnl"] - (tr["pnl"] - tr["charges"])) < 1e-6


# ── BTST ─────────────────────────────────────────────────────
def test_btst_lots_sized_on_gap_risk():
    assert R.BTST_RISK_PCT_OF_ACCOUNT == 2.0
    # premium 10, lot 500: 40% gap = Rs2,000/lot -> Rs10,000 budget (2%) allows 5 lots
    assert R.btst_lots(10.0, 500, 500000, sl_risk=1.5) == 5
    # premium 100, lot 150: 40% gap = Rs6,000/lot -> 1 lot at 2%, skipped at the old 1%
    assert R.btst_lots(100.0, 150, 500000, sl_risk=15.0) == 1
    assert R.btst_lots(100.0, 150, 500000, sl_risk=15.0, risk_pct=1.0) == 0
    # premium 200, lot 150: 40% gap = Rs12,000/lot > Rs10,000 budget -> skip
    assert R.btst_lots(200.0, 150, 500000, sl_risk=30.0) == 0


def test_btst_targets_follow_final_stop():
    t1, t2 = R.btst_targets(100.0, 75.0)          # 25% stop after gap protection
    assert t1 == 137.5 and t2 == 162.5            # 1.5R / 2.5R, not the old 15%-based levels


def test_index_btst_needs_clear_trend():
    assert R.index_btst_direction(0.6, 26000, 25900) == "BULLISH"
    assert R.index_btst_direction(-0.6, 25800, 25900) == "BEARISH"
    assert R.index_btst_direction(0.2, 26000, 25900) is None
    assert R.index_btst_direction(0.6, 25850, 25900) is None   # up on the day but faded below the open


def test_results_calendar_window():
    cal = {"TCS": ["2026-12-21"], "INFY": ["2026-12-30"]}
    today = date(2026, 12, 18)
    assert R.has_results_soon("TCS", today, cal)
    assert not R.has_results_soon("INFY", today, cal)
    assert not R.has_results_soon("TCS", today, None)          # NSE down -> fail open


def test_btst_gap_fills_at_open_not_at_stop():
    day = datetime(2026, 12, 18, 9, 15, tzinfo=IST)
    candles = [bar(day, 60, 62, 55, 58)] + [bar(day + timedelta(minutes=i), 58, 59, 57, 58) for i in range(1, 30)]
    reason, px = simulate_btst(candles, entry=100, sl=85, t1=122.5, t2=137.5)
    assert reason == "GAP_THROUGH_SL" and px == 60


def test_redact_secrets():
    msg = "400 Client Error for url: https://api.telegram.org/bot1234567890:FAKEfakeFAKEfakeFAKEfakeFAKEfake123/sendMessage"
    assert "FAKEfake" not in R.redact_secrets(msg)


def test_btst_audit_ignores_quotes_from_the_scan_session():
    import sys
    sys.path.insert(0, "src/scanners")
    from src.scanners.daily_11am_btst_summary import quote_after_scan
    assert not quote_after_scan({"last_trade_time": "2026-12-18 15:29:59"}, "2026-12-18")   # weekend run
    assert quote_after_scan({"last_trade_time": "2026-12-21 10:59:00"}, "2026-12-18")
    assert not quote_after_scan({}, "2026-12-18")


def test_intraday_premium_floor_has_no_big_lot_exception():
    import inspect
    from src.scanners import options_data_provider as odp

    assert R.INTRADAY_MIN_PREMIUM == 3.50
    src = inspect.getsource(odp.resolve_option_candidate)
    assert "min_premium = rules.INTRADAY_MIN_PREMIUM" in src
    assert "1.80 if" not in src


# ── BTST: stock CE only, stocks sold at the open (10-year test, 19-Dec-2026) ──
def _cand(symbol, opt_type, score=90):
    return {"symbol": symbol, "option_type": opt_type, "score": score,
            "option_symbol": f"{symbol}26DEC100{opt_type}", "spread_pct": 1, "open_interest": 1}


def test_btst_stock_pe_blocked_index_pe_kept():
    assert R.BTST_STOCK_PE_ALLOWED is False
    assert R.btst_side_allowed("CE", is_index=False)
    assert not R.btst_side_allowed("PE", is_index=False)
    assert R.btst_side_allowed("PE", is_index=True)
    assert R.btst_side_allowed("PE", is_index=False, allow_stock_pe=True)


def test_btst_selection_drops_stock_pe():
    import sys
    sys.path.insert(0, "src/scanners")
    from btst_batch import select_candidates

    stocks = [_cand("SBIN", "PE", 98), _cand("INFY", "CE", 95), _cand("TCS", "PE", 94), _cand("ITC", "CE", 92)]
    picked = select_candidates(stocks, [_cand("NIFTY", "PE", 91)])
    assert [(c["symbol"], c["option_type"]) for c in picked] == [("INFY", "CE"), ("ITC", "CE"), ("NIFTY", "PE")]
    old = select_candidates(stocks, [], allow_stock_pe=True)
    assert {c["option_type"] for c in old} == {"CE", "PE"}


class _FakeKite:
    def __init__(self, quotes):
        self.quotes = quotes

    def quote(self, keys):
        return self.quotes


def _btst_batch(tmp_path, scan_date, cands):
    import json
    for c in cands:
        c.update({"ltp": 10.0, "entry_price": 10.0, "recommended_qty": 1, "lot_size": 100,
                  "t1": 11.5, "t2": 12.5, "powerful_sl": 8.5})
    (tmp_path / f"btst_alert_batch_{scan_date.replace('-', '')}.json").write_text(json.dumps({
        "schema_version": 1, "batch_id": "BTST-T", "scan_date": scan_date, "created_at": scan_date,
        "source_log": "x", "selected_candidates": cands, "telegram_delivery": {}}))


def test_11am_summary_sells_stock_btst_at_open(tmp_path):
    import sys
    sys.path.insert(0, "src/scanners")
    from daily_11am_btst_summary import evaluate_btst_performance

    _btst_batch(tmp_path, "2026-12-18", [_cand("INFY", "CE"), _cand("NIFTY", "CE")])
    q = lambda o, h, l, c: {"last_price": c, "last_trade_time": "2026-12-21 10:59:00",
                            "ohlc": {"open": o, "high": h, "low": l}}
    kite = _FakeKite({"NFO:INFY26DEC100CE": q(10.8, 13.0, 8.0, 9.0),     # T2 and SL in range: ignored
                      "NFO:NIFTY26DEC100CE": q(10.2, 12.0, 9.9, 11.0)})  # index keeps stop/targets
    at = datetime(2026, 12, 21, 11, 0, tzinfo=IST)
    rep = evaluate_btst_performance(tmp_path, "2026-12-18", at=at, kite=kite)
    infy, nifty = rep["trades"]
    assert infy["outcome"].startswith("SOLD AT OPEN") and infy["outcome_price"] == 10.8
    assert round(infy["rule_pnl"], 2) == 80.0
    assert nifty["outcome"].startswith("TARGET 1") and nifty["outcome_price"] == 11.5


# ── Intraday rules from the 1-year backtest (20-Dec-2026) ──
def test_intraday_entry_window_starts_at_10():
    assert not R.intraday_entry_allowed(time(9, 50))
    assert R.intraday_entry_allowed(time(10, 0))
    assert R.intraday_entry_allowed(time(10, 20))


def test_vwap_confirmation():
    assert R.vwap_confirms("BULLISH", 101, 100)
    assert not R.vwap_confirms("BULLISH", 99, 100)
    assert R.vwap_confirms("BEARISH", 99, 100)
    assert not R.vwap_confirms("BEARISH", 101, 100)
    assert R.vwap_confirms("BULLISH", 99, 0)            # no VWAP in the quote: do not block
    assert R.vwap_confirms("BULLISH", 99, 100, enabled=False)


def test_monitor_exits_at_t2_not_t1():
    from src.scanners.intraday_trade_monitor import observe_trades

    assert R.INTRADAY_EXIT_TARGET == "T2"
    start = datetime(2026, 12, 21, 10, 20, 19, tzinfo=IST)
    sig = {"option_symbol": "INFY26DEC1600CE", "symbol": "INFY", "trade_date": "20261221", "status": "OPEN",
           "signal_time": start.isoformat(), "entry_price": 10.0, "stop_loss": 9.0, "t1": 11.4, "t2": 12.4,
           "lots": 1, "lot_size": 100}

    class K:
        def instruments(self, ex):
            return [{"tradingsymbol": "INFY26DEC1600CE", "instrument_token": 1}]

        def historical_data(self, tok, a, b, iv):
            t0 = start.replace(second=0) + timedelta(minutes=1)
            return [bar(t0, 10, 11.6, 9.8, 11.5),                                # T1 touched: no exit
                    bar(t0 + timedelta(minutes=1), 11.5, 12.6, 11.2, 12.5)]       # T2 hit

    state = {"trades": {}}
    observe_trades(state, {"x": dict(sig)}, K(), start + timedelta(minutes=5))
    t = state["trades"]["x"]
    assert t["close_reason"] == "T2_HIT" and t["close_price"] == 12.4


def test_session_vwap_fallback_from_minute_candles():
    import sys
    sys.path.insert(0, "src/scanners")
    from run_options_intraday_scan_powerful_sl import session_vwap_from_candles

    class K:
        def historical_data(self, tok, a, b, iv):
            return [{"high": 101, "low": 99, "close": 100, "volume": 100},
                    {"high": 111, "low": 109, "close": 110, "volume": 300}]

    assert abs(session_vwap_from_candles(K(), 1) - 107.5) < 1e-9
    assert session_vwap_from_candles(None, 1) == 0.0
