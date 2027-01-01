"""
options_data_provider.py
═════════════════════════════════════════════════════════════════
Live Market Data & Real Option Strike Resolution Provider for:
  1. Intraday Options Scanner (with 4-Layer Powerful SL)
  2. BTST Options Scanner (with 4-Layer Powerful SL)

Capabilities:
  • Connects to Zerodha Kite API safely using local/shared token credentials.
  • Resolves real ATM / liquid strikes from the live NFO, BFO & MCX instrument master.
  • Fetches live underlying Spot price & Option LTP in real time.
  • Calculates analytical Black-Scholes Greeks (Delta, Theta, Vega, IV).
  • Applies 4-Layer Powerful Stop Loss & Target calculations.
  • Accurately calculates Position Sizing based on real exchange Lot Sizes.
  • Provides realistic fallback simulation if Kite is offline/pre-market.
"""

from __future__ import annotations

import os
import sys
import time
import json
import math
import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

try:
    import pandas as pd
    import numpy as np
except ImportError:
    pd = None
    np = None

try:
    from kiteconnect import KiteConnect
except ImportError:
    KiteConnect = None

try:
    from src.scanners import strategy_rules as rules
except ImportError:
    import strategy_rules as rules  # type: ignore[no-redef]

_LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def now_ist() -> datetime.datetime:
    """Current IST wall-clock time as a naive datetime (immune to UTC server TZ)."""
    return datetime.datetime.now(IST).replace(tzinfo=None)

# Known Index Spot symbol mappings on Kite
INDEX_MAP = {
    "NIFTY": "NSE:NIFTY 50",
    "NIFTY 50": "NSE:NIFTY 50",
    "BANKNIFTY": "NSE:NIFTY BANK",
    "NIFTY BANK": "NSE:NIFTY BANK",
    "FINNIFTY": "NSE:NIFTY FIN SERVICE",
    "MIDCPNIFTY": "NSE:NIFTY MID SELECT",
    "SENSEX": "BSE:SENSEX",
    "BSE SENSEX": "BSE:SENSEX",
}

# Standard fallback lot sizes for major F&O and Commodity symbols if Master is unreachable
FALLBACK_LOT_SIZES = {
    "NIFTY": 65,
    "BANKNIFTY": 30,
    "SENSEX": 20,
    "FINNIFTY": 60,
    "MIDCPNIFTY": 120,
    "RELIANCE": 500,
    "TCS": 225,
    "HDFCBANK": 650,
    "INFY": 400,
    "ICICIBANK": 700,
    "SBIN": 750,
    "BHARTIARTL": 475,
    "ITC": 1600,
    "KOTAKBANK": 400,
    "LT": 175,
    "AXISBANK": 625,
    "BAJFINANCE": 750,
    "MARUTI": 50,
    "TATAMOTORS": 700,
    "SUNPHARMA": 350,
    "TITAN": 175,
    "BPCL": 1975,
    "VEDL": 1150,
    "TATASTEEL": 5500,
    "COALINDIA": 1050,
    "HINDALCO": 700,
    "JSWSTEEL": 675,
    "NTPC": 1500,
    "POWERGRID": 1900,
    "ONGC": 1925,
    "IOC": 4875,
    "WIPRO": 1500,
    "HCLTECH": 350,
    "TECHM": 300,
    "ADANIENT": 300,
    "ADANIPORTS": 400,
    "CRUDEOIL": 100,
}

# ─── P7: BE/BZ SERIES BLOCK ───
# Trade-to-trade (BE/BZ) series have no intraday exit - dangerous for BTST
# Only truly illiquid / known T2T symbols; active F&O stocks are checked dynamically via instrument master series
BE_BZ_SYMBOLS = {
    "GTLINFRA", "RPOWER",
}

def is_be_bz_series(symbol: str, nfo_instruments: List[dict]) -> bool:
    """Check if symbol is in BE/BZ (trade-to-trade) series via instrument master."""
    if symbol in BE_BZ_SYMBOLS:
        return True
    # Also check instrument master for series field
    fut = next((i for i in (nfo_instruments or [])
                if i.get("name", "").upper() == symbol.upper()
                and i.get("segment") == "NFO-FUT"), None)
    if fut:
        series = str(fut.get("series", "")).upper()
        if series in ["BE", "BZ", "SM", "ST"]:
            return True
    return False


# ─── P4: WEEKLY EXPIRY LOGIC FOR INDICES ───
# NIFTY weekly expiry: Tuesday (1); SENSEX weekly expiry: Thursday (3)
INDEX_WEEKLY_EXPIRY_WEEKDAY_MAP = {
    "NIFTY": 1,
    "NIFTY 50": 1,
    "SENSEX": 3,
    "BSE SENSEX": 3,
}

def pick_correct_expiry(
    sym_opts: List[dict], symbol: str, is_btst: bool, today: datetime.date,
    min_dte: int = 0,
) -> Optional[datetime.date]:
    """Pick correct expiry: prefer index weekly expiry (Tue for NIFTY, Thu for SENSEX) unless < min DTE."""
    if not sym_opts:
        return None

    expiries = sorted(set(i["expiry"] for i in sym_opts if i.get("expiry")))
    if not expiries:
        return None

    is_index = symbol in INDEX_MAP
    required_dte = max(min_dte, 1 if not is_btst else (1 if is_index else 2))

    if is_index:
        target_wd = INDEX_WEEKLY_EXPIRY_WEEKDAY_MAP.get(symbol.upper())
        if target_wd is not None:
            # Allow target weekday or prior day (holiday shift)
            weekly_exps = [e for e in expiries if e.weekday() in (target_wd, (target_wd - 1) % 7)]
            valid_weekly = [e for e in weekly_exps if (e - today).days >= required_dte]
            if valid_weekly:
                return valid_weekly[0]

    # Fallback: nearest expiry meeting min DTE
    valid_exps = [e for e in expiries if (e - today).days >= required_dte]
    return valid_exps[0] if valid_exps else None


