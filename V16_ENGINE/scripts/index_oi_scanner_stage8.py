import argparse
import json
import os
import time
import traceback
from pathlib import Path
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
from kiteconnect import KiteConnect
from entry_confirmation import EntryConfirmation, print_entry_confirmation


# ============================================================
# CONFIGURATION
# ============================================================

def load_legacy_credentials():
    """Load Kite credentials from environment, legacy files, or the consolidated .credentials.json file."""
    base = Path(__file__).resolve().parent.parent
    creds = {}
    creds_file = base / ".credentials.json"

    try:
        if creds_file.exists():
            with creds_file.open("r", encoding="utf-8") as fh:
                parsed = json.load(fh)
                if isinstance(parsed, dict):
                    creds = parsed
    except Exception:
        creds = {}

    api_key = os.getenv("KITE_API_KEY") or creds.get("zerodha", {}).get("api_key")
    access_token = None

    candidates = (base, *base.parents)
    shared_root = next(
        (candidate for candidate in candidates
         if (candidate / ".kite_access_token").exists()),
        next((candidate for candidate in candidates
              if (candidate / ".kite_api_key").exists()), base.parent),
    )
    api_key_file = shared_root / ".kite_api_key"
    shared_token_file = shared_root / ".kite_access_token"
    token_file = base / ".kite_access_token"

    if not api_key and api_key_file.exists():
        api_key = api_key_file.read_text(encoding="utf-8").strip()

    for candidate in (shared_token_file, token_file):
        if not access_token and candidate.exists():
            access_token = candidate.read_text(encoding="utf-8").strip()

    access_token = access_token or os.getenv("KITE_ACCESS_TOKEN")

    return api_key, access_token


API_KEY, ACCESS_TOKEN = load_legacy_credentials()

SHARED_ROOT = next(
    (candidate for candidate in (Path(__file__).resolve().parent.parent,
                                 *Path(__file__).resolve().parent.parent.parents)
     if (candidate / ".kite_api_key").exists()),
    Path(__file__).resolve().parent.parent.parent,
)
API_KEY_FILE = SHARED_ROOT / ".kite_api_key"
TOKEN_FILE = SHARED_ROOT / ".kite_access_token"


# ============================================================
# DEFAULT SETTINGS
# ============================================================

DEFAULT_LTP_SYMBOLS = {
    "NIFTY": "NSE:NIFTY 50",
    "BANKNIFTY": "NSE:BANKNIFTY",
    "SENSEX": "BSE:SENSEX",
}

REFRESH_SECONDS = 30

STRIKE_STEP = 50

STRIKES_EACH_SIDE = 5

CANDLE_INTERVAL = "3minute"

IST = ZoneInfo("Asia/Kolkata")

# Option-chain data guard: PCR and OI structure are only trusted when the chain is
# complete and the Kite quotes are fresh. A rejected chain is treated exactly like
# "option chain unavailable" (Stage 8 bias NEUTRAL, so no new entry).
CHAIN_MIN_SIDE_FRACTION = float(os.getenv("CHAIN_MIN_SIDE_FRACTION", "0.8"))
CHAIN_MAX_QUOTE_AGE_SECONDS = float(os.getenv("CHAIN_MAX_QUOTE_AGE_SECONDS", "180"))

# One successful historical snapshot per instrument and completed-candle boundary.
_CANDLE_CACHE = {}


# ============================================================
# VALIDATE CREDENTIALS
# ============================================================

def validate_credentials():

    if not API_KEY:

        print("ERROR: KITE_API_KEY is not set.")

        raise SystemExit(1)

    if not ACCESS_TOKEN:

        print("ERROR: KITE_ACCESS_TOKEN is not set.")

        raise SystemExit(1)


# ============================================================
# ACTIVITY CLASSIFICATION
# ============================================================

def classify_activity(
    old_ltp,
    new_ltp,
    old_oi,
    new_oi
):

    if old_ltp is None or old_oi is None:

        return "BASELINE"

    price_change = new_ltp - old_ltp

    oi_change = new_oi - old_oi

    if oi_change > 0 and price_change > 0:

        return "LONG BUILDUP"

    if oi_change > 0 and price_change < 0:

        return "SHORT BUILDUP"

    if oi_change < 0 and price_change > 0:

        return "SHORT COVERING"

    if oi_change < 0 and price_change < 0:

        return "LONG UNWINDING"

    return "NO CLEAR CHANGE"


# ============================================================
# BUILD OPTION SYMBOLS
# ============================================================

def build_symbol_list(chain):

    return [
        f"NFO:{symbol}"
        for symbol in chain["tradingsymbol"]
    ]


# ============================================================
# UNDERLYING SYMBOL
# ============================================================

def build_ltp_candidates(
    underlying_name,
    ltp_symbol=None
):

    candidates = []

    if ltp_symbol:

        candidates.append(
            ltp_symbol
        )

    default_symbol = DEFAULT_LTP_SYMBOLS.get(
        underlying_name.upper()
    )

    if default_symbol:

        candidates.append(
            default_symbol
        )

    normalized_name = (
        underlying_name.strip().upper()
    )

    candidates.extend([
        f"NSE:{normalized_name}",
        f"NFO:{normalized_name}",
        normalized_name,
    ])

    if normalized_name == "NIFTY":

        candidates.append(
            "NSE:NIFTY 50"
        )

    # Remove duplicates
    result = []

    for symbol in candidates:

        if symbol and symbol not in result:

            result.append(symbol)

    return result


# ============================================================
# GET FUTURE UNDERLYING
# ============================================================

def get_future_underlying_symbol(
    kite,
    underlying_name,
    instruments=None,
):

    if instruments is None:
        instruments = kite.instruments("NFO")

    candidates = [
        inst
        for inst in instruments
        if (
            inst["name"] == underlying_name
            and
            inst["instrument_type"] == "FUT"
        )
    ]

    if not candidates:

        return None

    for inst in candidates:

        inst["expiry_date"] = (
            pd.to_datetime(
                inst["expiry"]
            ).date()
        )

    today = datetime.now(IST).date()

    future_expiries = sorted(
        inst["expiry_date"]
        for inst in candidates
        if inst["expiry_date"] >= today
    )

    if not future_expiries:

        return None

    nearest_expiry = future_expiries[0]

    future_symbols = [
        inst["tradingsymbol"]
        for inst in candidates
        if inst["expiry_date"] == nearest_expiry
    ]

    return (
        future_symbols[0]
        if future_symbols
        else None
    )


# ============================================================
# GET NSE INDEX TOKEN FOR HISTORICAL CANDLES
# ============================================================

