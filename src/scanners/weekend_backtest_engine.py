"""
Weekend Backtest Engine
=======================
Runs on Saturday to replay Mon-Fri trading using historical 5-min data.
Validates thresholds, simulates all quality shields, generates Telegram + Google Drive report.

Usage:
    python src/scanners/weekend_backtest_engine.py --days 5
    python src/scanners/weekend_backtest_engine.py --days 10 --test-thresholds
"""

import sys
import os
import json
import time as time_mod
import argparse
from datetime import datetime, timedelta, time
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
import pandas as pd
import numpy as np

# Add project root to path
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.scanners.options_data_provider import (
    get_kite_client, get_nfo_instruments,
    calculate_powerful_sl_engine
)
from src.scanners.run_options_intraday_scan_powerful_sl import (
    get_latest_news_symbols, get_live_market_movers
)
from src.scanners.run_btst_options_scan_powerful_sl import (
    select_candidates, passes_theta_filter, INDEX_SYMBOLS
)
from src.scanners.btst_batch import now_ist
from src.scanners.intraday_trade_monitor import observe_trades, load_signals, SQUARE_OFF_TIME
from src.scanners.intraday_trade_monitor import IST as IST_ZONE, LOG_DIR as SIGNAL_LOG_DIR
from src.scanners import strategy_rules as rules
from src.scanners.daily_4pm_intraday_summary import reconcile_final_eod_trades

IST = datetime.now().astimezone().tzinfo

# ──────────────────────────────────────────────────────────────
# HISTORICAL DATA FETCHER (RATE-LIMITED & CACHED)
# ──────────────────────────────────────────────────────────────

_LAST_KITE_CALL_TS = 0.0
_TOKEN_CACHE: Dict[str, Optional[int]] = {}
_HIST_CACHE: Dict[Tuple[int, str], pd.DataFrame] = {}
BTST_PENDING: List[str] = []        # BTST trades whose next session has not traded yet (counted next week)
FETCH_FAILURES: List[str] = []      # downloads that still failed after every retry (shown in the report)


def _kite_call_with_retry(fn, *args, min_interval: float = 0.40, max_retries: int = 6, **kwargs):
    """Execute a Kite API call with rate limiting and exponential backoff on 429/Too many requests.
    Six retries over about 50 s (Kite allows 3 historical requests a second per app, shared with
    every other job on the VM)."""
    global _LAST_KITE_CALL_TS
    backoff_schedule = [1.2, 2.5, 5.0, 8.0, 12.0, 20.0]

    for attempt in range(max_retries + 1):
        elapsed = time_mod.monotonic() - _LAST_KITE_CALL_TS
        if elapsed < min_interval:
            time_mod.sleep(min_interval - elapsed)

        try:
            _LAST_KITE_CALL_TS = time_mod.monotonic()
            return fn(*args, **kwargs)
        except Exception as e:
            err_msg = str(e).lower()
            is_rate_limit = any(k in err_msg for k in ("too many requests", "429", "rate limit"))
            is_transient = is_rate_limit or any(k in err_msg for k in ("timeout", "timed out", "connection"))
            if is_transient and attempt < max_retries:
                wait_s = backoff_schedule[min(attempt, len(backoff_schedule) - 1)]
                time_mod.sleep(wait_s)
                continue
            raise


def fetch_historical_5min(kite, instrument_token: int, from_date: datetime, to_date: datetime) -> pd.DataFrame:
    """Fetch 5-minute historical candles from Zerodha Kite with per-run caching & rate limit retry."""
    cache_key = (int(instrument_token), from_date.strftime("%Y-%m-%d"))
    if cache_key in _HIST_CACHE:
        return _HIST_CACHE[cache_key]

    try:
        data = _kite_call_with_retry(
            kite.historical_data,
            instrument_token,
            from_date,
            to_date,
            "5minute",
            min_interval=0.40,
        )
        if not data:
            _HIST_CACHE[cache_key] = pd.DataFrame()
            return _HIST_CACHE[cache_key]
        df = pd.DataFrame(data)
        df['date'] = pd.to_datetime(df['date'])
        df.set_index('date', inplace=True)
        # Ensure IST timezone
        if df.index.tz is None:
            df.index = df.index.tz_localize('UTC').tz_convert('Asia/Kolkata')
        else:
            df.index = df.index.tz_convert('Asia/Kolkata')
        # Filter market hours 09:15-15:30
        df = df.between_time('09:15', '15:30')
        _HIST_CACHE[cache_key] = df
        return df
    except Exception as e:
        print(f"  ⚠️ Historical fetch error for token {instrument_token}: {e}")
        FETCH_FAILURES.append(f"{instrument_token} {from_date:%d-%b}: {str(e)[:60]}")
        return pd.DataFrame()