# ─── P5: SECTOR CORRELATION MAP ───
# Used to limit exposure to correlated sectors
SECTOR_CORRELATION_GROUPS = {
    "LIFE_INSURANCE": ["HDFCLIFE", "ICICILIFE", "ICICIPRULI", "SBILIFE", "MFSL", "LICI", "ICICIGI", "STARHEALTH"],
    "BANK_PVT": ["HDFCBANK", "ICICIBANK", "AXISBANK", "KOTAKBANK", "INDUSINDBK", "BANDHANBNK", "FEDERALBNK", "IDFCFIRSTB", "RBLBANK", "CUB", "YESBANK", "AUBANK", "UJJIVANSFB"],
    "BANK_PSU": ["SBIN", "PNB", "BANKBARODA", "CANBK", "UNIONBANK", "BANKINDIA", "INDIANB"],
    "NBFC": ["BAJFINANCE", "BAJAJFINSV", "CHOLAFIN", "SHRIRAMFIN", "MUTHOOTFIN", "MANAPPURAM", "RECLTD", "PFC", "LTF", "ABCAPITAL", "LICHSGFIN", "PNBHOUSING", "HUDCO", "IIFL", "POONAWALLA", "M&MFIN", "JIOFIN", "SBICARD", "IREDA"],
    "FINTECH": ["POLICYBZR", "PAYTM"],
    "BROKING_AMC": ["ANGELONE", "CDSL", "BSE", "MCX", "KFINTECH", "CAMS", "360ONE", "MOTILALOFS", "HDFCAMC", "NAM-INDIA", "ANANDRATHI", "NUVAMA"],
    "IT": ["TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "LTIM", "PERSISTENT", "COFORGE", "MPHASIS", "LTTS", "OFSS", "KPITTECH", "TATAELXSI", "CYIENT"],
    "AUTO": ["MARUTI", "TATAMOTORS", "M&M", "BAJAJ-AUTO", "HEROMOTOCO", "EICHERMOT", "TVSMOTOR", "ASHOKLEY", "HYUNDAI", "ATHERENERG", "ESCORTS"],
    "AUTO_ANCILLARY": ["MOTHERSON", "BHARATFORG", "BOSCHLTD", "SONACOMS", "UNOMINDA", "EXIDEIND", "BALKRISIND", "MRF", "APOLLOTYRE", "TIINDIA"],
    "DEFENCE": ["HAL", "MAZDOCK", "BEL", "BDL", "COCHINSHIP", "DATAPATTNS", "SOLARINDS", "ASTRAMICRO"],
    "RENEWABLES": ["PREMIERENE", "WAAREEENER", "SUZLON", "INOXWIND"],
    "METALS": ["TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "JINDALSTEL", "NATIONALUM", "SAIL", "HINDCOPPER", "APLAPOLLO"],
    "PHARMA": ["SUNPHARMA", "DRREDDY", "CIPLA", "DIVISLAB", "LUPIN", "AUROPHARMA", "ALKEM", "ZYDUSLIFE", "TORNTPHARM", "BIOCON", "GLENMARK", "LAURUSLABS", "GRANULES", "SYNGENE", "IPCALAB", "GLAND"],
    "HEALTHCARE": ["APOLLOHOSP", "FORTIS", "MAXHEALTH", "LALPATHLAB", "METROPOLIS"],
    "FMCG": ["ITC", "HINDUNILVR", "NESTLEIND", "BRITANNIA", "DABUR", "MARICO", "TATACONSUM", "GODREJCP", "COLPAL", "PATANJALI", "UNITDSPR", "RADICO", "VBL"],
    "OIL_GAS": ["RELIANCE", "ONGC", "IOC", "BPCL", "HPCL", "GAIL", "PETRONET", "OIL", "IGL", "MGL", "ATGL", "GUJGAS", "GUJGASLTD"],
    "POWER": ["NTPC", "POWERGRID", "TATAPOWER", "ADANIGREEN", "ADANIPOWER", "NHPC", "ADANIENSOL", "TORNTPOWER", "CESC", "JSWENERGY", "SJVN", "IEX"],
    "CAPITAL_GOODS": ["BHEL", "SIEMENS", "ABB", "CGPOWER", "CUMMINSIND", "THERMAX"],
    "CABLES_ELECTRICALS": ["POLYCAB", "KEI", "HAVELLS", "CROMPTON", "VOLTAS", "BLUESTARCO", "APARINDS"],
    "INFRA": ["LT", "ADANIPORTS", "ADANIENT", "RVNL", "IRCON", "NBCC", "NCC", "GMRAIRPORT", "CONCOR"],
    "EMS": ["KAYNES", "SYRMA", "DIXON", "AMBER"],
    "TELECOM": ["BHARTIARTL", "IDEA", "INDUSTOWER"],
    "RETAIL": ["TRENT", "DMART", "VMM", "TITAN", "KALYANKJIL", "PAGEIND", "ABFRL"],
    "HOTELS_TRAVEL": ["INDHOTEL", "INDIGO", "IRCTC"],
    "INTERNET": ["ZOMATO", "ETERNAL", "SWIGGY", "NAUKRI", "NYKAA", "DELHIVERY"],
    "MINING": ["COALINDIA", "NMDC"],
    "CEMENT": ["ULTRACEMCO", "SHREECEM", "AMBUJACEM", "ACC", "DALBHARAT", "JKCEMENT", "RAMCOCEM"],
    "CHEMICALS": ["PIDILITIND", "ASIANPAINT", "BERGER", "KANSAINER", "NAVINFLUOR", "SRF", "ATUL", "DEEPAKNTR", "ACUTAAS", "AARTIIND", "CHAMBLFERT", "TATACHEM", "UPL", "PIIND", "GNFC", "COROMANDEL"],
    "REALTY": ["DLF", "GODREJPROP", "OBEROIRLTY", "PRESTIGE", "LODHA", "PHOENIXLTD"],
}


def get_sector_group(symbol: str) -> Optional[str]:
    """Get correlation group for a symbol."""
    normalized_symbol = symbol.strip().upper() if symbol else ""
    for group, symbols in SECTOR_CORRELATION_GROUPS.items():
        if normalized_symbol in symbols:
            return group
    return None


# Alias for backward compatibility (used by run_crude_swing_scan.py and run_btst_options_scan_powerful_sl.py)
def get_stock_sector(symbol: str) -> Optional[str]:
    """Get sector/correlation group for a symbol (alias for get_sector_group)."""
    return get_sector_group(symbol)

# ──────────────────────────────────────────────────────────────
# MARKET REGIME & VOLATILITY FILTERS (New)
# ──────────────────────────────────────────────────────────────

def get_india_vix(kite: Optional[Any]) -> Optional[float]:
    """Fetch India VIX live from Kite. Returns VIX value or None if unavailable."""
    if kite is None:
        return None
    try:
        # India VIX symbol on Kite
        q = kite.ltp(["NSE:INDIA VIX"])
        if "NSE:INDIA VIX" in q and q["NSE:INDIA VIX"]["last_price"] > 0:
            return float(q["NSE:INDIA VIX"]["last_price"])
    except Exception:
        pass
    return None


def get_market_regime_and_vix(kite: Optional[Any]) -> Tuple[str, float, Optional[float]]:
    """
    Determine comprehensive market regime from Nifty 50 trend + India VIX.
    Returns: (regime_str, nifty_pct, vix_value)
    """
    if kite is None:
        return "NEUTRAL ⚖️", 0.0, None

    try:
        q = kite.quote(["NSE:NIFTY 50"])
        nifty_data = q.get("NSE:NIFTY 50", {})
        ltp = nifty_data.get("last_price", 0.0)
        pc = nifty_data.get("ohlc", {}).get("close", 0.0)
        open_p = nifty_data.get("ohlc", {}).get("open", 0.0)

        if pc <= 0:
            return "NEUTRAL ⚖️", 0.0, None

        pct = ((ltp - pc) / pc) * 100

        # Get India VIX
        vix = get_india_vix(kite)

        # Determine regime with VIX context
        if pct >= 0.3 and ltp >= open_p:
            regime = "BULLISH 🚀"
        elif pct <= -0.3 and ltp <= open_p:
            regime = "BEARISH ⚠️"
        else:
            regime = "NEUTRAL ⚖️"

        # VIX overlay
        if vix is not None:
            if vix > 20:
                regime += f" | HIGH VIX ({vix:.1f})"
            elif vix > 16:
                regime += f" | ELEVATED VIX ({vix:.1f})"

        return regime, pct, vix
    except Exception:
        return "NEUTRAL ⚖️", 0.0, None


def is_high_volatility_environment(
    vix: Optional[float], market_vol: Optional[str] = None
) -> bool:
    """Check whether VIX is elevated or an available IV regime is extreme."""
    if vix is not None and vix > 18:
        return True
    if market_vol == "extreme":
        return True
    return False


def get_time_based_risk_adjustment() -> Dict[str, float]:
    """Get risk adjustments based on time of day (IST)."""
    now = now_ist().time()

    # Early morning (9:15-10:00): High noise, widen SL, reduce size
    if now <= datetime.time(10, 0):
        return {
            "sl_multiplier": 1.25,      # 25% wider SL for opening volatility
            "size_multiplier": 0.5,     # Half position size
            "skip_new_entries": False,  # Don't skip, just reduce
            "phase": "OPENING_VOLATILITY"
        }
    # Mid-morning (10:00-11:30): Normal
    elif now <= datetime.time(11, 30):
        return {
            "sl_multiplier": 1.0,
            "size_multiplier": 1.0,
            "skip_new_entries": False,
            "phase": "NORMAL"
        }
    # Pre-lunch (11:30-12:30): Lower volume, be careful
    elif now <= datetime.time(12, 30):
        return {
            "sl_multiplier": 1.1,
            "size_multiplier": 0.75,
            "skip_new_entries": False,
            "phase": "PRE_LUNCH_LULL"
        }
    # Afternoon (12:30-14:30): Normal to good
    elif now <= datetime.time(14, 30):
        return {
            "sl_multiplier": 1.0,
            "size_multiplier": 1.0,
            "skip_new_entries": False,
            "phase": "AFTERNOON_TREND"
        }
    # Late session (14:30-15:25): Scalp mode
    else:
        return {
            "sl_multiplier": 0.8,   # Tighter SL for quick scalp
            "size_multiplier": 0.5, # Smaller size
            "skip_new_entries": False,
            "phase": "LATE_SCALP"
        }

# ──────────────────────────────────────────────────────────────
# 1. KITE CONNECT CLIENT INITIALIZATION
# ──────────────────────────────────────────────────────────────

def get_kite_client(max_retries: int = 3, retry_delay: float = 1.0) -> Optional[Any]:
    """Safely initialize and authenticate KiteConnect client with retry logic."""
    if KiteConnect is None:
        return None

    token_candidates = [
        Path("/home/ubuntu/NiftyScanner/.kite_access_token"),
        Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/.kite_access_token"),
        Path("/home/ubuntu/NiftyScanner/PORTFOLIO_PEAK_EXIT_GUARD/.kite_access_token"),
        Path("D:/NiftyScanner/.kite_access_token"),
        Path.home() / ".kite_access_token",
        Path(".kite_access_token"),
        Path("../.kite_access_token"),
        Path("../../.kite_access_token"),
    ]
    key_candidates = [
        Path("/home/ubuntu/NiftyScanner/.kite_api_key"),
        Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/.kite_api_key"),
        Path("D:/NiftyScanner/.kite_api_key"),
        Path.home() / ".kite_api_key",
        Path(".kite_api_key"),
        Path("../.kite_api_key"),
        Path("../../.kite_api_key"),
    ]

    def _read_token_file(path: Path, min_len: int = 10) -> Optional[str]:
        """Read token file with validation - handle partial writes during rotation."""
        try:
            val = path.read_text(encoding="utf-8").strip()
            if val and len(val) >= min_len:
                return val
        except Exception:
            pass
        return None

    def _read_latest_token() -> Optional[str]:
        token = os.getenv("ZERODHA_ACCESS_TOKEN", "").strip()
        if token:
            return token

        master_token = Path("/home/ubuntu/NiftyScanner/.kite_access_token")
        val = _read_token_file(master_token, min_len=20)  # Kite tokens are 32+ chars
        if val:
            return val

        # Read most recently modified valid token file
        existing_tokens = [p for p in token_candidates if p and p.exists()]
        existing_tokens.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in existing_tokens:
            val = _read_token_file(p, min_len=20)
            if val:
                return val
        return None

    def _read_latest_api_key() -> Optional[str]:
        api_key = os.getenv("ZERODHA_API_KEY", "").strip()
        if api_key:
            return api_key

        master_key = Path("/home/ubuntu/NiftyScanner/.kite_api_key")
        val = _read_token_file(master_key, min_len=10)  # API keys are ~16 chars
        if val:
            return val

        for p in key_candidates:
            if p and p.exists():
                val = _read_token_file(p, min_len=10)
                if val:
                    return val
        return None

    def _attempt_auto_kite_auth() -> bool:
        """Attempt automated Kite token generation if expired or missing."""
        import subprocess
        auth_script_candidates = [
            Path("/home/ubuntu/NiftyScanner/v16_stage_20261218/scripts/auto_kite_auth.py"),
            Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/scripts/auto_kite_auth.py"),
        ]
        python_candidates = [
            "/home/ubuntu/NiftyScanner/v16_stage_20261218/.venv/bin/python",
            sys.executable,
        ]
        script_path = next((p for p in auth_script_candidates if p.exists()), None)
        if not script_path:
            return False

        python_bin = next((b for b in python_candidates if os.path.exists(b)), sys.executable)
        try:
            print("[*] [KiteConnect] Token invalid or expired. Triggering automated TOTP re-authentication...")
            res = subprocess.run([python_bin, str(script_path), "--force"], capture_output=True, text=True, timeout=35)
            if res.returncode == 0:
                print("✅ [KiteConnect] Automatic re-authentication succeeded! Master token refreshed.")
                return True
            else:
                print(f"⚠️ [KiteConnect] Auto-auth failed (rc={res.returncode}): {res.stderr[:200]}")
        except Exception as exc:
            print(f"⚠️ [KiteConnect] Auto-auth invocation error: {exc}")
        return False

    # Retry logic for token file race conditions (auto_auth writes at 7 AM)
    for attempt in range(max_retries):
        token = _read_latest_token()
        api_key = _read_latest_api_key()

        if not token or not api_key:
            if attempt == 0 and _attempt_auto_kite_auth():
                token = _read_latest_token()
                api_key = _read_latest_api_key()
            if not token or not api_key:
                if attempt < max_retries - 1:
                    time.sleep(retry_delay)
                    continue
                return None

        try:
            kite = KiteConnect(api_key=api_key)
            kite.set_access_token(token)
            kite.profile()  # Validates token
            return kite
        except Exception as e:
            # Token expired or invalid - clear cached invalid token and retry
            error_str = str(e).lower()
            if "incorrect" in error_str or "expired" in error_str or "invalid" in error_str:
                if attempt == 0 and _attempt_auto_kite_auth():
                    time.sleep(0.5)
                    continue
                if attempt < max_retries - 1:
                    print(f"⚠️ [KiteConnect] Token validation failed (attempt {attempt+1}/{max_retries}): {e}")
                    time.sleep(retry_delay)
                    continue
            elif attempt < max_retries - 1:      # timeout, rate limit or network fault: the token may be fine
                print(f"⚠️ [KiteConnect] Connection failed (attempt {attempt+1}/{max_retries}): {type(e).__name__}")
                time.sleep(retry_delay * (attempt + 1))
                continue
            print(f"⚠️ [KiteConnect] Authentication check failed: {e}")
            return None

    return None


# ──────────────────────────────────────────────────────────────
# 2. INSTRUMENT MASTER CACHE (NFO, BFO & MCX)
# ──────────────────────────────────────────────────────────────

_NFO_CACHE = None
_NFO_CACHE_DATE = None

def get_nfo_instruments(kite: Optional[Any], cache_dir: Path = Path("logs")) -> List[dict]:
    """Retrieve NFO, BFO and MCX instruments, caching daily in memory and on disk."""
    global _NFO_CACHE, _NFO_CACHE_DATE
    today = now_ist().date()

    if _NFO_CACHE is not None and _NFO_CACHE_DATE == today:
        return _NFO_CACHE

    cache_dir.mkdir(exist_ok=True, parents=True)
    cache_file = cache_dir / f"nfo_instruments_{today.strftime('%Y%m%d')}.json"

    if cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                for item in data:
                    if "expiry" in item and item["expiry"]:
                        item["expiry"] = datetime.datetime.strptime(item["expiry"], "%Y-%m-%d").date()
                _NFO_CACHE = data
                _NFO_CACHE_DATE = today
                return _NFO_CACHE
        except Exception:
            pass

    if kite is not None:
        try:
            print("⏳ Downloading live NFO, BFO & MCX instrument master from Zerodha Kite...")
            raw_instruments = kite.instruments("NFO")
            for exch in ["BFO", "MCX"]:
                try:
                    ex_inst = kite.instruments(exch)
                    if ex_inst:
                        raw_instruments.extend(ex_inst)
                except Exception:
                    pass

            serialized = []
            for item in raw_instruments:
                exp_date = item.get("expiry")
                exp_str = exp_date.isoformat() if isinstance(exp_date, (datetime.date, datetime.datetime)) else str(exp_date)
                serialized.append({
                    "instrument_token": item.get("instrument_token"),
                    "tradingsymbol": item.get("tradingsymbol"),
                    "name": item.get("name"),
                    "last_price": item.get("last_price", 0.0),
                    "expiry": exp_str,
                    "strike": float(item.get("strike", 0.0)),
                    "tick_size": item.get("tick_size", 0.05),
                    "lot_size": int(item.get("lot_size", 1)),
                    "instrument_type": item.get("instrument_type"),
                    "segment": item.get("segment"),
                })
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(serialized, f)

            for item in serialized:
                if item["expiry"]:
                    try:
                        item["expiry"] = datetime.datetime.strptime(item["expiry"], "%Y-%m-%d").date()
                    except Exception:
                        item["expiry"] = today
            _NFO_CACHE = serialized
            _NFO_CACHE_DATE = today
            print(f"✅ Loaded {len(_NFO_CACHE):,} total derivative contracts (NFO+BFO+MCX).")
            return _NFO_CACHE
        except Exception as e:
            print(f"⚠️ [KiteConnect] Could not fetch instrument masters: {e}")

    return []


# ──────────────────────────────────────────────────────────────
# 3. BLACK-SCHOLES GREEKS & IV CALCULATOR
# ──────────────────────────────────────────────────────────────

def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x: float) -> float:
    return (1.0 / math.sqrt(2.0 * math.pi)) * math.exp(-0.5 * x * x)


def bs_price(spot: float, strike: float, t_years: float, r: float, sigma: float, opt_type: str = "CE") -> float:
    if t_years <= 0 or sigma <= 0 or spot <= 0 or strike <= 0:
        return max(0.0, spot - strike) if opt_type.upper() == "CE" else max(0.0, strike - spot)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma ** 2) * t_years) / (sigma * math.sqrt(t_years))
    d2 = d1 - sigma * math.sqrt(t_years)
    if opt_type.upper() == "CE":
        return spot * norm_cdf(d1) - strike * math.exp(-r * t_years) * norm_cdf(d2)
    else:
        return strike * math.exp(-r * t_years) * norm_cdf(-d2) - spot * norm_cdf(-d1)


