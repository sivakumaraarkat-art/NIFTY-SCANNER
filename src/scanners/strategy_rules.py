"""Shared trading rules for the intraday options and BTST scanners.

Every rule the scanners, the trade monitor, the summaries and the backtest
need lives here, so live trading and the backtest can never drift apart.
All thresholds can be overridden with environment variables of the same name.
"""
from __future__ import annotations

import json
import math
import os
from datetime import date, datetime, time as time_type, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_time(name: str, default: str) -> time_type:
    raw = os.getenv(name, default)
    try:
        hh, mm = raw.split(":")
        return time_type(int(hh), int(mm))
    except (ValueError, AttributeError):
        hh, mm = default.split(":")
        return time_type(int(hh), int(mm))


# ──────────────────────────────────────────────────────────────
# 1. F&O OPTION CHARGES (Zerodha, buy then sell, per round trip)
#    Verify against https://zerodha.com/charges before relying on them.
# ──────────────────────────────────────────────────────────────
BROKERAGE_PER_ORDER = _env_float("OPT_BROKERAGE_PER_ORDER", 20.0)
STT_SELL_PCT = _env_float("OPT_STT_SELL_PCT", 0.15)          # % of sell premium (Budget 2026 rate)
NSE_TXN_PCT = _env_float("OPT_NSE_TXN_PCT", 0.03503)         # % of premium, both legs
BSE_TXN_PCT = _env_float("OPT_BSE_TXN_PCT", 0.0325)          # % of premium, both legs (SENSEX/BANKEX)
SEBI_PER_CRORE = _env_float("OPT_SEBI_PER_CRORE", 10.0)
STAMP_BUY_PCT = _env_float("OPT_STAMP_BUY_PCT", 0.003)       # % of buy premium
GST_PCT = _env_float("OPT_GST_PCT", 18.0)


def option_round_trip_charges(entry: float, exit_price: float, qty: int, exchange: str = "NFO") -> float:
    """Total charges in rupees for buying ``qty`` at ``entry`` and selling at ``exit_price``."""
    if qty <= 0 or entry <= 0:
        return 0.0
    buy_value = entry * qty
    sell_value = max(exit_price, 0.0) * qty
    turnover = buy_value + sell_value
    brokerage = BROKERAGE_PER_ORDER * (2 if sell_value > 0 else 1)
    txn_pct = BSE_TXN_PCT if exchange.upper() in {"BFO", "BSE"} else NSE_TXN_PCT
    exchange_fee = turnover * txn_pct / 100.0
    sebi = turnover * SEBI_PER_CRORE / 1e7
    stt = sell_value * STT_SELL_PCT / 100.0
    stamp = buy_value * STAMP_BUY_PCT / 100.0
    gst = (brokerage + exchange_fee + sebi) * GST_PCT / 100.0
    return round(brokerage + exchange_fee + sebi + stt + stamp + gst, 2)


def exchange_for_symbol(symbol: str) -> str:
    return "BFO" if str(symbol).upper().startswith(("SENSEX", "BANKEX")) else "NFO"


# ──────────────────────────────────────────────────────────────
# 2. CONVICTION SCORE (no automatic bonuses)
#    Every live candidate already passes the spread shield and is ATM,
#    so the old +4 "tight spread" and +3 "ATM delta" bonuses fired on
#    almost every trade and only inflated scores. Only a genuinely
#    tight book (<= 1%) now earns a small bonus.
# ──────────────────────────────────────────────────────────────
TIGHT_SPREAD_BONUS_PCT = _env_float("TIGHT_SPREAD_BONUS_PCT", 1.0)


def liquidity_score_adjustment(spread_pct: float, has_live_depth: bool) -> int:
    if not has_live_depth:
        return 0
    if spread_pct <= TIGHT_SPREAD_BONUS_PCT:
        return 2
    if spread_pct > 8.0:
        return -15
    return 0


def legacy_score_bonus(spread_pct: float, delta: float) -> int:
    """The bonus the old code added; used by the backtest to recover the raw score."""
    bonus = 0
    if spread_pct <= 2.5:
        bonus += 4
    if 0.44 <= abs(delta) <= 0.56:
        bonus += 3
    return bonus