def _resolve_instrument_token(kite, key: str) -> Optional[int]:
    """Resolve and cache Kite instrument_token via kite.quote."""
    if key in _TOKEN_CACHE:
        return _TOKEN_CACHE[key]
    quote = _kite_call_with_retry(kite.quote, [key], min_interval=0.35)
    if key not in quote:
        _TOKEN_CACHE[key] = None
        return None
    token = quote[key].get("instrument_token")
    _TOKEN_CACHE[key] = token
    return token


def get_spot_historical_5min(kite, symbol: str, from_date: datetime, to_date: datetime) -> pd.DataFrame:
    """Get 5-min spot data for a symbol."""
    try:
        if symbol in ["NIFTY", "NIFTY 50"]:
            spot_key = "NSE:NIFTY 50"
        elif symbol == "BANKNIFTY":
            spot_key = "NSE:NIFTY BANK"
        elif symbol == "SENSEX":
            spot_key = "BSE:SENSEX"
        else:
            spot_key = f"NSE:{symbol}"

        token = _resolve_instrument_token(kite, spot_key)
        if not token:
            return pd.DataFrame()
        return fetch_historical_5min(kite, token, from_date, to_date)
    except Exception as e:
        print(f"  ⚠️ Spot historical error for {symbol}: {e}")
        return pd.DataFrame()


def get_option_historical_5min(
    kite,
    tradingsymbol: str,
    exchange: str,
    from_date: datetime,
    to_date: datetime,
    instrument_token: Optional[int] = None,
) -> pd.DataFrame:
    """Get 5-min option data for a specific contract."""
    try:
        token = instrument_token
        if not token:
            key = f"{exchange}:{tradingsymbol}"
            token = _resolve_instrument_token(kite, key)
        if not token:
            return pd.DataFrame()
        return fetch_historical_5min(kite, token, from_date, to_date)
    except Exception as e:
        print(f"  ⚠️ Option historical error for {tradingsymbol}: {e}")
        return pd.DataFrame()


# ──────────────────────────────────────────────────────────────
# HISTORICAL SIMULATION ENGINE
# ──────────────────────────────────────────────────────────────

class _RetryKite:
    """Kite client whose historical_data / instruments calls go through the rate-limit retry."""

    def __init__(self, kite):
        self._kite = kite

    def historical_data(self, *args, **kwargs):
        return _kite_call_with_retry(self._kite.historical_data, *args, **kwargs)

    def instruments(self, *args, **kwargs):
        return _kite_call_with_retry(self._kite.instruments, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._kite, name)


def _intraday_scores(day_str: str) -> Dict[str, float]:
    scores: Dict[str, float] = {}
    for path in sorted(SIGNAL_LOG_DIR.glob(f"intraday_scan_powerful_sl_{day_str}_*.json")):
        try:
            for c in json.loads(path.read_text(encoding="utf-8")).get("candidates", []) or []:
                scores.setdefault(str(c.get("option_symbol")), float(c.get("score", 0) or 0))
        except (OSError, ValueError):
            continue
    return scores


def _hhmm(value) -> Optional[str]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).strftime("%H:%M")
    except ValueError:
        return str(value)[11:16]