def implied_volatility(
    price: float,
    spot: float,
    strike: float,
    t_days: float,
    r: float = 0.07,
    opt_type: str = "CE",
    default_iv: float = 0.25
) -> float:
    t_years = max(t_days / 365.0, (15.0 / (60 * 24)) / 365.0)
    intrinsic = max(0.0, spot - strike) if opt_type.upper() == "CE" else max(0.0, strike - spot)
    if price <= intrinsic or price <= 0.05:
        return default_iv

    sigma = default_iv
    for _ in range(25):
        p = bs_price(spot, strike, t_years, r, sigma, opt_type)
        diff = p - price
        if abs(diff) < 1e-3:
            return max(0.05, min(sigma, 1.5))
        d1 = (math.log(spot / strike) + (r + 0.5 * sigma ** 2) * t_years) / (sigma * math.sqrt(t_years))
        vega = spot * norm_pdf(d1) * math.sqrt(t_years)
        if vega < 1e-4:
            break
        sigma = sigma - diff / vega
        if sigma <= 0.02 or sigma > 2.0:
            return default_iv
    return max(0.05, min(sigma, 1.5))


def calculate_greeks(
    spot: float,
    strike: float,
    t_days: float,
    r: float,
    iv_pct: float,
    opt_type: str = "CE"
) -> Tuple[float, float, float]:
    T = max(t_days / 365.0, (15.0 / (60 * 24)) / 365.0)
    sigma = max(iv_pct, 0.05)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    pdf_d1 = norm_pdf(d1)

    if opt_type.upper() == "CE":
        delta = norm_cdf(d1)
        theta = (- (spot * pdf_d1 * sigma) / (2 * math.sqrt(T)) - r * strike * math.exp(-r * T) * norm_cdf(d2)) / 365.0
    else:
        delta = norm_cdf(d1) - 1.0
        theta = (- (spot * pdf_d1 * sigma) / (2 * math.sqrt(T)) + r * strike * math.exp(-r * T) * norm_cdf(-d2)) / 365.0

    vega = (spot * pdf_d1 * math.sqrt(T)) / 100.0
    return round(delta, 2), round(theta, 2), round(vega, 2)