def get_index_historical_token(
    kite,
    underlying_name
):

    if underlying_name.upper() == "NIFTY":

        quote = kite.quote(
            ["NSE:NIFTY 50"]
        )

        data = quote.get(
            "NSE:NIFTY 50"
        )

        if data and data.get("instrument_token"):

            return data["instrument_token"]

    raise ValueError(
        f"Unable to get historical instrument token "
        f"for {underlying_name}"
    )


# ============================================================
# GET NEAREST FUTURE TOKEN FOR VWAP + VOLUME
# ============================================================

def get_future_historical_token(
    kite,
    underlying_name,
    instruments=None,
):

    future_symbol = (
        get_future_underlying_symbol(
            kite,
            underlying_name,
            instruments=instruments,
        )
    )

    if not future_symbol:

        raise ValueError(
            f"No NIFTY future found for "
            f"{underlying_name}"
        )

    future_key = (
        f"NFO:{future_symbol}"
    )

    quote = kite.quote(
        [future_key]
    )

    data = quote.get(
        future_key
    )

    if data and data.get("instrument_token"):

        return (
            data["instrument_token"],
            future_symbol,
            data.get("last_price")
        )

    if instruments is None:
        instruments = kite.instruments("NFO")

    for inst in instruments:

        if (
            inst.get("name") == underlying_name
            and
            inst.get("tradingsymbol") == future_symbol
            and
            inst.get("instrument_type") == "FUT"
        ):

            token = inst.get("instrument_token")

            if token:

                return (
                    token,
                    future_symbol,
                    None
                )

    raise ValueError(
        f"Unable to get future token for "
        f"{underlying_name}"
    )


# ============================================================
# GET UNDERLYING PRICE + TOKEN
# ============================================================

def get_underlying_data(
    kite,
    ltp_symbol,
    underlying_name,
    future_symbol=None,
):

    candidates = build_ltp_candidates(
        underlying_name,
        ltp_symbol
    )

    response = kite.ltp(candidates)

    for symbol in candidates:

        data = response.get(symbol)

        if (
            isinstance(data, dict)
            and
            "last_price" in data
        ):

            return (
                data["last_price"],
                symbol,
                data.get("instrument_token")
            )

    # Try any returned symbol
    for symbol, data in response.items():

        if (
            isinstance(data, dict)
            and
            "last_price" in data
        ):

            return (
                data["last_price"],
                symbol,
                data.get("instrument_token")
            )

    # Try nearest future
    if future_symbol is None:
        future_symbol = (
            get_future_underlying_symbol(
                kite,
                underlying_name
            )
        )

    if future_symbol:

        future_key = (
            f"NFO:{future_symbol}"
        )

        response = kite.ltp(
            [future_key]
        )

        data = response.get(
            future_key
        )

        if (
            isinstance(data, dict)
            and
            "last_price" in data
        ):

            return (
                data["last_price"],
                future_key,
                data.get("instrument_token")
            )

    available = ", ".join(
        sorted(response.keys())
    )

    raise ValueError(
        f"No LTP data found for "
        f"{underlying_name}. "
        f"Tried: {candidates}. "
        f"Received: {available}"
    )


# ============================================================
# GET 3-MINUTE CANDLES
# ============================================================