# ──────────────────────────────────────────────────────────────
# 3. REALIZED VOLATILITY (annualised from intraday 5-minute bars)
# ──────────────────────────────────────────────────────────────
BARS_PER_SESSION_5MIN = 75          # 09:15-15:30
TRADING_DAYS_PER_YEAR = 252
# Backtest 19-Dec-2026: no traded underlying exceeded 50%, so this is a sanity guard only.
MAX_REALIZED_VOL_PCT = _env_float("MAX_REALIZED_VOL_PCT", 60.0)


def realized_vol_pct(candles: Iterable[dict]) -> Optional[float]:
    """Annualised realised volatility in % from 5-minute candles.

    Overnight gaps are excluded (returns are only taken within a session),
    so a gap does not masquerade as intraday noise.
    """
    rets: list[float] = []
    prev_close = None
    prev_day = None
    for c in candles:
        stamp = c.get("date")
        day = stamp.date() if hasattr(stamp, "date") else str(stamp)[:10]
        close = float(c.get("close") or 0)
        if close <= 0:
            continue
        if prev_close and prev_day == day:
            rets.append(math.log(close / prev_close))
        prev_close, prev_day = close, day
    if len(rets) < 50:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(BARS_PER_SESSION_5MIN * TRADING_DAYS_PER_YEAR) * 100.0


def is_realized_volatility_too_high(rv_pct: float, limit: float = MAX_REALIZED_VOL_PCT) -> bool:
    return rv_pct > limit


# ──────────────────────────────────────────────────────────────
# 4. TIME TO EXPIRY (fractional, so expiry-day greeks are honest)
# ──────────────────────────────────────────────────────────────
def days_to_expiry(expiry: date, now: Optional[datetime] = None) -> float:
    """Calendar days until 15:30 on expiry day, never below ~15 minutes."""
    now = now or datetime.now()
    expiry_close = datetime.combine(expiry, time_type(15, 30))
    if now.tzinfo is not None:
        now = now.replace(tzinfo=None)
    seconds = (expiry_close - now).total_seconds()
    return max(seconds / 86400.0, 15.0 / (60 * 24))


# ──────────────────────────────────────────────────────────────
# 5. INTRADAY ENTRY RULES
# ──────────────────────────────────────────────────────────────
# 5 years of real option prices, 25-Dec-2026 (docs/backtest_intraday_options_real_prices_20261225.md): scans after 11:00
# lost money, so only the 10:20 and 10:50 scans run. With a 4% stock move and the doubled T2 below: PF 0.90 -> 1.33.
# Old values: cutoff 13:00, min move 0, T2 2.35R / 24%.
INTRADAY_ENTRY_CUTOFF = _env_time("INTRADAY_ENTRY_CUTOFF", "11:00")
INTRADAY_MIN_MOVE_PCT = _env_float("INTRADAY_MIN_MOVE_PCT", 4.0)
INTRADAY_T2_R = _env_float("INTRADAY_T2_R", 4.70)
INTRADAY_T2_MIN_GAIN_PCT = _env_float("INTRADAY_T2_MIN_GAIN_PCT", 48.0)
# 1-year backtest 20-Dec-2026 (218 F&O stocks, Dec-2025..Dec-2026, modelled premiums; tuned on
# Dec-Jul, checked on Aug-Dec): skipping the 09:50 scan lifted held-out net Rs76k -> Rs181k.
INTRADAY_ENTRY_START = _env_time("INTRADAY_ENTRY_START", "10:00")
# Same test: exiting the whole position at T2 instead of T1 lifted held-out net Rs103k -> Rs181k
# and full-year net Rs187k -> Rs531k. "T1" restores the old exit.
INTRADAY_EXIT_TARGET = (os.getenv("INTRADAY_EXIT_TARGET", "T2") or "T2").strip().upper()
# Same test: CE movers must trade above the day's VWAP, PE movers below it (held-out Rs110k -> Rs181k).
INTRADAY_VWAP_CONFIRM = _env_bool("INTRADAY_VWAP_CONFIRM", True)
# Backtest 19-Dec-2026 (120 re-simulated trades): 90 min / +3% lifted net Rs23.5k -> Rs40.6k;
# 75 min was similar, 60 and 120 min were worse than no time stop.
TIME_STOP_MINUTES = int(_env_float("TIME_STOP_MINUTES", 90))
TIME_STOP_MIN_GAIN_PCT = _env_float("TIME_STOP_MIN_GAIN_PCT", 3.0)
# Backtest 19-Dec-2026: the 37 trades bought under Rs3.50 (mostly the big-lot Rs1.80 exception)
# won ~30% and lost Rs58k; Rs3.50-5 won 72%. One floor for every lot size.
INTRADAY_MIN_PREMIUM = _env_float("INTRADAY_MIN_PREMIUM", 3.50)