# ──────────────────────────────────────────────────────────────
# 4. POWERFUL 4-LAYER SL ENGINE
# ──────────────────────────────────────────────────────────────

def calculate_powerful_sl_engine(
    entry_price: float,
    delta: float,
    iv: float,
    theta: float,
    vega: float,
    is_btst: bool = False,
    days_held: float = 1.0
) -> Dict[str, Any]:
    iv_pct = iv / 100 if iv > 1 else iv
    theta_abs = abs(theta)
    vega_abs = abs(vega)

    if iv_pct > 0.30:
        market_vol = "extreme"
    elif iv_pct > 0.20:
        market_vol = "volatile"
    else:
        market_vol = "normal"

    if not is_btst:
        # Intraday trades hold for 1-3 hours (not full days); calibrate buffers to disciplined 8-13.5% noise ceiling
        # (Protects capital without premature stop-outs on normal 0.7-1.0% stock wicks)
        delta_mult = 0.12 if market_vol == "normal" else (0.15 if market_vol == "volatile" else 0.18)
        theta_mult = 1.0 if market_vol == "normal" else (1.2 if market_vol == "volatile" else 1.5)
        vega_mult = 2.0 if market_vol != "extreme" else 3.0

        layer1_buffer = entry_price * (abs(delta) * delta_mult)
        layer2_vol_buffer = ((iv_pct / 0.20) * entry_price * 0.02) if iv_pct > 0.20 else 0.0
        layer3_theta_buffer = theta_abs * days_held * theta_mult
        layer4_vega_buffer = vega_abs * vega_mult

        total_buffer = layer1_buffer + layer2_vol_buffer + layer3_theta_buffer + layer4_vega_buffer
        # Disciplined Intraday SL: Noise buffer between 8% and 13.5% (absorbs normal stock noise without loose 20% risk)
        total_buffer = max(entry_price * 0.08, min(total_buffer, entry_price * 0.135))
        powerful_sl = round(entry_price - total_buffer, 2)

        trailing_trigger = round(entry_price * 1.08, 2)
        trailing_sl_new = round(entry_price * 1.01, 2)
    else:
        layer1_buffer = entry_price * (abs(delta) * 0.15)
        layer2_vol_buffer = ((iv_pct / 0.20) * entry_price * 0.08) if iv_pct > 0.20 else 0.0
        layer3_theta_buffer = theta_abs * 1.0 * 2.5
        layer4_vega_buffer = vega_abs * 7.5

        total_buffer = layer1_buffer + layer2_vol_buffer + layer3_theta_buffer + layer4_vega_buffer
        # BTST Overnight SL: Disciplined 12% to 15% cap
        total_buffer = max(entry_price * 0.12, min(total_buffer, entry_price * 0.15))
        powerful_sl = round(entry_price - total_buffer, 2)

        trailing_trigger = round(entry_price * 1.10, 2)
        trailing_sl_new = round(entry_price * 1.01, 2)

    return {
        "entry_price": round(entry_price, 2),
        "layer1_buffer": round(layer1_buffer, 2),
        "layer2_vol_buffer": round(layer2_vol_buffer, 2),
        "layer3_theta_buffer": round(layer3_theta_buffer, 2),
        "layer4_vega_buffer": round(layer4_vega_buffer, 2),
        "total_buffer": round(total_buffer, 2),
        "powerful_sl": round(powerful_sl, 2),
        "sl_risk": round(entry_price - powerful_sl, 2),
        "sl_risk_pct": round((entry_price - powerful_sl) / entry_price * 100, 2),
        "trailing_trigger": round(trailing_trigger, 2),
        "trailing_sl_new": round(trailing_sl_new, 2),
        "market_volatility": market_vol,
    }