def simulate_intraday_day(kite, date: datetime) -> List[Dict]:
    """Grade the intraday alerts actually sent on `date` (20-Dec-2026 rewrite).

    Signals come from that day's scan logs (the same loader and 10-a-day cap as the live
    monitor) and are graded by the live monitor's observe_trades on Kite minute candles:
    T2 or stop, 90-minute time stop, 15:25 square-off. P&L is after charges.
    Before this rewrite every stock on Saturday's news list was traded both as CE and PE on
    every day of the week, which double-counted (e.g. SUNPHARMA 20 trades in a week).
    """
    day = date.strftime("%Y%m%d")
    print(f"  📅 Intraday alerts sent on {date.strftime('%d-%b-%Y')}...")
    signals = load_signals(day)
    if not signals:
        return []
    state: Dict[str, Any] = {"trades": {}}
    end = datetime.combine(date.date(), time(15, 31)).replace(tzinfo=IST_ZONE)
    observe_trades(state, signals, _RetryKite(kite), end)
    scores = _intraday_scores(day)
    trades = []
    for opt_sym, t in state["trades"].items():
        if t.get("status") != "CLOSED":
            FETCH_FAILURES.append(f"{opt_sym} {date:%d-%b}: no minute data")
            print(f"    ⚠️ {opt_sym}: no minute data, not graded")
            continue
        qty = int(t.get("lots", 1) or 1) * int(t.get("lot_size", 1) or 1)
        entry = float(t["entry_price"])
        trades.append({
            "symbol": t["symbol"], "tradingsymbol": opt_sym, "option_type": t.get("option_type"),
            "strategy": "INTRADAY", "trade_date": date.strftime("%Y-%m-%d"),
            "entry_price": round(entry, 2), "exit_price": round(float(t["close_price"]), 2),
            "exit_reason": t.get("close_reason"), "entry_time": _hhmm(t.get("signal_time")),
            "exit_time": _hhmm(t.get("close_time")),
            "gross_pnl": round(float(t.get("pnl", 0)), 2), "charges": round(float(t.get("charges", 0)), 2),
            "pnl": round(float(t.get("net_pnl", t.get("pnl", 0))), 2), "pnl_pct": round(float(t.get("pnl_pct", 0)), 2),
            "max_risk": round((entry - float(t.get("stop_loss") or 0)) * qty, 2) if t.get("stop_loss") else None,
            "score": scores.get(opt_sym, 0), "capital_needed": round(float(t.get("capital") or entry * qty), 2),
        })
    return trades


def grade_btst_candidate(c: Dict, bars: List[Dict], scan_day) -> Optional[Dict]:
    """Same rules as the 11:45 BTST report, on the next session's minute candles:
    stocks are sold at the 09:15 open; indices take a gap through the stop at the open, then
    stop / T2 / T1 by 11:00 (stop first when unclear), else exit at the 11:00 price."""
    def stamp(bar):
        d = bar["date"] if isinstance(bar["date"], datetime) else datetime.fromisoformat(str(bar["date"]))
        return d.replace(tzinfo=None)
    later = [b for b in bars if stamp(b).date() > scan_day]
    if not later:
        return None
    nxt = stamp(later[0]).date()
    day_bars = [b for b in later if stamp(b).date() == nxt]
    entry = float(c.get("entry_price", c.get("ltp")))
    sl = float(c.get("powerful_sl", c.get("sl", entry * 0.85)))
    t1 = float(c.get("t1", entry * 1.25))
    t2 = float(c.get("t2", entry * 1.50))
    open_px = float(day_bars[0]["open"])
    is_index = str(c.get("symbol", "")).upper() in INDEX_SYMBOLS
    if rules.BTST_STOCK_EXIT_AT_OPEN and not is_index:
        return {"exit_price": open_px, "exit_reason": "SOLD_AT_OPEN", "exit_time": stamp(day_bars[0]), "exit_day": nxt}
    if open_px <= sl:
        return {"exit_price": open_px, "exit_reason": "GAP_THROUGH_SL", "exit_time": stamp(day_bars[0]), "exit_day": nxt}
    window = [b for b in day_bars if stamp(b).time() < time(11, 0)] or day_bars[:1]
    for b in window:
        if float(b["low"]) <= sl:
            return {"exit_price": sl, "exit_reason": "SL_HIT", "exit_time": stamp(b), "exit_day": nxt}
        if float(b["high"]) >= t2:
            return {"exit_price": t2, "exit_reason": "T2_HIT", "exit_time": stamp(b), "exit_day": nxt}
    if max(float(b["high"]) for b in window) >= t1:
        hit = next(b for b in window if float(b["high"]) >= t1)
        return {"exit_price": t1, "exit_reason": "T1_HIT", "exit_time": stamp(hit), "exit_day": nxt}
    last = window[-1]
    return {"exit_price": float(last["close"]), "exit_reason": "FLAT_1100", "exit_time": stamp(last), "exit_day": nxt}


def btst_result_path(day) -> Path:
    return SIGNAL_LOG_DIR / f"btst_result_{day.strftime('%Y%m%d')}.json"