def intraday_entry_allowed(now_time: time_type, cutoff: time_type = INTRADAY_ENTRY_CUTOFF,
                           start: time_type = INTRADAY_ENTRY_START) -> bool:
    return start <= now_time < cutoff


def intraday_targets(entry: float, risk: float) -> tuple[float, float]:
    """T1 (shown only): 1.35R, at least +14%. T2 (the exit): INTRADAY_T2_R, at least INTRADAY_T2_MIN_GAIN_PCT."""
    t1 = entry + max(risk * 1.35, entry * 0.14)
    t2 = entry + max(risk * INTRADAY_T2_R, entry * INTRADAY_T2_MIN_GAIN_PCT / 100.0)
    return round(t1, 2), round(t2, 2)


def intraday_move_ok(direction: str, ltp: float, prev_close: float, min_pct: Optional[float] = None) -> bool:
    """The stock must be up (BULLISH) or down (BEARISH) at least min_pct from yesterday's close. No price: not ok."""
    need = INTRADAY_MIN_MOVE_PCT if min_pct is None else min_pct
    if need <= 0:
        return True
    if not ltp or not prev_close or ltp <= 0 or prev_close <= 0:
        return False
    pct = (ltp - prev_close) / prev_close * 100.0
    return (pct if "BULL" in str(direction).upper() else -pct) >= need


def vwap_confirms(direction: str, ltp: float, vwap: float, enabled: Optional[bool] = None) -> bool:
    """BULLISH needs ltp above the session VWAP, BEARISH below. Missing VWAP passes."""
    if not (INTRADAY_VWAP_CONFIRM if enabled is None else enabled):
        return True
    if not vwap or vwap <= 0 or not ltp:
        return True
    return ltp > vwap if "BULL" in str(direction).upper() else ltp < vwap


def direction_allowed(opt_type: str, regime_str: str) -> bool:
    """PE (bearish) trades need a bearish NIFTY regime; CE trades are blocked only in a bearish one."""
    regime = (regime_str or "").upper()
    if str(opt_type).upper() == "PE":
        return "BEARISH" in regime
    return "BEARISH" not in regime


def time_stop_due(entry_time: datetime, bar_time: datetime, bar_close: float, entry_price: float,
                  minutes: int = TIME_STOP_MINUTES, min_gain_pct: float = TIME_STOP_MIN_GAIN_PCT) -> bool:
    """True once, at the first bar past the deadline, if the trade has not made ``min_gain_pct``."""
    if minutes <= 0 or entry_price <= 0:
        return False
    if bar_time < entry_time + timedelta(minutes=minutes):
        return False
    return (bar_close - entry_price) / entry_price * 100.0 < min_gain_pct


# ──────────────────────────────────────────────────────────────
# 6. BTST RULES
# ──────────────────────────────────────────────────────────────
# Backtest 19-Dec-2026: trades that gapped through the stop opened -23% on average, worst -41%.
BTST_GAP_LOSS_PCT = _env_float("BTST_GAP_LOSS_PCT", 40.0)       # overnight worst case, % of premium
# 2% (Rs10k on Rs5L): at 1% the 40% gap sizing skipped 26 of 27 trades in the 20-Dec-2026 backtest.
BTST_RISK_PCT_OF_ACCOUNT = _env_float("BTST_RISK_PCT_OF_ACCOUNT", 2.0)
BTST_INDEX_MIN_MOVE_PCT = _env_float("BTST_INDEX_MIN_MOVE_PCT", 0.4)
RESULTS_AVOID_DAYS = int(_env_float("RESULTS_AVOID_DAYS", 3))
# 10-year stress test 19-Dec-2026 (41 large caps, modelled premiums, gap sizing, sell at open):
# stock CE +Rs78.9L net, 59% wins; stock PE -Rs17.0L, 36% wins. Index BTST keeps both sides
# (it has its own NIFTY trend filter, index_btst_direction).
BTST_STOCK_PE_ALLOWED = _env_bool("BTST_STOCK_PE_ALLOWED", False)
# Same test: selling stock BTST at the 09:15 open netted Rs61.9L vs Rs43.0L for stop/target
# held to 11:00, and beat both 09:30 and 11:00 exits in 9 of 11 years. Index BTST keeps stop/target to 11:00.
BTST_STOCK_EXIT_AT_OPEN = _env_bool("BTST_STOCK_EXIT_AT_OPEN", True)


