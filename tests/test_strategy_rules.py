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
    # premium 10, lot 500: 40% gap = Rs2,000/lot -> Rs5,000 budget allows 2 lots
    assert R.btst_lots(10.0, 500, 500000, sl_risk=1.5) == 2
    # premium 100, lot 150: 40% gap = Rs6,000/lot > Rs5,000 budget -> skip
    assert R.btst_lots(100.0, 150, 500000, sl_risk=15.0) == 0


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