def load_saved_btst(day) -> Dict[str, Dict]:
    """Grades saved by the 11:45 check on the sale day, keyed by contract. Needed because Kite drops
    a contract after expiry, so it can no longer be priced on Saturday."""
    try:
        trades = json.loads(btst_result_path(day).read_text(encoding="utf-8")).get("trades", [])
        return {t["tradingsymbol"]: t for t in trades}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def save_btst_grades(kite, scan_day: datetime) -> int:
    """Grade the batch sent on `scan_day` and save it; returns how many trades are saved."""
    trades = simulate_btst_day(kite, kite.instruments("NFO") + kite.instruments("BFO"), scan_day)
    if trades:
        path = btst_result_path(scan_day)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps({"scan_date": f"{scan_day:%Y-%m-%d}", "trades": trades}, indent=2), encoding="utf-8")
        os.replace(temp, path)
    return len(trades)


def carried_btst_day(start_date: datetime) -> Optional[datetime]:
    """The last BTST batch before the week. It is sold inside the week, so it belongs to it."""
    for back in range(1, 11):
        day = start_date - timedelta(days=back)
        if (SIGNAL_LOG_DIR / f"btst_alert_batch_{day.strftime('%Y%m%d')}.json").exists():
            return day
    return None


def simulate_btst_day(kite, instruments, date: datetime) -> List[Dict]:
    """Grade the BTST batch actually sent on `date` (logs/btst_alert_batch_YYYYMMDD.json) on the
    next session's real option minute candles, with the live exit rules (20-Dec-2026 rewrite;
    before, BTST was bought and sold on the same day, in both directions)."""
    path = SIGNAL_LOG_DIR / f"btst_alert_batch_{date.strftime('%Y%m%d')}.json"
    print(f"  🌙 BTST batch sent on {date.strftime('%d-%b-%Y')}...")
    if not path.exists():
        return []
    try:
        batch = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    tokens = {i.get("tradingsymbol"): i.get("instrument_token") for i in instruments}
    saved = load_saved_btst(date)
    trades = []
    for c in batch.get("selected_candidates", []) or []:
        opt_sym = str(c.get("option_symbol"))
        if opt_sym in saved:
            trades.append(saved[opt_sym])
            continue
        token = c.get("instrument_token") or tokens.get(opt_sym)
        if not token:
            FETCH_FAILURES.append(f"{opt_sym} {date:%d-%b}: contract not found (expired?)")
            continue
        try:
            bars = _kite_call_with_retry(kite.historical_data, token, date + timedelta(days=1),
                                         date + timedelta(days=6, hours=16), "minute")
        except Exception as exc:                                  # noqa: BLE001
            FETCH_FAILURES.append(f"{opt_sym} {date:%d-%b}: {str(exc)[:60]}")
            continue
        res = grade_btst_candidate(c, bars or [], date.date())
        if res is None:
            BTST_PENDING.append(f"{opt_sym} {date:%d-%b}")
            continue
        entry = float(c.get("entry_price", c.get("ltp")))
        qty = int(c.get("recommended_qty", 1) or 1) * int(c.get("lot_size", 1) or 1)
        gross = (res["exit_price"] - entry) * qty
        charges = rules.option_round_trip_charges(entry, res["exit_price"], qty, rules.exchange_for_symbol(opt_sym))
        trades.append({
            "symbol": c.get("symbol"), "tradingsymbol": opt_sym, "option_type": c.get("option_type"),
            "strategy": "BTST", "trade_date": date.strftime("%Y-%m-%d"),
            "entry_price": round(entry, 2), "exit_price": round(res["exit_price"], 2),
            "exit_reason": res["exit_reason"], "entry_time": "15:00",
            "exit_time": f"{res['exit_day']:%d-%b} {res['exit_time']:%H:%M}",
            "exit_date": f"{res['exit_day']:%Y-%m-%d}",
            "gross_pnl": round(gross, 2), "charges": round(charges, 2), "pnl": round(gross - charges, 2),
            "pnl_pct": round((res["exit_price"] - entry) / entry * 100, 2) if entry else 0.0,
            "max_risk": round((entry - float(c.get("powerful_sl", c.get("sl", 0)) or 0)) * qty, 2),
            "score": float(c.get("score", 0) or 0), "capital_needed": round(entry * qty, 2),
        })
    return trades