# ──────────────────────────────────────────────────────────────
# 5. REAL OPTION CANDIDATE RESOLVER (Supports NSE, BSE & MCX)
# ──────────────────────────────────────────────────────────────

def is_realized_volatility_too_high(realized_volatility: float) -> bool:
    return rules.is_realized_volatility_too_high(realized_volatility)


def get_realized_vol(kite: Any, symbol: str, spot_quotes: Optional[Dict[str, Any]] = None) -> Optional[float]:
    """Correctly annualised realised volatility (%), cached per symbol per day in logs/."""
    today_str = now_ist().date().strftime("%Y%m%d")
    cache_path = _LOG_DIR / f"rv_cache_{today_str}.json"
    cache: Dict[str, Any] = {}
    try:
        if cache_path.exists():
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        cache = {}
    if symbol in cache:
        return cache[symbol]

    rv = None
    try:
        spot_key = f"NSE:{symbol}"
        q = (spot_quotes or {}).get(spot_key) or kite.quote([spot_key]).get(spot_key, {})
        token = q.get("instrument_token")
        if token:
            end_dt = datetime.datetime.combine(now_ist().date(), datetime.time(0, 0))
            start_dt = end_dt - datetime.timedelta(days=30)
            rv = rules.realized_vol_pct(kite.historical_data(token, start_dt, end_dt, "5minute"))
    except Exception:
        return None  # non-blocking: a data hiccup must not skip the trade

    cache[symbol] = round(rv, 2) if rv is not None else None
    try:
        _LOG_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache), encoding="utf-8")
    except OSError:
        pass
    return rv