def get_3minute_candles(
    kite,
    instrument_token,
    interval=None
):
    interval = interval or CANDLE_INTERVAL

    if not instrument_token:

        return pd.DataFrame()

    now = datetime.now(IST)

    session_start = datetime(
        now.year,
        now.month,
        now.day,
        9,
        15,
        0,
        tzinfo=IST
    )

    if now <= session_start:
        return pd.DataFrame()

    from_time = session_start - timedelta(days=5)

    interval_minutes = int(interval.replace("minute", ""))
    elapsed_minutes = int((now - session_start).total_seconds() // 60)
    boundary = session_start + timedelta(
        minutes=(elapsed_minutes // interval_minutes) * interval_minutes
    )
    cache_key = (instrument_token, interval)
    cached = _CANDLE_CACHE.get(cache_key)
    if cached is not None and cached[0] == boundary:
        return cached[1].copy(deep=True)

    # Retry rate limits only; authentication and other errors remain visible.
    # Never return a previous-boundary cache after a failed refresh.
    for attempt in range(3):
        try:
            candles = kite.historical_data(
                instrument_token,
                from_time.strftime("%Y-%m-%d %H:%M:%S"),
                now.strftime("%Y-%m-%d %H:%M:%S"),
                interval,
            )
            break
        except Exception as exc:
            rate_limited = (getattr(exc, "code", None) == 429
                            or "too many requests" in str(exc).lower())
            if not rate_limited or attempt == 2:
                raise
            time.sleep(2 ** attempt)

    if not candles:

        return pd.DataFrame()

    df = pd.DataFrame(candles)

    # Kite historical_data normally returns:
    # date, open, high, low, close, volume

    if len(df.columns) >= 6:

        df = df.iloc[:, :6]

        df.columns = [
            "date",
            "open",
            "high",
            "low",
            "close",
            "volume"
        ]

    df["date"] = pd.to_datetime(
        df["date"],
        errors="coerce"
    )

    # Zerodha candle timestamps may be naive or timezone-aware.
    # Normalize both forms to timezone-aware IST before comparisons.
    if getattr(df["date"].dt, "tz", None) is None:
        df["date"] = df["date"].dt.tz_localize(
            IST,
            ambiguous="NaT",
            nonexistent="NaT"
        )
    else:
        df["date"] = df["date"].dt.tz_convert(IST)

    for column in [
        "open",
        "high",
        "low",
        "close",
        "volume"
    ]:

        df[column] = pd.to_numeric(
            df[column],
            errors="coerce"
        )

    df = df.dropna(
        subset=[
            "open",
            "high",
            "low",
            "close"
        ]
    )

    if df.empty:

        return df

    interval_minutes = 3

    if interval.endswith("minute"):
        interval_minutes = int(
            interval.replace("minute", "")
        )

    # Use the request boundary, so a candle that closes during the request
    # cannot be accepted with a partially captured volume.
    df = df[df["date"] + pd.Timedelta(minutes=interval_minutes) <= boundary].copy()
    if df.empty:
        return df
    expected_start = boundary - timedelta(minutes=interval_minutes)
    if boundary > session_start and df["date"].iloc[-1] < expected_start - timedelta(seconds=60):
        raise RuntimeError("STALE_CANDLE_DATA: latest completed candle is missing")
    # Before today's first close, retain EMA history but do not cache it.
    if boundary > session_start:
        _CANDLE_CACHE[cache_key] = (boundary, df.copy(deep=True))
    return df


# ============================================================
# CALCULATE VWAP
# ============================================================

def calculate_vwap(df):

    if df.empty:

        return None

    # Typical price
    typical_price = (
        df["high"]
        + df["low"]
        + df["close"]
    ) / 3

    volume = df["volume"].fillna(0)

    cumulative_volume = (
        volume.cumsum()
    )

    cumulative_pv = (
        typical_price * volume
    ).cumsum()

    if cumulative_volume.iloc[-1] <= 0:

        return None

    vwap = (
        cumulative_pv
        / cumulative_volume
    )

    return float(
        vwap.iloc[-1]
    )


# ============================================================
# CALCULATE EMA
# ============================================================

def calculate_ema(
    df,
    period
):

    if len(df) < period:

        return None

    ema = (
        df["close"]
        .ewm(
            span=period,
            adjust=False
        )
        .mean()
    )

    return float(
        ema.iloc[-1]
    )


# ============================================================
# TECHNICAL ANALYSIS
# ============================================================

def calculate_technical_analysis(
    df,
    current_price
):

    result = {
        "vwap": None,
        "ema9": None,
        "ema20": None,
        "volume": 0,
        "average_volume": 0,
        "volume_ratio": 0,
        "technical_bias": "NEUTRAL",
        "vwap_status": "UNKNOWN",
        "ema_status": "UNKNOWN",
        "volume_status": "UNKNOWN",
        "rejection_status": "NONE",
        "is_climax": False,
    }

    if df.empty:

        return result

    now = datetime.now(IST)
    session_start = datetime(
        now.year,
        now.month,
        now.day,
        9,
        15,
        0,
        tzinfo=IST
    )

    today_df = (
        df[df["date"] >= session_start]
        if "date" in df.columns
        else df
    )

    vwap = (
        calculate_vwap(today_df)
        if not today_df.empty
        else None
    )

    ema9 = calculate_ema(
        df,
        9
    )

    ema20 = calculate_ema(
        df,
        20
    )

    current_volume = float(
        df["volume"].iloc[-1]
    )

    # Use previous 20 completed candles
    volume_window = df["volume"].iloc[-21:-1]

    if len(volume_window) > 0:

        average_volume = float(
            volume_window.mean()
        )

    else:

        average_volume = 0

    if average_volume > 0:

        volume_ratio = (
            current_volume
            / average_volume
        )

    else:

        volume_ratio = 0

    result["vwap"] = vwap
    result["ema9"] = ema9
    result["ema20"] = ema20
    result["volume"] = current_volume
    result["average_volume"] = average_volume
    result["volume_ratio"] = volume_ratio

    # --------------------------------------------------------
    # VWAP
    # --------------------------------------------------------

    if vwap is not None:

        if current_price > vwap:

            result["vwap_status"] = "ABOVE"

        elif current_price < vwap:

            result["vwap_status"] = "BELOW"

        else:

            result["vwap_status"] = "AT VWAP"

    # --------------------------------------------------------
    # EMA
    # --------------------------------------------------------

    if (
        ema9 is not None
        and
        ema20 is not None
    ):

        if ema9 > ema20:

            result["ema_status"] = "BULLISH"

        elif ema9 < ema20:

            result["ema_status"] = "BEARISH"

        else:

            result["ema_status"] = "FLAT"

    # --------------------------------------------------------
    # Candlestick Rejection / Trap Detection & 2-Candle Pattern Confirmation
    # --------------------------------------------------------
    rejection_status = "NONE"
    pattern_status = "NONE"
    if not df.empty and len(df) > 0:
        last_candle = df.iloc[-1]
        c_open = float(last_candle.get("open", current_price))
        c_high = float(last_candle.get("high", current_price))
        c_low = float(last_candle.get("low", current_price))
        c_close = float(last_candle.get("close", current_price))
        c_range = c_high - c_low
        if c_range > 0:
            upper_wick = c_high - max(c_open, c_close)
            lower_wick = min(c_open, c_close) - c_low
            upper_wick_ratio = upper_wick / c_range
            lower_wick_ratio = lower_wick / c_range
            # Top wick rejection >= 50% or red candle with upper wick >= 40% = Bearish / top rejection
            if upper_wick_ratio >= 0.50 or (c_close < c_open and upper_wick_ratio >= 0.40):
                rejection_status = "BEARISH_REJECTION"
            # Bottom wick rejection >= 50% or green candle with lower wick >= 40% = Bullish / bottom rejection
            elif lower_wick_ratio >= 0.50 or (c_close > c_open and lower_wick_ratio >= 0.40):
                rejection_status = "BULLISH_REJECTION"

        # 2-Candle Price Action Sequence Confirmation
        if len(df) >= 2:
            prev_candle = df.iloc[-2]
            p_open = float(prev_candle.get("open", current_price))
            p_high = float(prev_candle.get("high", current_price))
            p_low = float(prev_candle.get("low", current_price))
            p_close = float(prev_candle.get("close", current_price))
            p_range = p_high - p_low

            if p_range > 0:
                p_upper_wick = p_high - max(p_open, p_close)
                p_lower_wick = min(p_open, p_close) - p_low
                is_prev_hammer = (p_lower_wick / p_range >= 0.40) and (p_upper_wick / p_range <= 0.25)
                is_prev_shooting_star = (p_upper_wick / p_range >= 0.40) and (p_lower_wick / p_range <= 0.25)
                is_curr_green = c_close > c_open
                is_curr_red = c_close < c_open

                # --- Specific Candlestick Patterns & Traps (Evaluated with strict priority) ---
                # 1. Bullish Engulfing: C1 was red, C2 open <= C1 close and C2 close >= C1 open and green
                if (p_close < p_open) and is_curr_green and (c_close >= p_open) and (c_open <= p_close):
                    pattern_status = "BULLISH_ENGULFING_CONFIRMED"
                # 2. Bearish Engulfing: C1 was green, C2 open >= p_close and C2 close <= p_open and red
                elif (p_close > p_open) and is_curr_red and (c_close <= p_open) and (c_open >= p_close):
                    pattern_status = "BEARISH_ENGULFING_CONFIRMED"
                # 3. Hammer Reversal Confirmed: C1 was hammer, C2 breaks C1 high and closes green
                elif is_prev_hammer and (c_close > p_high or (c_close > p_close and is_curr_green)):
                    pattern_status = "HAMMER_CONFIRMED"
                # 4. Shooting Star Reversal Confirmed: C1 was shooting star, C2 breaks C1 low and closes red
                elif is_prev_shooting_star and (c_close < p_low or (c_close < p_close and is_curr_red)):
                    pattern_status = "SHOOTING_STAR_CONFIRMED"
                # 5. Bear Trap: C1 was red (attempted breakdown), but C2 strongly rallies above C1 high
                elif (p_close < p_open) and (c_close > p_high) and is_curr_green:
                    rejection_status = "BULLISH_REJECTION"
                    pattern_status = "BEAR_TRAP_CONFIRMED"
                # 6. Bull Trap: C1 was green (attempted breakout), but C2 strongly collapses below C1 low
                elif (p_close > p_open) and (c_close < p_low) and is_curr_red:
                    rejection_status = "BEARISH_REJECTION"
                    pattern_status = "BULL_TRAP_CONFIRMED"
                # 7. Generic Bullish Breakout Follow-through
                elif c_close > p_high and is_curr_green and c_low >= p_low:
                    pattern_status = "BULLISH_CONFIRMED"
                # 8. Generic Bearish Breakdown Follow-through
                elif c_close < p_low and is_curr_red and c_high <= p_high:
                    pattern_status = "BEARISH_CONFIRMED"

    result["rejection_status"] = rejection_status
    result["pattern_status"] = pattern_status

    # --------------------------------------------------------
    # Volume & Climax Detection
    # --------------------------------------------------------
    is_climax = False
    if average_volume > 0:
        if volume_ratio >= 4.5:
            result["volume_status"] = "CLIMAX"
            is_climax = True
        elif volume_ratio >= 1.20:
            result["volume_status"] = "HIGH"
        elif volume_ratio >= 0.80:
            result["volume_status"] = "NORMAL"
        else:
            result["volume_status"] = "LOW"

    result["is_climax"] = is_climax

    # --------------------------------------------------------
    # Technical bias
    # --------------------------------------------------------
    bullish_points = 0
    bearish_points = 0

    if (
        result["vwap_status"]
        == "ABOVE"
    ):
        bullish_points += 1
    elif (
        result["vwap_status"]
        == "BELOW"
    ):
        bearish_points += 1

    if (
        result["ema_status"]
        == "BULLISH"
    ):
        bullish_points += 1
    elif (
        result["ema_status"]
        == "BEARISH"
    ):
        bearish_points += 1
    elif result["ema_status"] == "UNKNOWN" and result["vwap_status"] != "UNKNOWN":
        # Morning VWAP proxy (09:15-10:15 AM) when EMA20 has fewer than 20 candles:
        if result["vwap_status"] == "BELOW":
            bearish_points += 1
        elif result["vwap_status"] == "ABOVE":
            bullish_points += 1

    if is_climax:
        result["technical_bias"] = "CAUTION_CLIMAX_EXHAUSTION"
    elif pattern_status == "BULL_TRAP_CONFIRMED":
        result["technical_bias"] = "CAUTION_BULL_TRAP"
    elif pattern_status == "BEAR_TRAP_CONFIRMED":
        result["technical_bias"] = "CAUTION_BEAR_TRAP"
    elif pattern_status in ("BEARISH_CONFIRMED", "BEARISH_ENGULFING_CONFIRMED", "SHOOTING_STAR_CONFIRMED"):
        if bullish_points >= 2:
            result["technical_bias"] = "CAUTION_UNCONFIRMED_REVERSAL"
        else:
            result["technical_bias"] = "BEARISH"
    elif pattern_status in ("BULLISH_CONFIRMED", "BULLISH_ENGULFING_CONFIRMED", "HAMMER_CONFIRMED"):
        if bearish_points >= 2:
            result["technical_bias"] = "CAUTION_UNCONFIRMED_REVERSAL"
        else:
            result["technical_bias"] = "BULLISH"
    elif rejection_status == "BEARISH_REJECTION":
        result["technical_bias"] = "CAUTION_BULL_TRAP"
    elif rejection_status == "BULLISH_REJECTION":
        result["technical_bias"] = "CAUTION_BEAR_TRAP"
    elif bullish_points >= 2:
        result["technical_bias"] = "BULLISH"
    elif bearish_points >= 2:
        result["technical_bias"] = "BEARISH"
    else:
        result["technical_bias"] = "NEUTRAL"

    return result


def calculate_option_structure(
    call_oi_change,
    put_oi_change,
    pcr,
):

    score = 0
    reasons = []

    if put_oi_change > 0 and call_oi_change < 0:

        score += 2
        reasons.append("put build / call unwind")

    elif call_oi_change > 0 and put_oi_change < 0:

        score -= 2
        reasons.append("call build / put unwind")

    elif call_oi_change < 0 and put_oi_change < 0:

        if abs(call_oi_change) > abs(put_oi_change):

            score += 1
            reasons.append("call unwind stronger than put unwind")

        elif abs(put_oi_change) > abs(call_oi_change):

            score -= 1
            reasons.append("put unwind stronger than call unwind")

        else:

            reasons.append("both sides unwinding")

    elif call_oi_change > 0 and put_oi_change > 0:

        if abs(call_oi_change) > abs(put_oi_change) * 1.2:

            score -= 1
            reasons.append("call buildup stronger than put buildup")

        elif abs(put_oi_change) > abs(call_oi_change) * 1.2:

            score += 1
            reasons.append("put buildup stronger than call buildup")

        else:

            reasons.append("both sides building, ambiguous")

    elif call_oi_change == 0 and put_oi_change != 0:

        if put_oi_change > 0:

            score += 1
            reasons.append("put build with flat call OI")

        else:

            score -= 1
            reasons.append("put unwind with flat call OI")

    elif put_oi_change == 0 and call_oi_change != 0:

        if call_oi_change > 0:

            score -= 1
            reasons.append("call build with flat put OI")

        else:

            score += 1
            reasons.append("call unwind with flat put OI")

    if pcr is not None and pcr < 0.90:

        reasons.append("low PCR")

    if score >= 1:

        bias = "BULLISH"

    elif score <= -1:

        bias = "BEARISH"

    else:

        bias = "NEUTRAL"

    return {
        "bias": bias,
        "score": score,
        "reasons": reasons,
    }


# ============================================================
# STAGE 8 - MARKET BIAS ENGINE
# ============================================================

def calculate_stage8_market_bias(
    technical,
    option_structure,
    pcr,
):
    bullish_points = 0
    bearish_points = 0
    reasons = []

    # --------------------------------------------------------
    # 1. TECHNICAL BIAS
    # --------------------------------------------------------

    technical_bias = technical["technical_bias"]
    is_caution = str(technical_bias).startswith("CAUTION_")

    if technical_bias == "BULLISH":

        bullish_points += 2
        reasons.append("technical bullish")

    elif technical_bias == "BEARISH":

        bearish_points += 2
        reasons.append("technical bearish")

    elif is_caution:

        reasons.append(f"technical caution ({technical_bias})")

    # --------------------------------------------------------
    # 2. OPTION STRUCTURE
    # --------------------------------------------------------

    option_score = option_structure["score"]

    if option_score >= 1:

        bullish_points += 1
        reasons.append("option structure bullish")

    elif option_score <= -1:

        bearish_points += 1
        reasons.append("option structure bearish")

    # --------------------------------------------------------
    # 3. PCR
    # --------------------------------------------------------

    if pcr is None:

        reasons.append("PCR unavailable")

    elif pcr > 1.10:

        bullish_points += 1
        reasons.append("PCR bullish")

    elif pcr < 0.90:

        bearish_points += 1
        reasons.append("PCR bearish")

    else:

        reasons.append("PCR neutral")

    # --------------------------------------------------------
    # 4. DETERMINE MARKET BIAS
    # --------------------------------------------------------

    if is_caution:

        market_bias = "NEUTRAL"

    elif bullish_points == 4:

        market_bias = "STRONG BULLISH"

    elif bearish_points == 4:

        market_bias = "STRONG BEARISH"

    elif bullish_points >= 2 and bullish_points > bearish_points:

        market_bias = "BULLISH"

    elif bearish_points >= 2 and bearish_points > bullish_points:

        market_bias = "BEARISH"

    else:

        market_bias = "NEUTRAL"

    # --------------------------------------------------------
    # 5. CONFIDENCE
    # --------------------------------------------------------

    difference = abs(
        bullish_points - bearish_points
    )

    if difference == 4:

        confidence = "HIGH"

    elif difference >= 2:

        confidence = "MEDIUM"

    else:

        confidence = "LOW"

    # --------------------------------------------------------
    # 6. VOLUME QUALITY
    # --------------------------------------------------------

    volume_status = technical["volume_status"]

    if volume_status == "HIGH":

        volume_confirmation = "CONFIRMED"

    elif volume_status == "NORMAL":

        volume_confirmation = "NORMAL"

    else:

        volume_confirmation = "WEAK"

    # --------------------------------------------------------
    # 7. FINAL QUALITY
    # --------------------------------------------------------

    if is_caution or market_bias == "NEUTRAL":

        signal_quality = "WAIT"

    elif market_bias == "STRONG BULLISH":

        if volume_confirmation == "CONFIRMED":

            signal_quality = "STRONG"

        else:

            signal_quality = "MODERATE"

    elif market_bias == "STRONG BEARISH":

        if volume_confirmation == "CONFIRMED":

            signal_quality = "STRONG"

        else:

            signal_quality = "MODERATE"

    elif market_bias in [
        "BULLISH",
        "BEARISH",
    ]:

        if volume_confirmation == "WEAK":

            signal_quality = "WEAK"

        else:

            signal_quality = "MODERATE"

    else:

        signal_quality = "WAIT"

    return {
        "market_bias": market_bias,
        "bullish_points": bullish_points,
        "bearish_points": bearish_points,
        "confidence": confidence,
        "volume_confirmation": volume_confirmation,
        "signal_quality": signal_quality,
        "reasons": reasons,
    }


# ============================================================
# OPTION SCANNER
# ============================================================

def option_chain_quality(df, now=None, strikes_each_side=STRIKES_EACH_SIDE,
                         min_side_fraction=CHAIN_MIN_SIDE_FRACTION,
                         max_age_seconds=CHAIN_MAX_QUOTE_AGE_SECONDS):
    """Return (ok, reason) for a get_option_data frame.

    Rejects a chain that is empty, missing too many CE or PE strikes, has no OI on a
    side, or whose newest quote timestamp is older than ``max_age_seconds`` while the
    market is open (09:15-15:30 IST).
    """
    if df is None or df.empty:
        return False, "no option quotes"
    expected = 2 * strikes_each_side + 1
    need = int(expected * min_side_fraction + 0.999)
    for side in ("CE", "PE"):
        rows = df[df["type"] == side]
        if len(rows) < need:
            return False, f"{side} quotes {len(rows)}/{expected} (need {need})"
        if float(rows["oi"].sum()) <= 0:
            return False, f"{side} open interest is zero"
    now = now or datetime.now(IST)
    now_naive = now.astimezone(IST).replace(tzinfo=None) if now.tzinfo else now
    market_open = (9, 15) <= (now_naive.hour, now_naive.minute) < (15, 30)
    if market_open and max_age_seconds > 0 and "quote_time" in df:
        times = pd.to_datetime(df["quote_time"], errors="coerce").dropna()
        if times.empty:
            return False, "quote timestamps missing"
        newest = times.max()
        if getattr(newest, "tzinfo", None) is not None:
            newest = newest.tz_convert(IST).tz_localize(None)
        age = (now_naive - newest.to_pydatetime()).total_seconds()
        if age > max_age_seconds:
            return False, f"quotes are {age:.0f}s old (limit {max_age_seconds:.0f}s)"
    return True, "ok"


def get_option_data(
    kite,
    options,
    nearest_expiry,
    atm_strike
):

    min_strike = (
        atm_strike
        - STRIKES_EACH_SIDE
        * STRIKE_STEP
    )

    max_strike = (
        atm_strike
        + STRIKES_EACH_SIDE
        * STRIKE_STEP
    )

    selected_strikes = list(
        range(
            min_strike,
            max_strike
            + STRIKE_STEP,
            STRIKE_STEP
        )
    )

    chain = options[
        (options["expiry"] == nearest_expiry)
        &
        (
            options["strike"]
            .isin(selected_strikes)
        )
    ].copy()

    if chain.empty:

        return pd.DataFrame()

    symbols = build_symbol_list(
        chain
    )

    quotes = kite.quote(
        symbols
    )

    rows = []

    for _, contract in chain.iterrows():

        trading_symbol = (
            contract["tradingsymbol"]
        )

        kite_symbol = (
            f"NFO:{trading_symbol}"
        )

        quote = quotes.get(
            kite_symbol
        )

        if not quote:

            continue

        option_type = (
            contract["instrument_type"]
        )

        strike = int(
            contract["strike"]
        )

        ltp = float(
            quote.get(
                "last_price",
                0
            )
        )

        oi = int(
            quote.get(
                "oi",
                0
            )
        )

        volume = int(
            quote.get(
                "volume",
                0
            )
        )

        rows.append(
            {
                "strike": strike,
                "type": option_type,
                "symbol": trading_symbol,
                "quote_time": quote.get("timestamp"),
                "ltp": ltp,
                "volume": volume,
                "oi": oi,
            }
        )

    return pd.DataFrame(
        rows
    )


# ============================================================
# MAIN SCANNER
# ============================================================

def scanner_loop(
    kite,
    underlying_name,
    ltp_symbol,
    refresh_seconds,
    max_cycles=0,
):

    # --------------------------------------------------------
    # Download NFO instruments
    # --------------------------------------------------------

    print(
        "Downloading NFO instruments..."
    )

    instruments = kite.instruments(
        "NFO"
    )

    instruments_df = pd.DataFrame(
        instruments
    )

    # --------------------------------------------------------
    # Options
    # --------------------------------------------------------

    options = instruments_df[
        (
            instruments_df["name"]
            == underlying_name
        )
        &
        (
            instruments_df[
                "instrument_type"
            ].isin(
                ["CE", "PE"]
            )
        )
    ].copy()

    if options.empty:

        print(
            f"No {underlying_name} "
            "options found."
        )

        raise SystemExit(1)

    options["expiry"] = (
        pd.to_datetime(
            options["expiry"]
        ).dt.date
    )

    # --------------------------------------------------------
    # Nearest expiry
    # --------------------------------------------------------

    today = datetime.now(IST).date()

    future_expiries = sorted(
        expiry
        for expiry in options[
            "expiry"
        ].unique()
        if expiry >= today
    )

    if not future_expiries:

        print(
            "No future expiry found."
        )

        raise SystemExit(1)

    nearest_expiry = (
        future_expiries[0]
    )

    # Static metadata is resolved once per scanner process. Live prices,
    # quotes, OI, and candles continue to refresh inside the cycle loop.
    spot_token = get_index_historical_token(
        kite,
        underlying_name
    )
    future_token, future_symbol, _ = get_future_historical_token(
        kite,
        underlying_name,
        instruments=instruments,
    )

    # --------------------------------------------------------
    # OI snapshot
    # --------------------------------------------------------

    previous_snapshot = {}
    entry_tracker = EntryConfirmation()

    # ========================================================
    # LOOP
    # ========================================================

    cycle = 0

    while True:

        if max_cycles and cycle >= max_cycles:

            print()
            print(
                f"Completed {cycle} cycle(s). Exiting."
            )

            return

        cycle += 1

        try:

            # ------------------------------------------------
            # UNDERLYING
            # ------------------------------------------------

            (
                index_price,
                used_symbol,
                instrument_token
            ) = get_underlying_data(
                kite,
                ltp_symbol,
                underlying_name,
                future_symbol=future_symbol,
            )

            # ------------------------------------------------
            # ATM
            # ------------------------------------------------

            atm_strike = int(
                (
                    index_price
                    + STRIKE_STEP / 2
                )
                // STRIKE_STEP
                * STRIKE_STEP
            )

            # ------------------------------------------------
            # OPTION DATA
            # ------------------------------------------------

            df = get_option_data(
                kite,
                options,
                nearest_expiry,
                atm_strike
            )

            chain_ok, chain_reason = option_chain_quality(df)
            if not chain_ok:
                print(
                    f"[{datetime.now(IST):%Y-%m-%d %H:%M:%S}] OPTION CHAIN REJECTED | "
                    f"{chain_reason} | PCR/OI not trusted this cycle; bias NEUTRAL"
                )
                df = pd.DataFrame()

            # ------------------------------------------------
            # OI CHANGE
            # ------------------------------------------------

            if not df.empty:

                oi_rows = []

                for _, row in df.iterrows():

                    symbol = row[
                        "symbol"
                    ]

                    old = (
                        previous_snapshot
                        .get(symbol)
                    )

                    if old:

                        old_ltp = old[
                            "ltp"
                        ]

                        old_oi = old[
                            "oi"
                        ]

                        price_change = (
                            row["ltp"]
                            - old_ltp
                        )

                        oi_change = (
                            row["oi"]
                            - old_oi
                        )

                        activity = (
                            classify_activity(
                                old_ltp,
                                row["ltp"],
                                old_oi,
                                row["oi"]
                            )
                        )

                    else:

                        price_change = 0
                        oi_change = 0
                        activity = (
                            "BASELINE"
                        )

                    previous_snapshot[
                        symbol
                    ] = {
                        "ltp": row[
                            "ltp"
                        ],
                        "oi": row[
                            "oi"
                        ],
                    }

                    row_copy = row.copy()

                    row_copy[
                        "price_change"
                    ] = price_change

                    row_copy[
                        "oi_change"
                    ] = oi_change

                    row_copy[
                        "activity"
                    ] = activity

                    oi_rows.append(
                        row_copy
                    )

                df = pd.DataFrame(
                    oi_rows
                )

            # ------------------------------------------------
            # TECHNICAL DATA
            # ------------------------------------------------

            future_key = f"NFO:{future_symbol}"
            future_quote = kite.ltp([future_key]).get(future_key, {})
            future_price = future_quote.get("last_price")

            spot_candles = (
                get_3minute_candles(
                    kite,
                    spot_token
                )
            )

            future_candles = (
                get_3minute_candles(
                    kite,
                    future_token
                )
            )

            spot_technical = (
                calculate_technical_analysis(
                    spot_candles,
                    index_price
                )
            )

            if future_price is not None:

                future_price_for_vwap = future_price

            elif not future_candles.empty:

                future_price_for_vwap = float(
                    future_candles["close"].iloc[-1]
                )

            else:

                future_price_for_vwap = None

            future_technical = (
                calculate_technical_analysis(
                    future_candles,
                    future_price_for_vwap
                )
            )

            technical = {
                "vwap": future_technical["vwap"],
                "ema9": spot_technical["ema9"],
                "ema20": spot_technical["ema20"],
                "volume": future_technical["volume"],
                "average_volume": future_technical["average_volume"],
                "volume_ratio": future_technical["volume_ratio"],
                "technical_bias": "NEUTRAL",
                "vwap_status": future_technical["vwap_status"],
                "ema_status": spot_technical["ema_status"],
                "volume_status": future_technical["volume_status"],
                "rejection_status": spot_technical.get("rejection_status", "NONE"),
                "pattern_status": spot_technical.get("pattern_status", "NONE"),
                "is_climax": future_technical.get("is_climax", False) or spot_technical.get("is_climax", False),
            }

            # Keep EMA trend as the primary trend signal while
            # using future VWAP/volume as confirmation data.
            bullish_points = 0
            bearish_points = 0

            if (
                technical["ema_status"]
                == "BULLISH"
            ):

                bullish_points += 2

            elif (
                technical["ema_status"]
                == "BEARISH"
            ):

                bearish_points += 2

            if (
                technical["vwap_status"]
                == "ABOVE"
            ):

                bullish_points += 1

            elif (
                technical["vwap_status"]
                == "BELOW"
            ):

                bearish_points += 1

            if (
                technical["volume_status"]
                == "HIGH"
            ):

                # High volume confirms the move,
                # but does not decide direction here.
                pass

            if technical.get("is_climax"):
                technical["technical_bias"] = "CAUTION_CLIMAX_EXHAUSTION"
            elif bullish_points >= 3:
                if technical.get("rejection_status") == "BEARISH_REJECTION" or technical.get("pattern_status") == "BULL_TRAP_CONFIRMED":
                    technical["technical_bias"] = "CAUTION_BULL_TRAP"
                elif technical.get("pattern_status") in ("BEARISH_CONFIRMED", "BEARISH_ENGULFING_CONFIRMED", "SHOOTING_STAR_CONFIRMED"):
                    technical["technical_bias"] = "CAUTION_UNCONFIRMED_REVERSAL"
                else:
                    technical["technical_bias"] = "BULLISH"
            elif bearish_points >= 3:
                if technical.get("rejection_status") == "BULLISH_REJECTION" or technical.get("pattern_status") == "BEAR_TRAP_CONFIRMED":
                    technical["technical_bias"] = "CAUTION_BEAR_TRAP"
                elif technical.get("pattern_status") in ("BULLISH_CONFIRMED", "BULLISH_ENGULFING_CONFIRMED", "HAMMER_CONFIRMED"):
                    technical["technical_bias"] = "CAUTION_UNCONFIRMED_REVERSAL"
                else:
                    technical["technical_bias"] = "BEARISH"
            else:
                technical["technical_bias"] = "NEUTRAL"

            # ------------------------------------------------
            # OPTION STRUCTURE
            # ------------------------------------------------

            if not df.empty:

                ce = df[
                    df["type"] == "CE"
                ]

                pe = df[
                    df["type"] == "PE"
                ]

                total_call_oi = (
                    ce["oi"].sum()
                )

                total_put_oi = (
                    pe["oi"].sum()
                )

                pcr = (
                    total_put_oi
                    / total_call_oi
                    if total_call_oi > 0
                    else 0
                )

                call_oi_change = (
                    ce["oi_change"].sum()
                )

                put_oi_change = (
                    pe["oi_change"].sum()
                )

                option_structure = (
                    calculate_option_structure(
                        call_oi_change,
                        put_oi_change,
                        pcr,
                    )
                )

                highest_call = (
                    ce.loc[
                        ce["oi"].idxmax()
                    ]
                    if not ce.empty
                    else None
                )

                highest_put = (
                    pe.loc[
                        pe["oi"].idxmax()
                    ]
                    if not pe.empty
                    else None
                )

                # ------------------------------------------------
                # STAGE 8 MARKET BIAS
                # ------------------------------------------------

                stage8 = (
                    calculate_stage8_market_bias(
                        technical=technical,
                        option_structure=option_structure,
                        pcr=pcr,
                    )
                )

            else:

                ce = pd.DataFrame()
                pe = pd.DataFrame()

                pcr = None

                call_oi_change = 0

                put_oi_change = 0

                option_structure = {
                    "bias": "NEUTRAL",
                    "score": 0,
                    "reasons": [],
                }

                stage8 = {
                    "market_bias": "NEUTRAL",
                    "bullish_points": 0,
                    "bearish_points": 0,
                    "confidence": "LOW",
                    "volume_confirmation": technical["volume_status"],
                    "signal_quality": "WAIT",
                    "reasons": [
                        "option chain unavailable"
                    ],
                }

                highest_call = None
                highest_put = None

            # ------------------------------------------------
            # CLEAR SCREEN
            # ------------------------------------------------

            try:
                if str(used_symbol).startswith(("NFO:", "BFO:")):
                    raise ValueError("Spot quote required for entry confirmation")
                entry_candles = get_3minute_candles(kite, spot_token, interval="5minute")
                entry_report = entry_tracker.update(entry_candles, df, index_price, nearest_expiry)
            except Exception as exc:
                entry_tracker.reset()
                entry_report = entry_tracker.update(None, None, index_price, nearest_expiry)
                entry_report["pending"][0] = f"Entry data unavailable: {type(exc).__name__}"

            print(
                "\033[2J\033[H"
            )

            # =================================================
            # HEADER
            # =================================================

            print(
                "=" * 125
            )

            print(
                "NIFTY STAGE 8 "
                "OI + TECHNICAL + MARKET BIAS SCANNER"
            )

            print(
                "=" * 125
            )

            print(
                f"INDEX       : "
                f"{index_price:.2f} "
                f"({used_symbol})"
            )

            if future_symbol:

                print(
                    f"FUTURE      : "
                    f"{future_price_for_vwap:.2f} "
                    f"({future_symbol})"
                )

            print(
                f"ATM         : "
                f"{atm_strike}"
            )

            print(
                f"EXPIRY      : "
                f"{nearest_expiry}"
            )

            print(
                f"Refresh     : "
                f"{refresh_seconds} sec"
            )

            print(
                "=" * 125
            )

            # =================================================
            # OPTION CHAIN
            # =================================================

            print(
                "OPTION OI / PRICE ACTION"
            )

            print(
                "-" * 125
            )

            print(
                f"{'TYPE':>5} "
                f"{'STRIKE':>8} "
                f"{'LTP':>10} "
                f"{'dLTP':>10} "
                f"{'OI':>14} "
                f"{'dOI':>14} "
                f"{'VOLUME':>14} "
                f"{'ACTIVITY'}"
            )

            print(
                "-" * 125
            )

            if not df.empty:

                for _, row in df.sort_values(
                    ["strike", "type"]
                ).iterrows():

                    print(
                        f"{row['type']:>5} "
                        f"{int(row['strike']):>8} "
                        f"{row['ltp']:>10.2f} "
                        f"{row['price_change']:>+10.2f} "
                        f"{int(row['oi']):>14,} "
                        f"{int(row['oi_change']):>+14,} "
                        f"{int(row['volume']):>14,} "
                        f"{row['activity']}"
                    )

            # =================================================
            # TECHNICAL ANALYSIS
            # =================================================

            print_entry_confirmation(entry_report)

            print()
            print(
                "=" * 90
            )

            print(
                "STAGE 7 DATA - NIFTY TECHNICAL ANALYSIS"
            )

            print(
                "=" * 90
            )

            if technical["vwap"] is not None:

                print(
                    f"VWAP               : "
                    f"{technical['vwap']:.2f}"
                )

            else:

                print(
                    "VWAP               : "
                    "NOT AVAILABLE"
                )

            if technical["ema9"] is not None:

                print(
                    f"EMA 9              : "
                    f"{technical['ema9']:.2f}"
                )

            else:

                print(
                    "EMA 9              : "
                    "NOT AVAILABLE"
                )

            if technical["ema20"] is not None:

                print(
                    f"EMA 20             : "
                    f"{technical['ema20']:.2f}"
                )

            else:

                print(
                    "EMA 20             : "
                    "NOT AVAILABLE"
                )

            print(
                f"FUTURE PRICE vs VWAP : "
                f"{technical['vwap_status']}"
            )

            print(
                f"EMA TREND          : "
                f"{technical['ema_status']}"
            )

            print(
                f"FUTURE VOLUME        : "
                f"{technical['volume']:,.0f}"
            )

            print(
                f"FUTURE AVG VOLUME    : "
                f"{technical['average_volume']:,.0f}"
            )

            print(
                f"VOLUME RATIO       : "
                f"{technical['volume_ratio']:.2f}x"
            )

            print(
                f"VOLUME STATUS      : "
                f"{technical['volume_status']}"
            )

            print(
                f"TECHNICAL BIAS     : "
                f"{technical['technical_bias']}"
            )

            print(
                f"PATTERN STATUS     : "
                f"{technical.get('pattern_status', 'NONE')}"
            )

            # Keep option bias informational for Stage 7.
            # It is not treated as a strong directional signal yet.

            # =================================================
            # OPTION STRUCTURE
            # =================================================

            print()
            print(
                "=" * 90
            )

            print(
                "OPTION STRUCTURE"
            )

            print(
                "=" * 90
            )

            if pcr is not None:
                print(
                    f"PCR                : "
                    f"{pcr:.2f}"
                )
            else:
                print(
                    "PCR                : "
                    "NOT AVAILABLE"
                )

            print(
                f"CALL OI CHANGE     : "
                f"{call_oi_change:+,}"
            )

            print(
                f"PUT OI CHANGE      : "
                f"{put_oi_change:+,}"
            )

            if highest_call is not None:

                print(
                    f"HIGHEST CALL OI    : "
                    f"{int(highest_call['strike'])}"
                )

            if highest_put is not None:

                print(
                    f"HIGHEST PUT OI     : "
                    f"{int(highest_put['strike'])}"
                )

            # =================================================
            # STAGE 8 - MARKET BIAS
            # =================================================

            print()
            print(
                "=" * 90
            )

            print(
                "STAGE 8 - MARKET BIAS"
            )

            print(
                "=" * 90
            )

            print(
                f"MARKET BIAS        : "
                f"{stage8['market_bias']}"
            )

            print(
                f"BULLISH POINTS     : "
                f"{stage8['bullish_points']}"
            )

            print(
                f"BEARISH POINTS     : "
                f"{stage8['bearish_points']}"
            )

            print(
                f"CONFIDENCE         : "
                f"{stage8['confidence']}"
            )

            print(
                f"VOLUME CONFIRMATION: "
                f"{stage8['volume_confirmation']}"
            )

            print(
                f"SIGNAL QUALITY     : "
                f"{stage8['signal_quality']}"
            )

            print()
            print(
                "REASONS:"
            )

            for reason in stage8["reasons"]:

                print(
                    f"  - {reason}"
                )

            report_payload = {
                "entry_confirmation": entry_report,
                "market_bias": str(stage8["market_bias"]),
                "confidence": str(stage8["confidence"]),
                "signal_quality": str(stage8["signal_quality"]),
                "bullish_points": int(stage8["bullish_points"]),
                "bearish_points": int(stage8["bearish_points"]),
                "pcr": float(pcr) if pcr is not None else None,
                "volume_ratio": float(technical["volume_ratio"]),
                "volume_status": str(technical["volume_status"]),
                "technical_bias": str(technical["technical_bias"]),
            }
            print(f"REPORT_JSON: {json.dumps(report_payload, separators=(',', ':'))}")

            print(
                "=" * 90
            )

            print()
            print(
                "STAGE 8 IS ANALYSIS ONLY."
            )
            print(
                "NO ORDERS ARE PLACED."
            )

            # ------------------------------------------------
            # WAIT
            # ------------------------------------------------

            time.sleep(
                refresh_seconds
            )

        except KeyboardInterrupt:

            print()

            print(
                "Scanner stopped."
            )

            return

        except Exception:

            entry_tracker.reset()
            print("ENTRY SIGNAL: WAIT | Pending: fresh scanner data after error")
            print()

            print(
                "Scanner error:"
            )

            traceback.print_exc()

            print(
                f"Retrying in "
                f"{refresh_seconds} seconds..."
            )

            time.sleep(
                refresh_seconds
            )


# ============================================================
# MAIN
# ============================================================

def main():

    parser = argparse.ArgumentParser(
        description=(
            "NIFTY Stage-8 "
            "OI + Technical + Market Bias Scanner"
        )
    )

    parser.add_argument(
        "--index-name",
        default="NIFTY"
    )

    parser.add_argument(
        "--ltp-symbol",
        default="NSE:NIFTY 50"
    )

    parser.add_argument(
        "--refresh-seconds",
        type=int,
        default=30
    )

    parser.add_argument(
        "--cycles",
        type=int,
        default=0,
        help="Number of refresh cycles to run before exiting (0 = indefinite)."
    )

    args = parser.parse_args()

    if args.refresh_seconds < 5:
        parser.error("--refresh-seconds must be >= 5")

    if args.cycles < 0:
        parser.error("--cycles must be >= 0")

    if args.index_name.upper() != "NIFTY":
        parser.error("This Stage 8 build is configured for NIFTY only")

    validate_credentials()

    kite = KiteConnect(
        api_key=API_KEY
    )

    kite.set_access_token(
        ACCESS_TOKEN
    )

    # --------------------------------------------------------
    # Verify login
    # --------------------------------------------------------

    try:

        profile = kite.profile()

        print(
            "=" * 110
        )

        print(
            "NIFTY STAGE 8 "
            "OI + TECHNICAL + MARKET BIAS SCANNER"
        )

        print(
            "=" * 110
        )

        print(
            "User ID :",
            profile["user_id"]
        )

        print(
            "Name    :",
            profile["user_name"]
        )

        print(
            "Status  : CONNECTED"
        )

        print(
            "=" * 110
        )

    except Exception as exc:
        print(
            "Authentication failed:"
        )

        print(exc)

        # Helpful diagnostics for common auth problems
        print()
        print(f"API_KEY present     : {'YES' if API_KEY else 'NO'}")
        source = 'env' if os.getenv('KITE_API_KEY') else 'file' if API_KEY_FILE.exists() else 'unknown'
        print(f"API_KEY source      : {source}")
        print(f"ACCESS_TOKEN present: {'YES' if ACCESS_TOKEN else 'NO'}")
        if ACCESS_TOKEN:
            at = ACCESS_TOKEN
            masked = (at[:6] + '...' + at[-4:]) if len(at) > 12 else ('*' * len(at))
            print(f"ACCESS_TOKEN (masked): {masked}")

        print()
        print("Suggested fix:")
        print("  1) Regenerate a fresh access token using the authentication helper:")
        print("       python kite_auth_flow.py")
        print("     Follow the interactive browser flow; the helper saves .kite_access_token.")
        print("  2) Alternatively set environment variables `KITE_API_KEY` and `KITE_ACCESS_TOKEN`.")
        print()
        raise SystemExit(1)

    # --------------------------------------------------------
    # Start scanner
    # --------------------------------------------------------

    scanner_loop(
        kite=kite,
        underlying_name=args.index_name,
        ltp_symbol=args.ltp_symbol,
        refresh_seconds=args.refresh_seconds,
        max_cycles=args.cycles,
    )


if __name__ == "__main__":

    main()