def simulate_single_trade_historical(opt_df: pd.DataFrame, entry_price: float, sl_price: float,
                                     t1: float, t2: float, sym: str, tradingsymbol: str,
                                     opt_type: str, date: datetime, lots: int, lot_size: int,
                                     score: int, sent: str, meta: dict) -> Optional[Dict]:
    """Simulate a single trade from entry to exit using 5-min historical data."""

    if opt_df.empty:
        return None

    # Use actual entry from first candle open
    actual_entry = opt_df.iloc[0]['open']

    # Use provided SL/T1/T2
    sl = sl_price
    t1 = t1
    t2 = t2

    # Simulate minute-by-minute
    exit_price = actual_entry
    exit_reason = "NO_EXIT"
    exit_time = None

    for idx, row in opt_df.iterrows():
        high, low, close = row['high'], row['low'], row['close']
        candle_time = idx

        # Check SL hit (conservative: if low <= SL)
        if low <= sl:
            exit_price = sl
            exit_reason = "SL_HIT"
            exit_time = candle_time
            break

        # Check T2 hit (conservative: if high >= T2)
        if high >= t2:
            exit_price = t2
            exit_reason = "T2_HIT"
            exit_time = candle_time
            break

        # Check T1 hit (if not already hit T2)
        if high >= t1 and exit_reason != "T2_HIT":
            if exit_reason == "NO_EXIT":
                exit_reason = "T1_HIT"
                exit_price = t1
                exit_time = candle_time
                # Don't break - continue to see if T2 or SL hits later

    # EOD square-off at 15:25 if still open
    if exit_reason == "NO_EXIT":
        eod_candles = opt_df[opt_df.index.time <= time(15, 25)]
        if not eod_candles.empty:
            last_candle = eod_candles.iloc[-1]
            exit_price = last_candle['close']
            exit_time = eod_candles.index[-1]
            exit_reason = "EOD_SQUARE_OFF"
        else:
            exit_price = actual_entry
            exit_time = opt_df.index[-1]
            exit_reason = "NO_DATA_EOD"

    # Calculate P&L
    total_qty = lots * lot_size
    pnl = (exit_price - actual_entry) * total_qty
    pnl_pct = ((exit_price - actual_entry) / actual_entry * 100) if actual_entry else 0

    return {
        **{
            "symbol": sym,
            "tradingsymbol": tradingsymbol,
            "option_type": opt_type,
            "strategy": "INTRADAY" if "INTRADAY" in str(meta) else "BTST",
            "trade_date": date.strftime("%Y-%m-%d"),
            "entry_price": round(actual_entry, 2),
            "exit_price": round(exit_price, 2),
            "exit_reason": exit_reason,
            "entry_time": opt_df.index[0].strftime("%H:%M"),
            "exit_time": exit_time.strftime("%H:%M") if exit_time else None,
            "pnl": round(pnl, 2),
            "pnl_pct": round(pnl_pct, 2),
            "max_risk": round((actual_entry - sl) * total_qty, 2),
            "score": score,
            "sentiment_catalyst": sent,
            "capital_needed": round(actual_entry * total_qty, 2),
        }
    }


# ──────────────────────────────────────────────────────────────
# THRESHOLD TESTING
# ──────────────────────────────────────────────────────────────

def test_thresholds(all_trades: List[Dict], thresholds: List[int]) -> Dict:
    """Test different min-score thresholds against simulated trades."""
    results = {}

    for threshold in thresholds:
        filtered = [t for t in all_trades if t.get("score", 0) >= threshold]

        if not filtered:
            results[threshold] = {"trades": 0, "wins": 0, "win_rate": 0, "net_pnl": 0, "avg_win": 0, "avg_loss": 0}
            continue

        wins = [t for t in filtered if t["pnl"] > 0]
        losses = [t for t in filtered if t["pnl"] < 0]

        results[threshold] = {
            "trades": len(filtered),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(filtered) * 100, 1),
            "net_pnl": round(sum(t["pnl"] for t in filtered), 2),
            "avg_win": round(np.mean([t["pnl"] for t in wins]), 2) if wins else 0,
            "avg_loss": round(np.mean([t["pnl"] for t in losses]), 2) if losses else 0,
            "total_capital": round(sum(t.get("capital_needed", 0) for t in filtered), 2),
            "return_pct": round(sum(t["pnl"] for t in filtered) / sum(t.get("capital_needed", 0) for t in filtered) * 100, 2) if sum(t.get("capital_needed", 0) for t in filtered) > 0 else 0,
        }

    return results


# ──────────────────────────────────────────────────────────────
# REPORT GENERATION
# ──────────────────────────────────────────────────────────────