def resolve_option_candidate(
    kite: Optional[Any],
    nfo_instruments: List[dict],
    symbol: str,
    sentiment: str = "BULLISH",
    is_btst: bool = False,
    account_size: float = 500000.0,
    sentiment_score: int = 70,
    meta: Optional[Dict[str, Any]] = None,
    min_dte: int = 0,
    spot_quotes: Optional[Dict[str, Any]] = None,
    pre_open_mode: bool = False,
    results_calendar: Optional[Dict[str, List[str]]] = None,
) -> Optional[Dict[str, Any]]:
    opt_type = "PE" if "BEARISH" in sentiment.upper() else "CE"
    symbol = symbol.strip().upper()
    is_index = symbol in INDEX_MAP
    is_crude = "CRUDE" in symbol
    today = now_ist().date()

    # Resolve spot / underlying price key
    if is_crude:
        crude_futs = [
            i for i in (nfo_instruments or [])
            if "CRUDEOIL" in (i.get("name") or "").upper() and i.get("segment") == "MCX-FUT" and i.get("expiry") and i["expiry"] >= today
        ]
        if crude_futs:
            crude_futs.sort(key=lambda x: x["expiry"])
            spot_key = f"MCX:{crude_futs[0]['tradingsymbol']}"
        else:
            spot_key = f"MCX:CRUDEOIL{today.strftime('%y%b').upper()}FUT"
    elif is_index:
        spot_key = INDEX_MAP.get(symbol, f"NSE:{symbol}")
    else:
        spot_key = f"NSE:{symbol}"

    spot_price = 0.0
    prefetched_spot = (spot_quotes or {}).get(spot_key)
    if isinstance(prefetched_spot, dict) and prefetched_spot.get("last_price", 0) > 0:
        spot_price = float(prefetched_spot["last_price"])
    elif kite is not None:
        try:
            q = kite.ltp(spot_key)
            if spot_key in q and q[spot_key]["last_price"] > 0:
                spot_price = float(q[spot_key]["last_price"])
        except Exception as e:
            print(f"⚠️ Could not fetch spot price for {symbol}: {e}")

    if spot_price <= 0:
        print(f"⚠️ SKIPPED: Could not fetch live spot price for {symbol}. Refusing to guess ATM strike.")
        return None

    contract = None
    tradingsymbol = ""
    lot_size = FALLBACK_LOT_SIZES.get(symbol, 100 if is_crude else 500)
    atm_strike = spot_price
    t_days = 20
    t_days_frac = 20.0

    # Match exact option contract from Master (NFO/BFO/MCX)
    if nfo_instruments:
        def matches_symbol(inst_name: str, target_sym: str) -> bool:
            name = (inst_name or "").upper().strip()
            target = target_sym.upper().strip()
            if name == target:
                return True
            if target in INDEX_MAP:
                idx_base = target.replace(" 50", "").replace(" BANK", "").replace("MID SELECT", "").replace(" ", "")
                return name == idx_base or name == target
            return False

        sym_opts = [
            i for i in nfo_instruments
            if matches_symbol(i.get("name", ""), symbol) and i.get("instrument_type") == opt_type and i.get("expiry") and i["expiry"] >= today
        ]
        if sym_opts:
            # P4: Use correct expiry selection (weekly for indices)
            nearest_exp = pick_correct_expiry(sym_opts, symbol, is_btst, today, min_dte=min_dte)
            if nearest_exp is None:
                return None
            t_days = max(1, (nearest_exp - today).days)
            t_days_frac = rules.days_to_expiry(nearest_exp, now=now_ist())
            exp_opts = [i for i in sym_opts if i["expiry"] == nearest_exp]
            strikes = sorted(list(set(i["strike"] for i in exp_opts)))
            if strikes:
                atm_strike = min(strikes, key=lambda s: abs(s - spot_price))
                contract = next((i for i in exp_opts if i["strike"] == atm_strike), None)
                if contract:
                    tradingsymbol = contract["tradingsymbol"]
                    lot_size = contract["lot_size"]

    option_ltp = 0.0
    bid_price = 0.0
    ask_price = 0.0
    spread_pct = 0.0
    open_interest = 0
    q_info = None

    if kite is not None and tradingsymbol:
        try:
            exch_prefix = "BFO" if (symbol in ["SENSEX", "BANKEX"] or (contract and contract.get("segment") == "BFO-OPT")) else ("MCX" if is_crude else "NFO")
            exch_key = f"{exch_prefix}:{tradingsymbol}"
            quotes = kite.quote([exch_key])
            if exch_key in quotes:
                q_info = quotes[exch_key]
                if q_info.get("last_price", 0) > 0.05:
                    option_ltp = float(q_info["last_price"])
                elif q_info.get("ohlc", {}).get("close", 0) > 0.05:
                    option_ltp = float(q_info["ohlc"]["close"])
                open_interest = int(q_info.get("oi", 0))

                depth = q_info.get("depth", {})
                buy_orders = depth.get("buy", [])
                sell_orders = depth.get("sell", [])
                if buy_orders and buy_orders[0].get("price", 0) > 0:
                    bid_price = float(buy_orders[0]["price"])
                if sell_orders and sell_orders[0].get("price", 0) > 0:
                    ask_price = float(sell_orders[0]["price"])

                if bid_price > 0 and ask_price > 0 and option_ltp > 0:
                    spread_pct = round(((ask_price - bid_price) / option_ltp) * 100.0, 2)
        except Exception:
            pass

    # SAFETY: Never invent an option contract or use a
    # theoretical price as a live trading entry.
    if not tradingsymbol:
        exch_label = "MCX" if is_crude else "NFO/BFO"
        print(
            f"❌ SKIPPED: No verified {exch_label} {symbol} "
            f"{opt_type} contract found in Zerodha instruments."
        )
        return None
    if kite is None:
        print("❌ SKIPPED: Zerodha Kite is not authenticated.")
        return None
    if option_ltp <= 0.05:
        exch_label = "MCX" if is_crude else "NFO"
        print(
            f"❌ SKIPPED: No valid live quote for "
            f"{exch_label}:{tradingsymbol}. No signal sent."
        )
        return None

    # Quality Shield 1: Skip penny / micro-cap underlying stocks (< ₹60 intraday, < ₹80 BTST)
    # Allows Tata Steel (~150), SAIL (~160), BEL, PNB, Coal India, RVNL while rejecting sub-₹50/80 low-priced tickers for BTST
    min_spot = 80.0 if is_btst else 60.0
    if not is_index and not is_crude and spot_price < min_spot:
        print(
            f"⚠️ SKIPPED: {symbol} spot price too low (₹{spot_price:.2f} < ₹{min_spot:.2f}). High volatility/trap risk."
        )
        return None

    # Quality Shield 2: Smart Option Premium Threshold based on Lot Size & Strategy
    # Intraday: one floor (rules.INTRADAY_MIN_PREMIUM, ₹3.50) for every lot size; the old ₹1.80
    # big-lot exception lost money in the 19-Dec-2026 backtest.
    # BTST: ₹5.00 (₹4.00 near expiry); big lots with score >= 85 ₹3.50 (₹2.50 near expiry)
    if is_btst:
        is_expiry_week = t_days <= 3
        if is_expiry_week:
            min_premium = 2.50 if (lot_size >= 1500 and sentiment_score >= 85) else 4.00
        else:
            min_premium = 3.50 if (lot_size >= 1500 and sentiment_score >= 85) else 5.00
    else:
        min_premium = rules.INTRADAY_MIN_PREMIUM

    if not is_index and not is_crude and option_ltp < min_premium:
        print(
            f"⚠️ SKIPPED: {symbol} {tradingsymbol} premium too low (₹{option_ltp:.2f} < ₹{min_premium:.2f}). High noise/whipsaw risk."
        )
        return None

    # Quality Shield 2b: a live two-sided book is required. A missing bid or ask used to
    # leave spread_pct at 0, which passed the spread shield AND earned the liquidity bonus.
    has_live_depth = bid_price > 0 and ask_price > 0
    if not pre_open_mode and not has_live_depth:
        print(f"⚠️ SKIPPED: {symbol} {tradingsymbol} has no live bid/ask depth. Liquidity unknown.")
        return None

    # Quality Shield 3: Tight Liquidity Spread Shield (skipped in pre-open before 09:15 NFO start)
    max_spread = 2.8 if is_btst else 2.5
    if not pre_open_mode and spread_pct > max_spread:
        print(
            f"⚠️ SKIPPED: {symbol} {tradingsymbol} bid-ask spread too wide ({spread_pct:.1f}% > {max_spread:.1f}%). Slippage risk."
        )
        return None

    # Quality Shield 4: Active Contract Volume Shield (skipped in pre-open before 09:15 NFO start)
    # Kite quote["volume"] is traded shares/quantity (lots * lot_size), so scale minimum lots by lot_size.
    default_min_lots = 10 if is_btst else 5
    env_lots_key = "OPT_MIN_VOL_LOTS_BTST" if is_btst else "OPT_MIN_VOL_LOTS_INTRADAY"
    try:
        min_lots = max(1, int(os.getenv(env_lots_key, os.getenv("OPT_MIN_VOL_LOTS", str(default_min_lots)))))
    except ValueError:
        min_lots = default_min_lots
    min_vol = min_lots * lot_size
    opt_vol = int(q_info.get("volume", 0)) if isinstance(q_info, dict) else 0
    if not pre_open_mode and not is_crude and opt_vol < min_vol:
        print(
            f"⚠️ SKIPPED: {symbol} {tradingsymbol} contract volume too low "
            f"({opt_vol:,} shares < {min_vol:,} = {min_lots} lots). Illiquid contract."
        )
        return None

    # Quality Shield 5: Anti-Exhaustion / Overextended Impulse Shield (Intraday only)
    # Rejects contracts that have already surged vertically (> 55% from open) and are trading near the day high (> 92%)
    if not is_btst and not is_index and not is_crude and isinstance(q_info, dict):
        opt_open = float(q_info.get("ohlc", {}).get("open", 0.0))
        opt_high = float(q_info.get("ohlc", {}).get("high", 0.0))
        if opt_open > 0.0 and opt_high > 0.0:
            surge_from_open = ((option_ltp - opt_open) / opt_open) * 100.0
            pct_of_high = (option_ltp / opt_high) * 100.0 if opt_high > 0 else 0.0
            if surge_from_open > 55.0 and pct_of_high > 92.0:
                print(
                    f"⚠️ SKIPPED: {symbol} {tradingsymbol} overextended impulse (+{surge_from_open:.1f}% from open, at {pct_of_high:.1f}% of day high). Mean-reversion risk."
                )
                return None

    # ─── P7: BE/BZ SERIES BLOCK ───
    # BTST on trade-to-trade (BE/BZ/SM/ST) series = no intraday exit possible
    if is_btst and not is_index and not is_crude:
        if is_be_bz_series(symbol, nfo_instruments):
            print(f"⚠️ SKIPPED: {symbol} is BE/BZ series (trade-to-trade). No intraday exit for BTST.")
            return None

    # ─── P6: RESULTS CALENDAR AVOIDANCE (BTST) ───
    # Financial results within RESULTS_AVOID_DAYS = overnight gap risk the stop cannot cover.
    # Calendar comes from NSE board-meeting filings (cached daily); if NSE is unreachable
    # the filter is skipped with a warning rather than blocking every trade.
    if is_btst and not is_index and not is_crude and rules.has_results_soon(symbol, today, results_calendar):
        print(f"⚠️ SKIPPED: {symbol} has financial results within {rules.RESULTS_AVOID_DAYS} days. Overnight gap risk.")
        return None

    # Stock options (intraday & BTST): a buyer pays the ask. The last trade can be minutes old,
    # which would put the entry, stop, targets, and gap sizing at an unexecutable price.
    if not is_index and not is_crude and not pre_open_mode and ask_price > 0:
        option_ltp = ask_price

    iv = implied_volatility(option_ltp, spot_price, atm_strike, t_days_frac, r=0.07, opt_type=opt_type)
    delta, theta, vega = calculate_greeks(spot_price, atm_strike, t_days_frac, r=0.07, iv_pct=iv, opt_type=opt_type)

    sl_data = calculate_powerful_sl_engine(
        entry_price=option_ltp,
        delta=delta,
        iv=iv * 100,
        theta=theta,
        vega=vega,
        is_btst=is_btst,
        days_held=0.25 if not is_btst else 1.5,
    )
    sl_risk = sl_data["sl_risk"]

    if not is_btst:
        # Intraday: T1 >= 1.35R (min +14%); T2 from strategy_rules (4.7R, min +48%)
        t1, t2 = rules.intraday_targets(option_ltp, sl_risk)
    else:
        # BTST Overnight: Calibrated R:R (not fixed %)
        # T1 >= 1.5R, T2 >= 2.5R with minimum % floors
        t1_gain = max(round(sl_risk * 1.5, 2), round(option_ltp * 0.15, 2))
        t2_gain = max(round(sl_risk * 2.5, 2), round(option_ltp * 0.25, 2))
        t1 = round(option_ltp + t1_gain, 2)
        t2 = round(option_ltp + t2_gain, 2)

    if is_index:
        step_sz = 50.0 if symbol in ["NIFTY", "NIFTY 50"] else 100.0
    elif is_crude:
        step_sz = 50.0
    else:
        if spot_price >= 1000.0:
            step_sz = 20.0
        elif spot_price >= 500.0:
            step_sz = 10.0
        else:
            step_sz = 5.0

    if opt_type == "CE":
        conservative_itm_strike = max(0.0, atm_strike - step_sz)
    else:
        conservative_itm_strike = atm_strike + step_sz

    warning_flags = []
    if is_btst and not is_index and t_days <= 2:
        warning_flags.append(f"⚠️ DTE {t_days}d (Overnight Theta Risk)")
    # Hard filter: BTST on weekly expiries with DTE <= 1 is suicide (theta crush overnight)
    if is_btst and not is_index and t_days <= 1:
        print(
            f"❌ SKIPPED: {symbol} {tradingsymbol} DTE={t_days}d too short for BTST. Theta crush guaranteed."
        )
        return None

    # Quality & Conviction Calibration (no automatic bonuses).
    # The old +4 "tight spread <= 2.5%" and +3 "ATM delta" bonuses fired on nearly every
    # candidate (the spread shield already caps spreads at 2.5% and the strike is always ATM),
    # so --min-score 90 really meant ~83. Only a genuinely tight book (<= 1%) now earns +2.
    if spread_pct > 5.0:
        warning_flags.append(f"⚠️ Wide Spread ({spread_pct:.1f}%)")
    sentiment_score = max(0, min(98, sentiment_score + rules.liquidity_score_adjustment(spread_pct, has_live_depth)))

    if iv * 100 > 35.0:
        warning_flags.append(f"🔥 High IV ({iv*100:.0f}% Vega Risk)")

    account_risk_budget = account_size * 0.01

    # ─── NIFTY/SENSEX INDEX OPTIONS: Absolute Points SL Override ───
    is_index_option = symbol in INDEX_MAP
    if is_index_option and not is_btst:
        min_absolute_sl_pts = 15.0 if option_ltp < 80 else (18.0 if option_ltp < 120 else (22.0 if option_ltp < 200 else 25.0))
        current_sl_pts = option_ltp - sl_data["powerful_sl"]
        if current_sl_pts < min_absolute_sl_pts:
            sl_data["powerful_sl"] = max(0.05, round(option_ltp - min_absolute_sl_pts, 2))
            sl_data["sl_risk"] = round(option_ltp - sl_data["powerful_sl"], 2)
            sl_data["sl_risk_pct"] = round((option_ltp - sl_data["powerful_sl"]) / option_ltp * 100, 2)

    # ─── BTST GAP PROTECTION (P0 Fix) ───
    if is_btst and kite is not None:
        try:
            spot_quote = prefetched_spot if isinstance(prefetched_spot, dict) else kite.quote([spot_key]).get(spot_key, {})
            spot_open = float(spot_quote.get("ohlc", {}).get("open", 0.0))
            spot_prev_close = float(spot_quote.get("ohlc", {}).get("close", 0.0))
            if spot_prev_close > 0 and spot_open > 0:
                gap_pct = ((spot_open - spot_prev_close) / spot_prev_close) * 100
                if abs(gap_pct) > 2.0:
                    gap_buffer_pts = abs(gap_pct) / 100 * spot_price * (abs(delta) if abs(delta) > 0 else 0.5)
                    gap_buffer_pts = max(gap_buffer_pts, abs(gap_pct) * 0.5)
                    current_sl = sl_data["powerful_sl"]
                    new_sl = max(0.05, round(current_sl - gap_buffer_pts, 2))
                    max_sl_risk = option_ltp * 0.25
                    if (option_ltp - new_sl) <= max_sl_risk:
                        sl_data["powerful_sl"] = new_sl
                        sl_data["sl_risk"] = round(option_ltp - new_sl, 2)
                        sl_data["sl_risk_pct"] = round((option_ltp - new_sl) / option_ltp * 100, 2)
                        sl_data["gap_adjusted"] = True
                        sl_data["gap_pct"] = round(gap_pct, 2)
                        sl_data["gap_buffer_pts"] = round(gap_buffer_pts, 2)
                        print(f"🛡️ BTST Gap Protection: {symbol} gap {gap_pct:+.2f}%, SL widened by {gap_buffer_pts:.1f}pts to ₹{new_sl}")
        except Exception:
            pass

    # Recompute sizing & actual risk AFTER any SL override
    risk_per_share = sl_data["sl_risk"]
    risk_per_lot = risk_per_share * lot_size
    if is_btst:
        # Overnight the stop cannot fill until the next open: size on the larger of the stop
        # distance and a realistic gap loss (backtest: gaps through the stop averaged -23%,
        # worst -41%). If even one lot breaks the BTST budget (BTST_RISK_PCT_OF_ACCOUNT), the trade is skipped.
        recommended_lots = rules.btst_lots(option_ltp, lot_size, account_size, risk_per_share)
        if recommended_lots <= 0:
            gap_loss = option_ltp * rules.BTST_GAP_LOSS_PCT / 100.0 * lot_size
            print(
                f"⚠️ SKIPPED: {symbol} {tradingsymbol} one lot risks ₹{gap_loss:,.0f} on a "
                f"{rules.BTST_GAP_LOSS_PCT:g}% overnight gap (> ₹{account_size * rules.BTST_RISK_PCT_OF_ACCOUNT / 100:,.0f} budget)."
            )
            return None
        # Targets from the FINAL stop, so gap protection cannot push reward:risk below 1.5R.
        t1, t2 = rules.btst_targets(option_ltp, sl_data["powerful_sl"])
    elif risk_per_lot > 0:
        recommended_lots = int(account_risk_budget // risk_per_lot)
        if recommended_lots <= 0:
            print(
                f"⚠️ SKIPPED: {symbol} {tradingsymbol} 1 lot risks ₹{risk_per_lot:,.0f} "
                f"(> ₹{account_risk_budget:,.0f} 1% intraday budget)."
            )
            return None
        if iv * 100 > 40.0 and recommended_lots > 1:
            recommended_lots = max(1, recommended_lots // 2)
        if lot_size >= 2500:
            recommended_lots = 1
        elif lot_size >= 1500 and recommended_lots > 2:
            recommended_lots = 2
    else:
        recommended_lots = 1

    total_shares = recommended_lots * lot_size
    capital_needed = round(total_shares * option_ltp, 2)
    max_risk_actual = round(total_shares * risk_per_share, 2)
    gap_risk = round(total_shares * option_ltp * rules.BTST_GAP_LOSS_PCT / 100.0, 2) if is_btst else None

    # ─── P1: REALIZED VOLATILITY GUARD ───
    # Annualised from in-session 5-minute returns over the last ~20 sessions
    # (sqrt(75 bars x 252 days); overnight gaps excluded). The old code used sqrt(288),
    # a 24-hour day, so its 35% limit could never trigger. Cached once per symbol per day.
    if kite is not None and not is_index and not is_crude:
        rv = get_realized_vol(kite, symbol, spot_quotes)
        if rv is not None:
            sl_data["realized_vol"] = round(rv, 1)
            if is_realized_volatility_too_high(rv):
                print(f"⚠️ SKIPPED {symbol}: Realized Vol {rv:.1f}% above {rules.MAX_REALIZED_VOL_PCT:g}% limit (erratic)")
                return None

    return {
        "symbol": symbol,
        "option_symbol": tradingsymbol,
        "strike": float(atm_strike),
        "conservative_strike": float(conservative_itm_strike),
        "option_type": opt_type,
        "type": opt_type,
        "spot_price": round(spot_price, 2),
        "ltp": round(option_ltp, 2),
        "entry_price": round(option_ltp, 2),
        "bid_price": round(bid_price, 2),
        "ask_price": round(ask_price, 2),
        "spread_pct": spread_pct,
        "open_interest": open_interest,
        "dte": t_days,
        "lot_size": lot_size,
        "recommended_qty": recommended_lots,
        "total_shares": total_shares,
        "capital_needed": capital_needed,
        "max_risk": max_risk_actual,
        "gap_risk": gap_risk,
        "t1": t1,
        "t2": t2,
        "target_1": t1,
        "target_2": t2,
        "potential_profit_t1": round(total_shares * (t1 - option_ltp), 2),
        "potential_profit_t2": round(total_shares * (t2 - option_ltp), 2),
        "powerful_sl": sl_data["powerful_sl"],
        "sl": sl_data["powerful_sl"],
        "sl_risk": sl_data["sl_risk"],
        "sl_risk_pct": sl_data["sl_risk_pct"],
        "trailing_trigger": sl_data["trailing_trigger"],
        "trailing_sl_new": sl_data["trailing_sl_new"],
        "delta": delta,
        "theta": theta,
        "vega": vega,
        "iv": round(iv * 100, 1),
        "market_volatility": sl_data["market_volatility"],
        "score": sentiment_score,
        "sentiment_catalyst": sentiment,
        "meta": meta or {},
        "news_meta": meta or {},
        "warning_flags": warning_flags,
        "warning_tag": " • ".join(warning_flags) if warning_flags else "",
        "layer1_buffer": sl_data["layer1_buffer"],
        "layer2_vol_buffer": sl_data["layer2_vol_buffer"],
        "layer3_theta_buffer": sl_data["layer3_theta_buffer"],
        "layer4_vega_buffer": sl_data["layer4_vega_buffer"],
    }


# ──────────────────────────────────────────────────────────────
# 6. BATCH RESOLUTION HELPER
# ──────────────────────────────────────────────────────────────

def resolve_all_candidates(
    candidates_list: List[Any],
    is_btst: bool = False,
    include_nifty: bool = False,
    account_size: float = 500000.0,
    min_score: int = 50,
    min_dte: int = 0,
    apply_sector_filter: bool = True,
) -> List[Dict[str, Any]]:
    kite = get_kite_client()
    nfo_instruments = get_nfo_instruments(kite)

    results = []

    # P2: BATCH QUOTE FETCHING - Pre-fetch all spot quotes in one batch
    # Reduces Kite API calls from N+1 to 1 per scan
    spot_quotes = {}
    if kite is not None:
        spot_keys = set()
        for item in candidates_list:
            sym = item[0] if isinstance(item, tuple) else str(item).strip()
            if sym:
                spot_keys.add(INDEX_MAP.get(sym.upper(), f"NSE:{sym.upper()}"))
        if include_nifty and is_btst:
            spot_keys.update([INDEX_MAP["NIFTY"], INDEX_MAP["SENSEX"]])

        spot_keys = list(spot_keys)
        for i in range(0, len(spot_keys), 250):
            chunk = spot_keys[i:i+250]
            try:
                spot_quotes.update(kite.quote(chunk))
            except Exception:
                pass

    results_calendar = None
    if is_btst:
        results_calendar = rules.load_results_calendar(now_ist().date(), _LOG_DIR)

    if is_btst and include_nifty:
        # Index BTST only rides a clear trend into the close, in that trend's direction.
        # (Old code bought NIFTY/SENSEX CE with score 90 every day there was no index news.
        #  Backtest 19-Dec-2026: requiring the trend cut BTST losses by ~Rs15.6k over 16 sessions.)
        for idx in ["NIFTY", "SENSEX"]:
            q = spot_quotes.get(INDEX_MAP[idx], {}) if isinstance(spot_quotes, dict) else {}
            ohlc = q.get("ohlc", {}) if isinstance(q, dict) else {}
            ltp, prev_close, day_open = float(q.get("last_price", 0) or 0), float(ohlc.get("close", 0) or 0), float(ohlc.get("open", 0) or 0)
            trend = None
            if ltp > 0 and prev_close > 0 and day_open > 0:
                trend = rules.index_btst_direction((ltp - prev_close) / prev_close * 100, ltp, day_open)
            if trend is None:
                print(f"🛡️ Index Filter: Skipping {idx} BTST - no clear trend into the close.")
                continue

            idx_sentiment, idx_score = trend, max(min_score, 90)
            for item in candidates_list:
                if isinstance(item, tuple) and len(item) >= 2 and item[0].upper() == idx:
                    news_dir = "BEARISH" if "BEARISH" in item[1].upper() else "BULLISH"
                    if news_dir != trend:
                        print(f"🛡️ Index Filter: Skipping {idx} BTST - news is {news_dir} but the index trend is {trend}.")
                        idx_sentiment = None
                    elif len(item) >= 3:
                        idx_score = int(item[2])
                    break
            if idx_sentiment is None:
                continue

            res = resolve_option_candidate(
                kite, nfo_instruments, idx, idx_sentiment, is_btst=True, account_size=account_size, sentiment_score=idx_score, min_dte=min_dte, spot_quotes=spot_quotes
            )
            if res:
                if res["score"] >= min_score:
                    results.append(res)
                else:
                    print(f"⚠️ SKIPPED: {res['symbol']} {res['option_symbol']} score {res['score']} < {min_score}")

    for item in candidates_list:
        meta = None
        if isinstance(item, tuple):
            sym = item[0]
            sent = item[1]
            score = int(item[2]) if len(item) > 2 else 70
            if len(item) > 3 and isinstance(item[3], dict):
                meta = item[3]
        else:
            sym = str(item).strip()
            sent = "BULLISH"
            score = 70

        if not sym:
            continue
        if is_btst and str(sym).upper() in INDEX_MAP:
            # Index BTST is decided above (trend-gated); never re-resolve it from the news list.
            continue

        if kite is not None:
            time.sleep(0.35)

        cand = resolve_option_candidate(
            kite, nfo_instruments, sym, sent, is_btst=is_btst, account_size=account_size, sentiment_score=score, meta=meta, min_dte=min_dte, spot_quotes=spot_quotes,
            results_calendar=results_calendar,
        )
        if cand:
            if cand["score"] >= min_score:
                results.append(cand)
            else:
                print(f"⚠️ SKIPPED: {cand['symbol']} {cand['option_symbol']} score {cand['score']} < {min_score}")

    # ─── P5: SECTOR CORRELATION FILTER ───
    # Limit to max 1 position per correlated sector group
    # Sorts by score descending, keeps highest scored per sector
    if results and apply_sector_filter:
        sector_counts = {}
        filtered_results = []
        for c in sorted(results, key=lambda x: x["score"], reverse=True):
            sector_group = get_sector_group(c["symbol"])
            if sector_group and sector_counts.get(sector_group, 0) >= 1:
                print(f"🛡️ Sector Filter: Skipping {c['symbol']} ({sector_group}) - max 1 per correlated group")
                continue
            filtered_results.append(c)
            if sector_group:
                sector_counts[sector_group] = sector_counts.get(sector_group, 0) + 1
        results = filtered_results

    return results