def btst_side_allowed(opt_type: str, is_index: bool, allow_stock_pe: Optional[bool] = None) -> bool:
    """Stock BTST is CE only unless BTST_STOCK_PE_ALLOWED; index BTST may be CE or PE."""
    if is_index:
        return True
    allow = BTST_STOCK_PE_ALLOWED if allow_stock_pe is None else allow_stock_pe
    return str(opt_type).upper() != "PE" or allow


def btst_lots(entry: float, lot_size: int, account_size: float, sl_risk: float,
              gap_loss_pct: float = BTST_GAP_LOSS_PCT, risk_pct: float = BTST_RISK_PCT_OF_ACCOUNT) -> int:
    """Lots sized on the larger of the stop distance and a realistic overnight gap loss.

    Returns 0 when even one lot would breach the risk budget: the trade is skipped.
    """
    if entry <= 0 or lot_size <= 0:
        return 0
    risk_per_unit = max(sl_risk, entry * gap_loss_pct / 100.0)
    budget = account_size * risk_pct / 100.0
    return int(budget // (risk_per_unit * lot_size))


def btst_targets(entry: float, sl: float) -> tuple[float, float]:
    """T1 >= 1.5R and T2 >= 2.5R from the FINAL stop, with 15% / 25% floors."""
    risk = max(entry - sl, 0.0)
    t1 = entry + max(risk * 1.5, entry * 0.15)
    t2 = entry + max(risk * 2.5, entry * 0.25)
    return round(t1, 2), round(t2, 2)


def index_btst_direction(nifty_pct: float, ltp: float, day_open: float,
                         min_move_pct: float = BTST_INDEX_MIN_MOVE_PCT) -> Optional[str]:
    """BULLISH/BEARISH only when NIFTY has a clear trend into the close; otherwise skip the index."""
    if nifty_pct >= min_move_pct and ltp >= day_open:
        return "BULLISH"
    if nifty_pct <= -min_move_pct and ltp <= day_open:
        return "BEARISH"
    return None


# ──────────────────────────────────────────────────────────────
# 7. RESULTS CALENDAR (NSE board meetings for financial results)
# ──────────────────────────────────────────────────────────────
_NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-board-meetings",
}


def fetch_results_meetings(from_day: date, to_day: date, timeout: int = 30) -> dict[str, list[str]]:
    """{SYMBOL: [YYYY-MM-DD, ...]} of board meetings that consider financial results."""
    import requests

    s = requests.Session()
    s.headers.update(_NSE_HEADERS)
    s.get("https://www.nseindia.com/companies-listing/corporate-filings-board-meetings", timeout=15)
    r = s.get(
        "https://www.nseindia.com/api/corporate-board-meetings",
        params={"index": "equities", "from_date": from_day.strftime("%d-%m-%Y"), "to_date": to_day.strftime("%d-%m-%Y")},
        timeout=timeout,
    )
    r.raise_for_status()
    out: dict[str, list[str]] = {}
    for row in r.json():
        text = f"{row.get('bm_purpose', '')} {row.get('bm_desc', '')}".lower()
        if "result" not in text:
            continue
        try:
            d = datetime.strptime(row["bm_date"], "%d-%b-%Y").date()
        except (KeyError, ValueError):
            continue
        out.setdefault(str(row.get("bm_symbol", "")).upper(), []).append(d.isoformat())
    return out


def load_results_calendar(today: date, cache_dir: Path, days_ahead: int = 7) -> Optional[dict[str, list[str]]]:
    """Cached once a day. None means NSE was unreachable (caller decides; we fail open)."""
    cache = cache_dir / f"nse_results_calendar_{today:%Y%m%d}.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    try:
        data = fetch_results_meetings(today - timedelta(days=1), today + timedelta(days=days_ahead))
    except Exception as exc:  # noqa: BLE001 - network/NSE failures must not crash a scan
        print(f"⚠️ Results calendar unavailable ({type(exc).__name__}); earnings filter skipped this scan.")
        return None
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass
    return data


def has_results_soon(symbol: str, today: date, calendar: Optional[dict[str, list[str]]],
                     days: int = RESULTS_AVOID_DAYS) -> bool:
    """True if results are due from today up to ``days`` calendar days ahead."""
    if not calendar:
        return False
    for iso in calendar.get(symbol.upper(), []):
        try:
            d = date.fromisoformat(iso)
        except ValueError:
            continue
        if 0 <= (d - today).days <= days:
            return True
    return False