def generate_telegram_report(period_start: datetime, period_end: datetime,
                             intraday_trades: List[Dict], btst_trades: List[Dict],
                             threshold_results: Dict) -> str:
    """Generate formatted Telegram report."""

    all_trades = intraday_trades + btst_trades
    wins = [t for t in all_trades if t["pnl"] > 0]
    losses = [t for t in all_trades if t["pnl"] < 0]
    total_pnl = sum(t["pnl"] for t in all_trades)
    total_capital = sum(t.get("capital_needed", 0) for t in all_trades)
    win_rate = (len(wins) / len(all_trades) * 100) if all_trades else 0

    from telegram_alerts import tg_ui as ui

    def block(name, trades):
        w = [t for t in trades if t["pnl"] > 0]
        l = [t for t in trades if t["pnl"] < 0]
        pnl = sum(t["pnl"] for t in trades)
        return ui.join(f"<b>{name}</b>", ui.kv([
            ("Net P&L", ui.rupees(pnl, 0, signed=True)),
            ("Trades", f"{len(trades)}  win {len(w) / len(trades) * 100:.0f}%" if trades else "0"),
            ("Avg win", ui.rupees(float(np.mean([t["pnl"] for t in w])), 0) if w else "—"),
            ("Avg loss", ui.rupees(float(np.mean([t["pnl"] for t in l])), 0) if l else "—"),
        ]))

    sens = [("Score", "Trades", "Win", "P&L ₹")]
    for thresh, st in sorted(threshold_results.items()):
        sens.append((f"≥{thresh}" + (" *" if thresh in (86, 90) else ""), st.get("trades", 0),
                     f"{float(st.get('win_rate', 0)):.0f}%", ui.signed(float(st.get("net_pnl", 0)))))

    symbol_stats = {}
    for t in all_trades:
        st = symbol_stats.setdefault(t.get("symbol", ""), {"trades": 0, "wins": 0, "pnl": 0.0})
        st["trades"] += 1
        st["wins"] += t["pnl"] > 0
        st["pnl"] += t["pnl"]
    flags = []
    for sym, st in sorted(symbol_stats.items(), key=lambda x: x[1]["pnl"]):
        if st["trades"] >= 2 and (st["wins"] / st["trades"] < 0.4 or st["pnl"] < -5000):
            flags.append(ui.trade_line(st["pnl"], sym, f"{st['trades']} trades · win {st['wins'] / st['trades'] * 100:.0f}%", st["pnl"]))

    ret = f"  {total_pnl / total_capital * 100:+.1f}%" if total_capital else ""
    return ui.join(
        ui.header(ui.tone(total_pnl), "Weekend backtest",
                  f"{period_start.strftime('%d %b')} – {period_end.strftime('%d %b %Y')} · intraday ≥90, BTST ≥86"),
        ui.RULE,
        ui.kv([("Net P&L", ui.rupees(total_pnl, 0, signed=True) + ret), ("Trades", f"{len(all_trades)}  win {win_rate:.0f}%"),
               ("Capital", ui.rupees(total_capital, 0))]),
        ui.THIN, block("⚡ Intraday", intraday_trades), block("🌙 BTST", btst_trades),
        ui.THIN, "<b>Score threshold</b>  <i>(* = live setting)</i>", ui.table(sens, "lrrr"),
        (ui.THIN + "\n<b>Weak symbols</b>\n" + "\n".join(flags)) if flags else "",
        ui.note(f"⚠️ {len(FETCH_FAILURES)} price downloads failed after retries: some trades may be missing.")
        if FETCH_FAILURES else "",
        ui.note(f"🌙 {len(BTST_PENDING)} BTST trades are not sold yet: counted in next week's report.")
        if BTST_PENDING else "",
        ui.footer("alerts actually sent · live exit rules · after charges, before slippage"))


def generate_excel_report(period_start: datetime, period_end: datetime,
                          intraday_trades: List[Dict], btst_trades: List[Dict],
                          threshold_results: Dict) -> str:
    """Generate Excel report with multiple sheets."""
    output_file = f"Weekend_Backtest_{datetime.now().strftime('%Y-%m-%d')}.xlsx"

    all_trades = intraday_trades + btst_trades

    with pd.ExcelWriter(output_file, engine='openpyxl') as writer:
        # Sheet 1: All Trades
        if all_trades:
            df_all = pd.DataFrame(all_trades)
            cols_order = [
                "trade_date", "strategy", "symbol", "tradingsymbol", "option_type",
                "entry_price", "exit_price", "exit_reason", "entry_time", "exit_time",
                "pnl", "pnl_pct", "score", "capital_needed", "max_risk"
            ]
            df_all = df_all[[c for c in cols_order if c in df_all.columns]]
            df_all.to_excel(writer, sheet_name='All Trades', index=False)

        # Sheet 2: Intraday Trades
        if intraday_trades:
            df_intra = pd.DataFrame(intraday_trades)
            df_intra.to_excel(writer, sheet_name='Intraday', index=False)

        # Sheet 3: BTST Trades
        if btst_trades:
            df_btst = pd.DataFrame(btst_trades)
            df_btst.to_excel(writer, sheet_name='BTST', index=False)

        # Sheet 4: Threshold Analysis
        thresh_df = pd.DataFrame.from_dict(threshold_results, orient='index')
        thresh_df.index.name = 'min_score'
        thresh_df.to_excel(writer, sheet_name='Threshold Analysis')

        # Sheet 5: Symbol Performance
        symbol_stats = {}
        for t in intraday_trades + btst_trades:
            sym = t.get("symbol", "")
            if sym not in symbol_stats:
                symbol_stats[sym] = {"trades": 0, "wins": 0, "pnl": 0, "capital": 0}
            symbol_stats[sym]["trades"] += 1
            if t["pnl"] > 0:
                symbol_stats[sym]["wins"] += 1
            symbol_stats[sym]["pnl"] += t["pnl"]
            symbol_stats[sym]["capital"] += t.get("capital_needed", 0)

        sym_df = pd.DataFrame.from_dict(symbol_stats, orient='index')
        sym_df["win_rate"] = (sym_df["wins"] / sym_df["trades"] * 100).round(1)
        sym_df["return_pct"] = (sym_df["pnl"] / sym_df["capital"] * 100).round(1)
        sym_df = sym_df.sort_values("pnl", ascending=False)
        sym_df.to_excel(writer, sheet_name='Symbol Performance')

        # Sheet 6: Summary
        summary_data = {
            "Period": [f"{period_start.strftime('%d-%b')} to {period_end.strftime('%d-%b-%Y')}"],
            "Intraday Threshold": [90],
            "BTST Threshold": [86],
            "Total Trades": [len(intraday_trades) + len(btst_trades)],
            "Intraday Trades": [len(intraday_trades)],
            "BTST Trades": [len(btst_trades)],
            "Win Rate %": [round((len([t for t in intraday_trades+btst_trades if t['pnl']>0]) / max(1, len(intraday_trades)+len(btst_trades))) * 100, 1)],
            "Total P&L": [sum(t['pnl'] for t in intraday_trades+btst_trades)],
            "Total Capital": [sum(t.get('capital_needed',0) for t in intraday_trades+btst_trades)],
            "Return %": [round(sum(t['pnl'] for t in intraday_trades+btst_trades) / max(1, sum(t.get('capital_needed',0) for t in intraday_trades+btst_trades)) * 100, 2)],
        }
        pd.DataFrame(summary_data).to_excel(writer, sheet_name='Summary', index=False)

    return output_file


# ──────────────────────────────────────────────────────────────
# MAIN ENGINE
# ──────────────────────────────────────────────────────────────