def redact_secrets(text: Any) -> str:
    """Strip Telegram bot tokens from exception text before it is printed to a log."""
    import re

    return re.sub(r"bot\d{6,}:[A-Za-z0-9_-]{20,}", "bot<REDACTED>", str(text))


# ──────────────────────────────────────────────────────────────
# Hero-Zero (expiry-day NIFTY / SENSEX options)
# ──────────────────────────────────────────────────────────────
# 1-year backtest 20-Dec-2026 (docs/backtest_hero_zero_1y_20261220.md): on NIFTY the -50% stop closed
# 38 of 73 trades and 34 of those still had value at the 15:00-15:30 settlement average. With no stop
# (sell at 2x or hold to expiry) the year went +Rs14.7k -> +Rs49.6k and the max drawdown -Rs20.8k ->
# -Rs12.5k, better in both halves and at every IV level tested. SENSEX keeps its stop (no gain there).
# Without a stop the loss on a trade can be the whole premium paid.
HERO_ZERO_NO_STOP_INDICES = frozenset(
    s.strip().upper() for s in os.getenv("HERO_ZERO_NO_STOP_INDICES", "NIFTY").split(",") if s.strip()
)


# NIFTY selling rule from 28-Dec-2026, on REAL option prices of 264 expiries (docs/backtest_hero_zero_btst_real_prices_20261225.md):
# "2x or expiry" lost money (PF 0.91). Scan at 14:30; a trade below its buy price at 15:00 is sold,
# everything else is sold at 15:20 (PF 1.25, not proven). The cron times must match these values.
HERO_ZERO_CHECK_AT, HERO_ZERO_SELL_AT = "15:00", "15:20"
# User's final choice 25-Dec-2026: 2 lots at 14:30 only, lose about Rs3,000 a day at most. After the fill
# gtt_fill_sentinel.py places a stop/target GTT for these rupee amounts (tools/backtest_real_options/hz_final_3k.py). The clock sales stay.
# To add a 15:00 trade: put "15:00": {"lots": n, "stop_rs": x} here and enable its cron line.
HERO_ZERO_NIFTY_SLOTS = {"14:30": {"lots": 2, "stop_rs": 3000.0}}
HERO_ZERO_TARGET_RS = _env_float("HERO_ZERO_TARGET_RS", 20000)
# User's choice 29-Dec-2026: a second scan at 15:00 (cron, --no-gtt) sends an alert only. No buy order, no sell order, no GTT.
# The card tells the trader to close by 15:25, and the 15:50 summary grades it at that time.
HERO_ZERO_ALERT_PLAN = {"alert_only": True, "check_at": None, "sell_at": "15:25"}


def hero_zero_slot(scan_time) -> dict:
    """{"lots", "stop_rs"} of the NIFTY Hero-Zero scan running at scan_time."""
    late = scan_time.strftime("%H:%M") >= "14:55" and "15:00" in HERO_ZERO_NIFTY_SLOTS
    return HERO_ZERO_NIFTY_SLOTS["15:00" if late else "14:30"]


def hero_zero_exit_plan(scan_time) -> dict:
    """{"check_at": "15:00" or None, "sell_at": "15:20", "stop_rs", "target_rs"} for a NIFTY Hero-Zero buy ordered at scan_time."""
    return {"check_at": HERO_ZERO_CHECK_AT if scan_time.strftime("%H:%M") < "14:55" else None, "sell_at": HERO_ZERO_SELL_AT,
            "stop_rs": hero_zero_slot(scan_time)["stop_rs"], "target_rs": HERO_ZERO_TARGET_RS}


def hero_zero_exit_prices(plan: dict, buy_price: float, planned_qty: int) -> tuple:
    """(stop price or None, target price) on the 0.05 tick. None: the whole premium is within the limit, so no stop is needed."""
    stop = math.floor(round((buy_price - plan["stop_rs"] / planned_qty) / 0.05, 6)) * 0.05
    target = math.ceil(round((buy_price + plan["target_rs"] / planned_qty) / 0.05, 6)) * 0.05
    return (round(stop, 2) if stop >= 0.10 else None), round(target, 2)


def hero_zero_uses_stop(index: str) -> bool:
    """False for indices whose Hero-Zero trades run without a stop (sell at the target or hold to expiry)."""
    return str(index or "").upper() not in HERO_ZERO_NO_STOP_INDICES