def run_weekend_backtest(days_back: int = 5, test_thresholds_flag: bool = False,
                         send_telegram: bool = True, upload_drive: bool = True) -> Dict:
    """Main backtest engine entry point."""

    print("=" * 80)
    print("📊 WEEKEND BACKTEST ENGINE".center(80))
    print("=" * 80)

    kite = get_kite_client()
    if not kite:
        print("❌ No Kite connection")
        return {"error": "No Kite connection"}

    print("✅ Connected to Kite")

    instruments = get_nfo_instruments(kite)
    print(f"✅ Loaded {len(instruments)} instruments")

    # Calculate date range
    end_date = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    # If today is Saturday/Sunday, use last Friday as end
    if end_date.weekday() >= 5:
        end_date = end_date - timedelta(days=end_date.weekday() - 4)  # Last Friday

    start_date = end_date - timedelta(days=days_back - 1)
    # Adjust to trading days only
    trading_days = []
    current = start_date
    while current <= end_date:
        if current.weekday() < 5:  # Mon-Fri
            trading_days.append(current)
        current += timedelta(days=1)

    print(f"📅 Backtest Period: {len(trading_days)} trading days ({start_date.strftime('%d-%b')} to {end_date.strftime('%d-%b-%Y')})")
    print(f"   Trading days: {[d.strftime('%a %d-%b') for d in trading_days]}")

    _HIST_CACHE.clear()
    _TOKEN_CACHE.clear()

    FETCH_FAILURES.clear()
    BTST_PENDING.clear()

    all_intraday_trades = []
    all_btst_trades = []

    # BTST counts in the week it is sold: start with the batch carried over from the week before.
    carried = carried_btst_day(start_date)
    if carried:
        all_btst_trades.extend(t for t in simulate_btst_day(kite, instruments, carried)
                               if t["exit_date"] >= start_date.strftime("%Y-%m-%d"))
        print(f"   BTST carried over: {len(all_btst_trades)} trades")

    # Simulate each trading day
    for trade_date in trading_days:
        print(f"\n{'='*60}")
        print(f"📅 Processing {trade_date.strftime('%A, %d-%b-%Y')}")
        print(f"{'='*60}")

        # Simulate Intraday
        intraday_trades = simulate_intraday_day(kite, trade_date)
        all_intraday_trades.extend(intraday_trades)
        print(f"   Intraday: {len(intraday_trades)} trades")

        # Simulate BTST
        btst_trades = simulate_btst_day(kite, instruments, trade_date)
        all_btst_trades.extend(btst_trades)
        print(f"   BTST: {len(btst_trades)} trades")

    # Threshold sensitivity analysis
    all_trades = all_intraday_trades + all_btst_trades
    thresholds = [85, 86, 88, 90, 92]
    threshold_results = test_thresholds(all_trades, thresholds)

    if BTST_PENDING:
        print(f"   BTST not sold yet, counted next week: {', '.join(BTST_PENDING)}")

    for failure in FETCH_FAILURES:
        print(f"⚠️ Not graded, missing from the P&L: {failure}")

    # Generate reports
    print(f"\n{'='*60}")
    print("📋 GENERATING REPORTS")
    print(f"{'='*60}")

    telegram_report = generate_telegram_report(
        trading_days[0], trading_days[-1],
        all_intraday_trades, all_btst_trades,
        threshold_results
    )

    excel_file = generate_excel_report(
        trading_days[0], trading_days[-1],
        all_intraday_trades, all_btst_trades,
        threshold_results
    )

    print(f"✅ Excel report: {excel_file}")

    # Send Telegram
    if send_telegram:
        try:
            from dotenv import load_dotenv
            import requests
            load_dotenv()
            from telegram_alerts import tg_ui as ui
            bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
            chat_id = os.getenv("TELEGRAM_CHAT_ID")
            if ui.send(bot_token, chat_id, telegram_report):
                ui.send_document(bot_token, chat_id, excel_file,
                                 f"📊 Weekend backtest workbook · {datetime.now().strftime('%d %b %Y')}")
                print("✅ Telegram report sent")
        except Exception as e:
            print(f"⚠️ Telegram send failed: {e}")

    # Upload to Google Drive
    if upload_drive:
        try:
            from src.scanners.generate_weekly_audit import upload_to_google_drive
            upload_to_google_drive(excel_file)
        except Exception as e:
            print(f"⚠️ Google Drive upload failed: {e}")

    print(f"\n{'='*80}")
    print("✅ WEEKEND BACKTEST COMPLETE")
    print(f"{'='*80}")

    return {
        "period": f"{trading_days[0].strftime('%d-%b')} to {trading_days[-1].strftime('%d-%b-%Y')}",
        "intraday_trades": len(all_intraday_trades),
        "btst_trades": len(all_btst_trades),
        "total_trades": len(all_trades),
        "net_pnl": sum(t["pnl"] for t in all_trades),
        "excel_file": excel_file,
        "threshold_analysis": threshold_results,
    }


def main():
    parser = argparse.ArgumentParser(description="Weekend Backtest Engine")
    parser.add_argument("--days", type=int, default=5, help="Number of trading days to backtest (default: 5)")
    parser.add_argument("--test-thresholds", action="store_true", help="Run threshold sensitivity analysis")
    parser.add_argument("--no-telegram", action="store_true", help="Skip Telegram notification")
    parser.add_argument("--no-drive", action="store_true", help="Skip Google Drive upload")
    args = parser.parse_args()

    result = run_weekend_backtest(
        days_back=args.days,
        test_thresholds_flag=args.test_thresholds,
        send_telegram=not args.no_telegram,
        upload_drive=not args.no_drive,
    )

    if "error" in result:
        print(f"❌ Backtest failed: {result['error']}")
        sys.exit(1)

    print(f"\n📊 Summary: {result['total_trades']} trades | P&L: ₹{result['net_pnl']:,.0f}")
    print(f"📁 Report: {result['excel_file']}")


if __name__ == "__main__":
    main()