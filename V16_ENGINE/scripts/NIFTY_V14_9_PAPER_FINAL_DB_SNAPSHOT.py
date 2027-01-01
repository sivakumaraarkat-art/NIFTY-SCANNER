#!/usr/bin/env python3
"""
Stage 10(12): Stage 9 + conservative paper trading + robust NFO contract selection + Telegram notifications.

Features:
- Keeps Stage 9 as the stable market-information subprocess.
- Paper trading only. NO real Zerodha orders are placed.
- Conservative entry filters.
- Uses live Zerodha NIFTY 50 LTP for new entries.
- EQUAL TREATMENT for both CE (Call) and PE (Put) options:
  * BULLISH signals → Buy CE (Call options) for upside profit
  * BEARISH signals → Buy PE (Put options) for downside profit
- CSV includes entry_time, exit_time and duration_seconds.
- Recovers an unfinished OPEN paper position from the CSV after restart.
- Prevents a second position while a recovered/open position exists.
- Sends Telegram notifications for paper entry and paper exit when configured.
"""

import argparse
import sys
import csv
import json
import math
import os
import re
import shutil
import atexit
import subprocess
import threading
import time
from datetime import datetime, timedelta
import datetime as _dt  # real classes, unaffected by replay clock patches
from pathlib import Path
from zoneinfo import ZoneInfo  # Python 3.9+ for timezone support

# Windows console safety for Unicode market/Telegram diagnostics.
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from nifty_contract_selector import (
    nearest_expiry as selector_nearest_expiry,
    resolve_exact_symbol,
    select_contract,
)
from telegram_gui import get_telegram_gui
from postgres_db import PostgresDB
from replay_capture import start_capture
import v16_rules

try:
    from kiteconnect import KiteConnect  # type: ignore
except Exception:  # pragma: no cover
    KiteConnect = None  # type: ignore

_STAGE10_LOCK_HANDLE = None
_STAGE10_LOG_HANDLE = None
_STAGE10_LOG_PATH = None
_STAGE10_ORIGINAL_STDOUT = None
_STAGE10_ORIGINAL_STDERR = None


class _Stage10Tee:
    """Duplicate Stage 10 console output into the IST daily runtime log."""

    def __init__(self, original, log_handle):
        self.original = original
        self.log_handle = log_handle

    def write(self, data):
        self.original.write(data)
        self.original.flush()
        self.log_handle.write(data)
        self.log_handle.flush()

    def flush(self):
        self.original.flush()
        self.log_handle.flush()

    def isatty(self):
        return self.original.isatty()

    def fileno(self):
        return self.original.fileno()


def install_stage10_daily_logging(log_dir):
    """Create stage10_output_YYYYMMDD.log and tee stdout/stderr into it."""
    global _STAGE10_LOG_HANDLE, _STAGE10_LOG_PATH
    global _STAGE10_ORIGINAL_STDOUT, _STAGE10_ORIGINAL_STDERR

    if _STAGE10_LOG_HANDLE is not None:
        return _STAGE10_LOG_PATH

    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    date_text = datetime.now(IST).strftime("%Y%m%d")
    log_path = log_dir / f"stage10_output_{date_text}.log"
    handle = log_path.open("a", encoding="utf-8", buffering=1)

    _STAGE10_ORIGINAL_STDOUT = sys.stdout
    _STAGE10_ORIGINAL_STDERR = sys.stderr
    _STAGE10_LOG_HANDLE = handle
    _STAGE10_LOG_PATH = log_path
    sys.stdout = _Stage10Tee(_STAGE10_ORIGINAL_STDOUT, handle)
    sys.stderr = _Stage10Tee(_STAGE10_ORIGINAL_STDERR, handle)

    print(
        f"[{datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S')}] "
        f"V14.9 daily runtime log: {log_path}"
    )
    return log_path


def cleanup_old_runtime_files(project_dir, csv_path, now=None):
    """Archive generated logs and trade CSVs outside the latest five dates."""
    project_dir = Path(project_dir)
    csv_path = Path(csv_path)
    now = now or datetime.now(IST)
    cutoff_date = now.date() - timedelta(days=4)
    cutoff_timestamp = now.timestamp() - 5 * 24 * 60 * 60

    log_files = list(project_dir.glob("stage10_output_*.log"))
    log_dir = project_dir / "logs"
    if log_dir.is_dir():
        log_files.extend(log_dir.glob("*.log"))

    project_csv_dir = project_dir / "csv"
    if csv_path.parent.resolve() == project_csv_dir.resolve():
        csv_files = list(project_csv_dir.glob("*.csv"))
    else:
        csv_prefix = re.sub(r"_\d{8}$", "", csv_path.stem)
        csv_files = [
            path for path in csv_path.parent.glob("*.csv")
            if path.stem.startswith(csv_prefix)
        ]

    archive_root = project_dir / "Backup" / "runtime_archive"
    files_to_archive = [(path, "logs") for path in log_files]
    files_to_archive.extend((path, "csv") for path in csv_files)
    archived = []
    for path, category in set(files_to_archive):
        is_legacy_root_log = (
            path.parent.resolve() == project_dir.resolve()
            and path.name.startswith("stage10_output_")
        )
        date_match = re.search(r"(?<!\d)(\d{8})(?!\d)", path.stem)
        file_date = None
        if date_match:
            try:
                file_date = datetime.strptime(date_match.group(1), "%Y%m%d").date()
            except ValueError:
                pass

        try:
            is_old = (
                file_date < cutoff_date
                if file_date is not None
                else path.stat().st_mtime < cutoff_timestamp
            )
            if is_old:
                destination_dir = archive_root / category
            elif is_legacy_root_log:
                destination_dir = log_dir
            else:
                continue

            destination_dir.mkdir(parents=True, exist_ok=True)
            destination = destination_dir / path.name
            if destination.exists():
                suffix = now.strftime("%Y%m%d_%H%M%S")
                destination = destination_dir / f"{path.stem}_archived_{suffix}{path.suffix}"
                sequence = 1
                while destination.exists():
                    destination = destination_dir / (
                        f"{path.stem}_archived_{suffix}_{sequence}{path.suffix}"
                    )
                    sequence += 1
            shutil.move(str(path), str(destination))
            if is_old:
                archived.append(destination)
        except OSError as exc:
            print(f"RUNTIME ARCHIVE WARNING | {path}: {exc}", file=sys.stderr)

    return archived


def close_stage10_daily_logging():
    global _STAGE10_LOG_HANDLE, _STAGE10_LOG_PATH
    global _STAGE10_ORIGINAL_STDOUT, _STAGE10_ORIGINAL_STDERR
    handle = _STAGE10_LOG_HANDLE
    if handle is None:
        return
    try:
        if _STAGE10_ORIGINAL_STDOUT is not None:
            sys.stdout = _STAGE10_ORIGINAL_STDOUT
        if _STAGE10_ORIGINAL_STDERR is not None:
            sys.stderr = _STAGE10_ORIGINAL_STDERR
        handle.flush()
        handle.close()
    finally:
        _STAGE10_LOG_HANDLE = None
        _STAGE10_LOG_PATH = None
        _STAGE10_ORIGINAL_STDOUT = None
        _STAGE10_ORIGINAL_STDERR = None


def acquire_stage10_process_lock(lock_path):
    """Prevent two Stage 10 instances from writing the same CSV."""
    global _STAGE10_LOCK_HANDLE
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                handle.close()
                raise RuntimeError(
                    f"Another Stage 10 instance is already running (lock: {lock_path})"
                ) from exc
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                handle.close()
                raise RuntimeError(
                    f"Another Stage 10 instance is already running (lock: {lock_path})"
                ) from exc
        handle.seek(0)
        handle.truncate()
        handle.write(
            f"pid={os.getpid()}\n"
            f"started={datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S %Z')}\n"
        )
        handle.flush()
        _STAGE10_LOCK_HANDLE = handle

        def release():
            global _STAGE10_LOCK_HANDLE
            if _STAGE10_LOCK_HANDLE is None:
                return
            try:
                if os.name == "nt":
                    import msvcrt
                    _STAGE10_LOCK_HANDLE.seek(0)
                    msvcrt.locking(_STAGE10_LOCK_HANDLE.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(_STAGE10_LOCK_HANDLE.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                _STAGE10_LOCK_HANDLE.close()
            except Exception:
                pass
            _STAGE10_LOCK_HANDLE = None

        atexit.register(release)
    except Exception:
        try:
            handle.close()
        except Exception:
            pass
        raise

STAGE9_MARKER = "STAGE 9 - MARKET INFORMATION REPORT"
IST = ZoneInfo("Asia/Kolkata")  # Indian Standard Time
NFO_INSTRUMENT_CACHE = {}
NFO_CACHE_LOADED = False
MARKET_HOLIDAYS_PATH = Path(__file__).parent.parent / "market_holidays.json"
_MARKET_HOLIDAY_NAMES = None

# Strategy safety cutoffs (IST)
ENTRY_CUTOFF = (15, 20)       # no new entries at/after 15:20
FORCE_EXIT_TIME = (15, 25)    # force-close open paper trade from 15:25

# Rate-limited error logging to avoid spam while still detecting issues
_ERROR_LAST_LOG = {}  # Tracks {error_type: last_log_timestamp}
_ERROR_LOG_INTERVAL = 60  # seconds between repeated error warnings


def log_error_once(error_type, message):
    """Log an error message, but only once per LOG_INTERVAL seconds to avoid spam."""
    now = datetime.now(IST)
    last_time = _ERROR_LAST_LOG.get(error_type)

    if last_time is None or (now - last_time).total_seconds() >= _ERROR_LOG_INTERVAL:
        print(f"[{now.strftime('%H:%M:%S')}] WARNING: {message}")
        _ERROR_LAST_LOG[error_type] = now
        return True
    return False


def parse_expiry_date(value, reference_date=None):
    """Return a real calendar date for an expiry value."""
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d%b%Y", "%d%b-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    try:
        d = datetime.strptime(text, "%d%b").date()
    except ValueError:
        return None
    ref = reference_date or datetime.now(IST).date()
    candidate = d.replace(year=ref.year)
    if candidate < ref:
        candidate = candidate.replace(year=ref.year + 1)
    return candidate



def normalize_expiry(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").strftime("%d%b").upper()
    except ValueError:
        try:
            return datetime.strptime(text, "%d-%m-%Y").strftime("%d%b").upper()
        except ValueError:
            return text.upper()


def parse_float(value):
    try:
        number = float(value)
        return number if -float("inf") < number < float("inf") else None
    except (TypeError, ValueError):
        return None


# Zerodha charges for one NIFTY option round trip (buy, then sell).
# Same model as STOCK_SWING_V1_updated/src/scanners/strategy_rules.py.
OPT_BROKERAGE_PER_ORDER = 20.0
OPT_STT_SELL_PCT = 0.15        # % of sell premium
OPT_NSE_TXN_PCT = 0.03503      # % of premium turnover, both legs
OPT_SEBI_PER_CRORE = 10.0
OPT_STAMP_BUY_PCT = 0.003      # % of buy premium
OPT_GST_PCT = 18.0


def option_round_trip_charges(entry, exit_price, qty):
    """Rupee charges for buying ``qty`` at ``entry`` and selling at ``exit_price``."""
    try:
        entry, exit_price, qty = float(entry), float(exit_price), int(qty)
    except (TypeError, ValueError):
        return 0.0
    if qty <= 0 or entry <= 0:
        return 0.0
    buy_value = entry * qty
    sell_value = max(exit_price, 0.0) * qty
    turnover = buy_value + sell_value
    brokerage = OPT_BROKERAGE_PER_ORDER * (2 if sell_value > 0 else 1)
    exchange_fee = turnover * OPT_NSE_TXN_PCT / 100.0
    sebi = turnover * OPT_SEBI_PER_CRORE / 1e7
    stt = sell_value * OPT_STT_SELL_PCT / 100.0
    stamp = buy_value * OPT_STAMP_BUY_PCT / 100.0
    gst = (brokerage + exchange_fee + sebi) * OPT_GST_PCT / 100.0
    return round(brokerage + exchange_fee + sebi + stt + stamp + gst, 2)


def is_trading_day(day):
    """Weekday that is not an NSE holiday."""
    return day.weekday() < 5 and not is_nse_holiday_for_date(day)


def reload_kite_access_token(kite_client):
    """Point an existing Kite client at the token file's current token."""
    if kite_client is None:
        return False
    try:
        _, token = resolve_zerodha_credentials()
        if token and token != getattr(kite_client, "access_token", None):
            kite_client.set_access_token(token)
            return True
    except Exception as exc:
        print(f"TOKEN RELOAD FAILED | {type(exc).__name__}")
    return False


def apply_runtime_config(args):
    """Fill unspecified CLI options from the project production configuration."""
    config_path = Path(args.config_path)
    if not config_path.is_absolute():
        config_path = Path(__file__).resolve().parent.parent / config_path

    try:
        with config_path.open("r", encoding="utf-8") as fh:
            config = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unable to load production configuration {config_path}: {exc}") from exc

    if not isinstance(config, dict):
        raise ValueError(f"Production configuration must be a JSON object: {config_path}")

    trading = config.get("trading", {})
    monitoring = config.get("monitoring", {})
    stage9 = config.get("stage9", {})
    paper_trading = config.get("paper_trading", {})
    strategy = config.get("strategy", {})
    contracts = config.get("contracts", {})
    for section_name, section in (
        ("trading", trading),
        ("monitoring", monitoring),
        ("stage9", stage9),
        ("paper_trading", paper_trading),
        ("strategy", strategy),
    ):
        if not isinstance(section, dict):
            raise ValueError(f"[{section_name}] must be a JSON object in {config_path}")

    defaults = {
        "symbol": trading.get("symbol", "NIFTY"),
        "lot_size": trading.get("lot_size", 1),
        "sl_points": trading.get("sl_points", 40.0),
        "target_points": trading.get("target_points"),
        "spike_points": trading.get("spike_points", 30.0),
        "spike_window_minutes": trading.get("spike_window_minutes", 3),
        "refresh_seconds": monitoring.get("stage9_refresh_seconds", 30),
        "cycles": stage9.get("cycles", 0),
        "window": stage9.get("window", 3),
        "threshold": stage9.get("threshold", 2),
        "option_check_interval_seconds": monitoring.get("option_check_interval_seconds", 4),
        "spike_sample_interval_seconds": monitoring.get("spike_sample_interval_seconds", 2),
        "csv_path": str(paper_trading.get("csv_path", "csv/paper_trades_stage10.csv")).format(
            date=datetime.now(IST).strftime("%Y%m%d")
        ),
        "target_risk_reward": strategy.get("target_risk_reward", 1.0),
        "strong_target_risk_reward": strategy.get("strong_target_risk_reward", 2.2),
        "normal_target_risk_reward": strategy.get("normal_target_risk_reward", 1.8),
        "dynamic_target_min_points": strategy.get("dynamic_target_min_points", 20.0),
        "dynamic_target_max_points": strategy.get("dynamic_target_max_points", 60.0),
        "stagnation_minutes": strategy.get("stagnation_minutes", 60),
        "stagnation_min_profit_points": strategy.get("stagnation_min_profit_points", 3.0),
        "premium_min": contracts.get("premium_min", 110.0),
        "premium_max": contracts.get("premium_max", 220.0),
        "search_points": contracts.get("search_points", 200.0),
        "rules_version": str(strategy.get("rules_version", "v14_9")).strip().lower(),
        "include_charges": bool(paper_trading.get("include_charges", False)),
    }
    for name, value in defaults.items():
        if getattr(args, name, None) is None:
            setattr(args, name, value)

    args.config_path = config_path
    return args


def normalize_bias(value):
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if any(k in text for k in ("CAUTION", "TRAP", "CLIMAX", "REJECTION", "UNCONFIRMED")):
        return text
    if "BULL" in text:
        return "BULLISH"
    if "BEAR" in text:
        return "BEARISH"
    if "NEUT" in text:
        return "NEUTRAL"
    return text


def sanitize_passthrough_args(args):
    """Drop shell control tokens accidentally forwarded through parse_known_args()."""
    filtered_args = []
    dropped_args = []
    for arg in args:
        text = str(arg).strip()
        if text in {"2>&1", "1>&2", "2", "1", ">>&1", ">&2", "|", "||", "&&"} or ">>&" in text or text.startswith(">&"):
            dropped_args.append(arg)
            continue
        filtered_args.append(arg)

    if dropped_args:
        print(
            "Ignoring shell-only passthrough tokens:",
            " ".join(str(item) for item in dropped_args),
        )

    return filtered_args


def normalize_label(value):
    if value is None:
        return None
    return str(value).strip().upper()


def refresh_nfo_cache(kite_client):
    """Load exact NIFTY option symbols once, keyed by real expiry date + strike + type."""
    global NFO_INSTRUMENT_CACHE, NFO_CACHE_LOADED
    if kite_client is None:
        return NFO_INSTRUMENT_CACHE
    try:
        instruments = kite_client.instruments("NFO") or []
    except Exception as exc:
        print(f"[{datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S')}] WARNING: NFO cache refresh failed: {exc}")
        return NFO_INSTRUMENT_CACHE

    cache = {}
    for inst in instruments:
        if not isinstance(inst, dict) or str(inst.get("name", "")).upper() != "NIFTY":
            continue
        instrument_type = str(inst.get("instrument_type", "")).upper()
        if instrument_type not in {"CE", "PE"}:
            continue
        try:
            strike = int(float(inst.get("strike", 0)))
        except (TypeError, ValueError):
            continue
        expiry_date = parse_expiry_date(inst.get("expiry"))
        symbol = inst.get("tradingsymbol") or inst.get("trading_symbol")
        if strike <= 0 or expiry_date is None or not symbol:
            continue
        cache[(expiry_date.isoformat(), strike, instrument_type)] = str(symbol)

    if cache:
        NFO_INSTRUMENT_CACHE = cache
        NFO_CACHE_LOADED = True
    return NFO_INSTRUMENT_CACHE


def extract_price_from_line(line):
    """Legacy fallback only. New entries prefer direct live NIFTY LTP."""
    if not line:
        return None
    patterns = [
        r"(?i)\bLTP\b\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)",
        r"(?i)\bLAST\s+PRICE\b\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)",
        r"(?i)\bSPOT\b\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)",
        r"(?i)\bINDEX\b\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)",
    ]
    for pattern in patterns:
        match = re.search(pattern, line)
        if match:
            return float(match.group(1))
    return None


def load_credentials():
    """Load all credentials from single consolidated .credentials.json file."""
    base = Path(__file__).resolve().parent.parent
    creds_file = base / ".credentials.json"

    try:
        if creds_file.exists():
            with open(creds_file, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception as e:
        print(f"Warning: Could not load credentials from {creds_file}: {e}")

    return {"zerodha": {}, "telegram": {}}


def find_shared_credentials_root(base):
    candidates = (base, *base.parents)
    for candidate in candidates:
        if (candidate / ".kite_access_token").exists():
            return candidate
    for candidate in candidates:
        if (candidate / ".kite_api_key").exists():
            return candidate
    return base.parent


def resolve_zerodha_credentials():
    """Support both Kite and Zerodha credential names for compatibility."""
    base = Path(__file__).resolve().parent.parent
    creds = load_credentials()
    zerodha = creds.get("zerodha", {}) if isinstance(creds, dict) else {}

    api_key = (
        os.getenv("KITE_API_KEY")
        or os.getenv("ZERODHA_API_KEY")
        or zerodha.get("api_key")
        or zerodha.get("kite_api_key")
        or zerodha.get("zerodha_api_key")
    )
    access_token = None

    shared_root = find_shared_credentials_root(base)
    token_candidates = (
        Path("/home/ubuntu/NiftyScanner/.kite_access_token"),
        Path("D:/NiftyScanner/.kite_access_token"),
        shared_root / ".kite_access_token",
        base / ".kite_access_token",
    )
    for token_file in token_candidates:
        if not access_token and token_file.exists():
            access_token = token_file.read_text(encoding="utf-8").strip()

    access_token = (
        access_token
        or os.getenv("KITE_ACCESS_TOKEN")
        or os.getenv("ZERODHA_ACCESS_TOKEN")
        or zerodha.get("access_token")
        or zerodha.get("kite_access_token")
        or zerodha.get("zerodha_access_token")
    )

    return api_key, access_token


def create_kite_client():
    api_key, access_token = resolve_zerodha_credentials()

    if not api_key or not access_token or KiteConnect is None:
        return None

    try:
        kite = KiteConnect(api_key=api_key)
        kite.set_access_token(access_token)
        return kite
    except Exception:
        return None


def get_nifty_spot_ltp(kite_client):
    """Fetch live NIFTY 50 spot LTP with rate-limited error logging."""
    if kite_client is None:
        return None

    try:
        response = kite_client.ltp(["NSE:NIFTY 50", "NSE:NIFTY"])
    except Exception as e:
        try:
            response = kite_client.ltp(["NSE:NIFTY 50"])
        except Exception as e2:
            log_error_once("NIFTY_LTP_FETCH", f"Failed to fetch NIFTY LTP: {type(e2).__name__}")
            return None

    for symbol in ("NSE:NIFTY 50", "NSE:NIFTY"):
        data = response.get(symbol)
        if isinstance(data, dict):
            price = data.get("last_price")
            if price is not None:
                return float(price)

    for data in response.values():
        if isinstance(data, dict):
            price = data.get("last_price")
            if price is not None:
                return float(price)

    log_error_once("NIFTY_LTP_PARSE", "NIFTY LTP not found in API response")
    return None


def extract_option_metrics_from_stage8_output(output_lines, option_type):
    """Return a strike -> {ltp, oi, oi_change} map from Stage 8 output.

    Expected Stage 8 layout:
      TYPE STRIKE LTP dLTP OI dOI VOLUME ACTIVITY

    The previous implementation treated dLTP as OI and OI as dOI. This
    version maps the columns explicitly so contract ranking uses real OI/dOI.
    """
    if not output_lines:
        return {}

    option_type = str(option_type).strip().upper()
    metrics = {}
    for line in output_lines:
        if not line:
            continue
        if "TYPE" in line and "STRIKE" in line and "LTP" in line:
            continue
        if "---" in line or "===" in line:
            continue
        try:
            parts = line.split()
            if len(parts) < 7:
                continue
            line_type = parts[0].strip().upper()
            if line_type != option_type:
                continue

            strike = int(float(parts[1].strip().replace(",", "")))
            ltp = float(parts[2].strip().replace(",", ""))

            # parts[3] = dLTP, parts[4] = OI, parts[5] = dOI, parts[6] = VOLUME
            oi = 0
            if parts[4].strip() not in {"-", "--"}:
                oi = int(float(parts[4].strip().replace(",", "")))

            oi_change = 0
            if parts[5].strip() not in {"-", "--"}:
                oi_change = int(float(parts[5].strip().replace(",", "")))

            metrics[strike] = {
                "ltp": ltp,
                "oi": oi,
                "oi_change": oi_change,
            }
        except (ValueError, IndexError):
            continue
    return metrics


def select_atm_strike(
    nifty_ltp,
    kite_client=None,
    option_type="CE",
    stage8_output_lines=None,
    require_premium=False,
    min_premium=5.0,
    max_premium=25.0,
):
    """Select an exact NFO-listed strike for the nearest actual expiry.

    ``require_premium=False`` is retained for informational spike alerts.
    Trade entry calls this with ``True`` so a missing low-premium candidate
    blocks a new paper trade instead of silently selecting an unsuitable strike.
    """
    if nifty_ltp is None:
        return None

    metrics = extract_option_metrics_from_stage8_output(
        stage8_output_lines, option_type
    ) if stage8_output_lines else {}

    contract = select_contract(
        NFO_INSTRUMENT_CACHE,
        nifty_ltp=nifty_ltp,
        option_type=option_type,
        stage8_metrics=metrics,
        min_premium=min_premium,
        max_premium=max_premium,
        search_points=200.0,
        require_premium=require_premium,
    )
    if contract is None:
        return None
    return int(contract["strike"])


def is_valid_weekly_nifty_expiry(expiry_date):
    """Legacy weekday helper retained for regression tests.

    The live contract selector does NOT use this rule as the source of truth,
    because exchange holiday adjustments can move an expiry away from Tuesday.
    """
    if expiry_date is None:
        return False
    return expiry_date.weekday() == 1


def validate_weekly_nifty_expiry_for_trade(kite_client=None):
    """Validate that the selected expiry is an actual future NFO expiry.

    The NFO instrument master is authoritative. No hard Tuesday requirement is
    applied here so an exchange-adjusted holiday expiry can be accepted.
    """
    today = datetime.now(IST).date()
    if kite_client is not None and not NFO_CACHE_LOADED:
        refresh_nfo_cache(kite_client)

    expiry_date = selector_nearest_expiry(NFO_INSTRUMENT_CACHE, today=today)
    if expiry_date is None:
        return False, None, None, "No future NIFTY option expiry found in NFO instrument cache"

    if expiry_date < today:
        return False, expiry_date, expiry_date.strftime("%d%b").upper(), "Selected expiry is in the past"

    formatted = expiry_date.strftime("%d%b").upper()
    return True, expiry_date, formatted, None


def get_nearest_weekly_nifty_expiry(kite_client=None):
    """Return the nearest actual NIFTY option expiry from the NFO cache.

    Kept under the old function name for compatibility with existing Stage 10
    callers/tests. The implementation intentionally does not assume Tuesday.
    """
    if kite_client is not None and not NFO_CACHE_LOADED:
        refresh_nfo_cache(kite_client)

    expiry = selector_nearest_expiry(NFO_INSTRUMENT_CACHE)
    if expiry is None:
        return None, None
    return expiry, expiry.strftime("%d%b").upper()


def is_nifty_expiry_day(kite_client=None, current_date=None):
    """Return True only when today is the actual nearest NIFTY option expiry.

    The NFO instrument master is authoritative. This deliberately does not
    assume Tuesday because exchange holidays can move the expiry date.
    """
    today = current_date or datetime.now(IST).date()
    if kite_client is not None and not NFO_CACHE_LOADED:
        refresh_nfo_cache(kite_client)

    expiry_date = selector_nearest_expiry(NFO_INSTRUMENT_CACHE, today=today)
    return expiry_date is not None and expiry_date == today


def get_current_nifty_expiry(kite_client=None):
    expiry_date, formatted = get_nearest_weekly_nifty_expiry(kite_client)
    return formatted


def get_option_symbol(strike, option_type, expiry=None, kite_client=None):
    """Return an exact NFO trading symbol, or None if it is not listed.

    IMPORTANT: this function never guesses/constructs a symbol.
    """
    if strike is None:
        return None

    if kite_client is not None and not NFO_CACHE_LOADED:
        refresh_nfo_cache(kite_client)

    return resolve_exact_symbol(
        NFO_INSTRUMENT_CACHE, strike, option_type, expiry=expiry
    )


def get_exact_option_symbol(kite_client, strike, option_type, expiry=None):
    """Resolve an exact cached symbol; never construct a guessed symbol."""
    if kite_client is not None and not NFO_CACHE_LOADED:
        refresh_nfo_cache(kite_client)
    return resolve_exact_symbol(
        NFO_INSTRUMENT_CACHE, strike, option_type, expiry=expiry
    )


LAST_OPTION_LTP_ERROR = None  # text of the last quote failure (no secrets)
OPTION_PRICE_ALERT_AFTER = 5         # failed checks (about 20 s at 4 s polling)
OPTION_PRICE_REALERT_SECONDS = 300
STALE_PRICE_EXIT_TIME = (15, 28)     # close at last known price if quotes stay missing


def _looks_like_token_error(text):
    text = str(text or "").lower()
    return any(k in text for k in ("tokenexception", "access_token", "api_key", "403", "token"))


def get_option_ltp(kite_client, strike, option_type, stage8_output_lines=None, expiry=None):
    """Fetch live LTP only for an exact NFO-listed contract."""
    global LAST_OPTION_LTP_ERROR
    if strike is None or kite_client is None:
        return None, None

    if not NFO_CACHE_LOADED:
        refresh_nfo_cache(kite_client)

    exact_symbol = get_exact_option_symbol(
        kite_client, strike, option_type, expiry=expiry
    )
    if not exact_symbol:
        return None, None

    try:
        api_symbol = f"NFO:{exact_symbol}"
        response = kite_client.ltp([api_symbol])
        data = response.get(api_symbol, {})
        if isinstance(data, dict):
            price = data.get("last_price")
            if price is not None:
                LAST_OPTION_LTP_ERROR = None
                return exact_symbol, float(price)
        LAST_OPTION_LTP_ERROR = "NO_PRICE_IN_RESPONSE"
    except Exception as exc:
        LAST_OPTION_LTP_ERROR = f"{type(exc).__name__}: {str(exc)[:120]}"
        log_error_once(
            "OPTION_LTP_FETCH",
            f"Failed to fetch {exact_symbol} LTP: {type(exc).__name__}",
        )

    return None, None


def get_option_ltp_with_debug(kite_client, strike, option_type, expiry=None):
    """Fetch exact option LTP and return diagnostic metadata without exposing credentials."""
    if strike is None or kite_client is None:
        return None, None, "NO_CLIENT_OR_STRIKE"

    if not NFO_CACHE_LOADED:
        refresh_nfo_cache(kite_client)

    exact_symbol = get_exact_option_symbol(
        kite_client, strike, option_type, expiry=expiry
    )
    if not exact_symbol:
        return None, None, "EXACT_SYMBOL_NOT_FOUND"

    try:
        api_symbol = f"NFO:{exact_symbol}"
        response = kite_client.ltp([api_symbol])
        data = response.get(api_symbol, {})
        if isinstance(data, dict):
            price = data.get("last_price")
            if price is not None:
                return exact_symbol, float(price), "LIVE_API"
            return exact_symbol, None, "NO_LAST_PRICE"
        return exact_symbol, None, "INVALID_API_PAYLOAD"
    except Exception as exc:
        return exact_symbol, None, f"API_ERROR:{type(exc).__name__}"


def extract_ltp_from_stage8_output(output_lines, strike, option_type):
    """
    Parse Stage 8 output to find option LTP.

    Format:
      TYPE   STRIKE        LTP       dLTP             OI            dOI       VOLUME ACTIVITY
      CE    24300     114.10      +0.60     10,519,340             +0     74,014,720 NO CLEAR CHANGE

    Returns: LTP value or None if not found
    """
    if not output_lines or strike is None or not option_type:
        return None

    strike_str = str(int(strike))
    option_type_clean = option_type.strip().upper()

    # Search for the pattern in output lines
    for i, line in enumerate(output_lines):
        # Skip header lines
        if "TYPE" in line and "STRIKE" in line and "LTP" in line:
            continue
        if "---" in line or "===" in line:
            continue
        if not line.strip():
            continue

        # Try to parse the line
        parts = line.split()
        if len(parts) >= 4:  # Minimum: TYPE, STRIKE, LTP, dLTP
            try:
                line_type = parts[0].strip().upper()
                line_strike = parts[1].strip()
                line_ltp = parts[2].strip().replace(",", "")

                # Match strike and type
                if line_strike == strike_str and line_type == option_type_clean:
                    # Try to parse LTP
                    ltp_value = float(line_ltp)
                    if ltp_value > 0:  # Sanity check
                        return ltp_value
            except (ValueError, IndexError):
                continue

    return None


# ---------------------------------------------------------------------------
# Stage 9 parsing / entry rules
# ---------------------------------------------------------------------------

def _load_market_holidays():
    """Load the exchange holiday names from the shared data file once."""
    global _MARKET_HOLIDAY_NAMES
    if _MARKET_HOLIDAY_NAMES is not None:
        return _MARKET_HOLIDAY_NAMES

    try:
        with MARKET_HOLIDAYS_PATH.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        _MARKET_HOLIDAY_NAMES = {}
        return _MARKET_HOLIDAY_NAMES

    holidays = payload.get("holidays", []) if isinstance(payload, dict) else []
    _MARKET_HOLIDAY_NAMES = {
        str(item.get("date")): str(item.get("name", "NSE HOLIDAY"))
        for item in holidays
        if isinstance(item, dict) and item.get("date")
    }
    return _MARKET_HOLIDAY_NAMES


def holiday_calendar_warning(year=None):
    """B9: text of a warning when the holiday file is unusable for `year`."""
    year = int(year or datetime.now(IST).year)
    try:
        with MARKET_HOLIDAYS_PATH.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return f"HOLIDAY FILE MISSING: {MARKET_HOLIDAYS_PATH.name}; exchange holidays will be treated as trading days"
    except (OSError, json.JSONDecodeError) as exc:
        return f"HOLIDAY FILE UNREADABLE ({type(exc).__name__}); exchange holidays will be treated as trading days"
    holidays = payload.get("holidays", []) if isinstance(payload, dict) else []
    if not any(str(item.get("date", "")).startswith(f"{year}-") for item in holidays if isinstance(item, dict)):
        return (f"HOLIDAY FILE HAS NO {year} DATES: add the NSE {year} holiday circular to "
                f"{MARKET_HOLIDAYS_PATH.name}; until then holidays count as trading days")
    return None


def get_nse_holiday_name(day):
    """Return the configured NSE holiday name for a date, if any."""
    if day is None:
        return None
    return _load_market_holidays().get(day.isoformat())


def is_nse_holiday_for_date(day):
    """Return True when the shared NSE holiday data marks the date closed."""
    return get_nse_holiday_name(day) is not None


def is_strategy_entry_allowed(current_time=None):
    """Return True only while new paper entries are permitted."""
    now = current_time or datetime.now(IST)
    if now.weekday() >= 5 or is_nse_holiday_for_date(now.date()):
        return False
    return (9, 15) <= (now.hour, now.minute) < ENTRY_CUTOFF


def is_force_exit_time_reached(current_time=None):
    """Return True from 15:25 IST onward on an NSE trading day."""
    now = current_time or datetime.now(IST)
    if now.weekday() >= 5 or is_nse_holiday_for_date(now.date()):
        return False
    return (now.hour, now.minute) >= FORCE_EXIT_TIME


def is_spike_monitoring_allowed(current_time=None):
    """Return True only during the strategy's live spike-monitoring window."""
    now = current_time or datetime.now(IST)
    if now.weekday() >= 5 or is_nse_holiday_for_date(now.date()):
        return False

    current_hm = (now.hour, now.minute)
    market_open = (9, 15)

    # Spike alerts are strategy signals, so never emit them before the
    # official market open or from/after the 15:25 strategy cutoff.
    return market_open <= current_hm < FORCE_EXIT_TIME


def is_market_hours():
    """Check if current time is within NSE NIFTY market hours in IST."""
    now = datetime.now(IST)

    if is_nse_holiday_for_date(now.date()):
        return False

    weekday = now.weekday()  # 0=Monday, 6=Sunday
    if weekday >= 5:  # Saturday or Sunday
        return False

    hour, minute = now.hour, now.minute
    market_open = (9, 15)
    market_close = (15, 40)  # F&O options close at 3:40 PM
    current_time = (hour, minute)

    if current_time < market_open:
        return False
    if current_time >= market_close:
        return False

    return True


def evaluate_pcr_support(bias, pcr):
    """Return (supports_entry, reason) using one consistent PCR rule for entry decisions."""
    bias = normalize_bias(bias)
    pcr_value = parse_float(pcr)
    if bias not in ("BULLISH", "BEARISH") or pcr_value is None:
        return True, "PCR not applicable"

    # Expanded dynamic PCR thresholds for Indian Index Options:
    # 0.65+ allows Short-Covering Bullish Squeezes
    # Up to 1.35 allows Long-Unwinding Bearish Cascades
    if bias == "BULLISH":
        if pcr_value < 0.65:
            return False, f"PCR={pcr_value:.2f} is below 0.65 threshold (extreme call resistance)"
        return True, f"PCR={pcr_value:.2f} supports bullish entry (momentum/squeeze zone)"

    if pcr_value > 1.35:
        return False, f"PCR={pcr_value:.2f} is above 1.35 threshold (extreme put support)"
    return True, f"PCR={pcr_value:.2f} supports bearish entry (unwinding zone)"


def evaluate_near_strike_support(bias, nifty_ltp, stage8_output_lines):
    """Check that the local ATM option structure agrees with the bias."""
    bias = normalize_bias(bias)
    spot = parse_float(nifty_ltp)
    if bias not in ("BULLISH", "BEARISH") or spot is None:
        return False, "Near-strike check requires a directional bias and spot"

    atm = int(math.floor((spot + 25.0) / 50.0) * 50)
    required_strikes = {atm - 50, atm, atm + 50}
    ce_metrics = extract_option_metrics_from_stage8_output(stage8_output_lines, "CE")
    pe_metrics = extract_option_metrics_from_stage8_output(stage8_output_lines, "PE")
    if not required_strikes.issubset(ce_metrics) or not required_strikes.issubset(pe_metrics):
        missing = sorted(
            strike for strike in required_strikes
            if strike not in ce_metrics or strike not in pe_metrics
        )
        return False, f"Near-strike data incomplete around ATM {atm}: missing {missing}"

    if bias == "BULLISH":
        support_oi = pe_metrics[atm]["oi"]
        opposing_oi = max(ce_metrics[atm]["oi"], ce_metrics[atm + 50]["oi"])
        direction = "bullish"
    else:
        support_oi = ce_metrics[atm]["oi"]
        opposing_oi = max(pe_metrics[atm]["oi"], pe_metrics[atm - 50]["oi"])
        direction = "bearish"

    if opposing_oi <= 0:
        return False, f"Near-strike {direction} comparison has no opposing OI"
    ratio = support_oi / opposing_oi
    if ratio < 0.60:
        return False, (
            f"Near-strike structure contradicts {direction} bias: "
            f"support OI={support_oi:,}, opposing OI={opposing_oi:,}, ratio={ratio:.2f}"
        )

    return True, (
        f"Near-strike {direction} structure supported around ATM {atm}: "
        f"support OI={support_oi:,}, opposing OI={opposing_oi:,}, ratio={ratio:.2f}"
    )


def evaluate_entry_gate(report):
    """Return eligibility and the first precise failed entry condition."""
    if not isinstance(report, dict):
        return (False, "INVALID_REPORT")

    bias = normalize_bias(report.get("aggregated_bias"))
    if bias not in ("BULLISH", "BEARISH"):
        return (False, "NON_DIRECTIONAL_BIAS")

    consistency = normalize_label(report.get("bias_consistency"))
    if consistency not in ("CONFIRMED", "STRONG"):
        return (False, "BIAS_NOT_CONFIRMED")

    confidence = normalize_label(report.get("confidence"))
    if confidence not in ("MEDIUM", "HIGH", "STRONG"):
        return (False, "CONFIDENCE_BELOW_MEDIUM")

    quality = normalize_label(report.get("signal_quality"))
    if quality not in ("MODERATE", "MEDIUM", "HIGH", "STRONG"):
        return (False, "QUALITY_NOT_CONFIRMED")

    volume = normalize_label(report.get("volume_status"))
    if volume not in ("NORMAL", "HIGH", "STRONG"):
        return (False, "VOLUME_NOT_CONFIRMED")

    volume_ratio = parse_float(report.get("volume_ratio"))
    if volume_ratio is None:
        return (False, "VOLUME_RATIO_UNAVAILABLE")
    if volume_ratio is not None and (volume_ratio < 0.70 or volume_ratio > 4.50):
        # volume_ratio > 4.50 is an unsustainable volume climax / liquidation spike
        return (False, "VOLUME_RATIO_OUT_OF_RANGE")

    technical_bias = normalize_bias(report.get("technical_bias"))
    if technical_bias != bias:
        return (False, "TECHNICAL_BIAS_MISMATCH")

    raw_tech_bias = normalize_label(report.get("technical_bias"))
    if raw_tech_bias and any(bad in raw_tech_bias for bad in ("CAUTION", "TRAP", "CLIMAX", "REJECTION", "UNCONFIRMED")):
        return (False, "TECHNICAL_CAUTION")

    raw_final_bias = normalize_label(report.get("final_bias"))
    if raw_final_bias and any(bad in raw_final_bias for bad in ("CAUTION", "NEUTRAL", "CLIMAX", "TRAP", "REJECTION", "UNCONFIRMED")):
        return (False, "FINAL_BIAS_CAUTION")

    if parse_float(report.get("pcr")) is None:
        return (False, "PCR_UNAVAILABLE")

    pcr_supported, _ = evaluate_pcr_support(bias, report.get("pcr"))
    if not pcr_supported:
        return (False, "PCR_CONTRADICTS_DIRECTION")

    return (True, "ENTRY_GATE_CLEAR")


def evaluate_mode_entry_gate(report, entry_mode="NORMAL"):
    """Keep NORMAL confirmation strict without disabling qualified SCALP setups."""
    allowed, reason = evaluate_entry_gate(report)
    if not allowed:
        return allowed, reason
    if entry_mode == "SCALP":
        # Call only after _v148_select_entry_mode confirms the scalp setup.
        return True, "SCALP_ENTRY_GATE_CLEAR"
    if entry_mode != "NORMAL":
        return False, "UNKNOWN_ENTRY_MODE"
    if normalize_label(report.get("confidence")) not in ("HIGH", "STRONG"):
        return False, "NORMAL_CONFIDENCE_NOT_STRONG"
    if normalize_label(report.get("signal_quality")) not in ("HIGH", "STRONG"):
        return False, "NORMAL_QUALITY_NOT_STRONG"
    if normalize_label(report.get("volume_status")) not in ("HIGH", "STRONG"):
        return False, "NORMAL_VOLUME_NOT_HIGH"
    ratio = parse_float(report.get("volume_ratio"))
    if ratio is None or not 1.25 <= ratio <= 4.50:
        return False, "NORMAL_VOLUME_RATIO_OUT_OF_RANGE"
    return True, "NORMAL_ENTRY_GATE_CLEAR"


def should_open_trade(report):
    """Compatibility wrapper for NORMAL entry eligibility."""
    return evaluate_mode_entry_gate(report)[0]


def is_stage9_report_end(line, stage9_block):
    """Return True only when the Stage 9 report has reached its closing separator."""
    if not stage9_block or stage9_block[-1] != line:
        return False
    if not line.startswith("="):
        return False

    block_text = "\n".join(stage9_block).upper()
    return (
        "PREVIOUS STAGE 9" in block_text
        and "CURRENT STAGE 9" in block_text
        and "CHANGE" in block_text
    )


def parse_stage9_block(lines):
    data = {
        "aggregated_bias": None,
        "bias_consistency": None,
        "final_bias": None,
        "technical_bias": None,
        "confidence": None,
        "signal_quality": None,
        "volume_status": None,
        "volume_ratio": None,
        "pcr": None,
        "current_price": None,
    }

    for raw in lines:
        line = raw.strip()
        if not line:
            continue

        if line.startswith("AGGREGATED BIAS"):
            _, _, remainder = line.partition(":")
            data["aggregated_bias"] = normalize_bias(remainder.strip())

        elif line.startswith("BIAS CONSISTENCY"):
            _, _, remainder = line.partition(":")
            value = remainder.strip()
            if value:
                value = value.split("(", 1)[0].strip()
                data["bias_consistency"] = value.upper()

        elif line.startswith("FINAL BIAS"):
            _, _, remainder = line.partition(":")
            # Preserve CAUTION text; do not normalize this field.
            data["final_bias"] = remainder.strip()

        elif line.startswith("TECHNICAL BIAS"):
            _, _, remainder = line.partition(":")
            data["technical_bias"] = normalize_bias(remainder.strip())

        elif line.startswith("PATTERN STATUS"):
            _, _, remainder = line.partition(":")
            data["pattern_status"] = remainder.strip()

        elif line.startswith("LATEST CONFIDENCE"):
            _, _, remainder = line.partition(":")
            data["confidence"] = remainder.strip()

        elif line.startswith("LATEST QUALITY"):
            _, _, remainder = line.partition(":")
            data["signal_quality"] = remainder.strip()

        elif line.startswith("LATEST VOLUME RATIO"):
            _, _, remainder = line.partition(":")
            data["volume_ratio"] = remainder.strip()

        elif line.startswith("LATEST VOLUME"):
            _, _, remainder = line.partition(":")
            data["volume_status"] = remainder.strip()

        elif line.startswith("PCR"):
            _, _, remainder = line.partition(":")
            parsed = parse_float(remainder.strip())
            if parsed is not None:
                data["pcr"] = parsed

        price = extract_price_from_line(line)
        if price is not None:
            data["current_price"] = price

    return data


# ---------------------------------------------------------------------------
# Paper trading
# ---------------------------------------------------------------------------

CSV_HEADERS = [
    "timestamp",
    "trade_id",
    "event",
    "instrument",
    "underlying",
    "strike",
    "option_type",
    "option_symbol",
    "side",
    "entry_time",
    "exit_time",
    "duration_seconds",
    "option_entry_ltp",
    "option_exit_ltp",
    "pnl",
    "stop_loss",
    "target",
    "reason",
    "market_bias",
    "bias_consistency",
    "confidence",
    "signal_quality",
    "volume_status",
    "pcr",
    "spike_detected",
    "spike_direction",
    "spike_points",
    "spike_window_minutes",
    "notes",
]


class PaperTradeManager:
    def __init__(
        self,
        instrument,
        lot_size,
        reference_price,
        sl_points,
        target_points,
        csv_path,
        spike_points=30,
        spike_window_minutes=3,
        telegram_gui=None,
        postgres_db=None,
        session_id=None,
    ):
        self.position_lock = threading.RLock()
        self.telegram_gui = telegram_gui or get_telegram_gui()
        self.db = postgres_db
        self.session_id = session_id
        self.instrument = instrument
        self.lot_size = max(1, int(lot_size))
        self.include_charges = False  # set from paper_trading.include_charges
        self.reference_price = (
            parse_float(reference_price)
            if reference_price is not None
            else None
        )
        # Spike detection configuration
        self.spike_points = float(spike_points)
        self.spike_window_minutes = int(spike_window_minutes)
        self.price_history = []  # List of (timestamp, nifty_ltp) tuples
        self.spike_active = False  # Current spike episode is active
        self.spike_start_price = None  # Starting price when spike window begins
        # Re-arm only after the move has materially retraced, preventing
        # duplicate alerts from the same spike episode.
        self.spike_rearm_points = max(10.0, self.spike_points * 0.50)
        self.spike_direction = None
        self.spike_extreme_price = None  # Actual peak/low that must retrace before re-arm

        # PRE-SPIKE WATCH: early momentum alert before the confirmed spike.
        # Default is 50% of the confirmed threshold (30 -> 15 points).
        self.pre_spike_points = max(10.0, self.spike_points * 0.50)
        self.pre_spike_rearm_points = max(5.0, self.pre_spike_points * 0.50)
        self.pre_spike_active = False
        self.pre_spike_direction = None
        self.pre_spike_extreme_price = None
        self.pre_spike_episode_id = None
        self.pre_spike_alert_written = False
        self.pre_spike_anchor_price = None
        self.pre_spike_last_price = None
        self.pre_spike_last_alert_ts = None
        self.last_pre_spike_alert_time = None
        self.last_pre_spike_alert_direction = None
        self.last_pre_spike_alert_by_direction = {}
        self.last_spike_alert_time = None
        self.last_spike_alert_direction = None
        self.sl_points = parse_float(sl_points) if sl_points is not None else None
        self.target_points = (
            parse_float(target_points) if target_points is not None else None
        )
        self.target_risk_reward = 1.0
        self.strong_target_risk_reward = 2.2
        self.normal_target_risk_reward = 1.8
        # Prefer liquid, near-money contracts over low-premium far-OTM options.
        self.normal_min_premium = 100.0
        self.normal_max_premium = 150.0
        self.normal_search_points = 150.0
        self.normal_max_strike_distance_points = 100.0
        self.dynamic_target_min_points = 20.0
        self.dynamic_target_max_points = 60.0
        self.stagnation_minutes = 20
        self.stagnation_min_profit_points = 3.0
        self.csv_path = Path(csv_path)

        self.position = None
        self.entry_price = None
        self.entry_time = None
        self.stop_loss = None
        self.target = None
        self.original_signal = None
        self.trade_count = 0
        self.daily_pnl = 0.0
        self.pnl_closed_trades = 0
        self.pnl_winners = 0
        self.pnl_losers = 0
        self.pnl_gross_profit = 0.0
        self.pnl_gross_loss = 0.0
        self.pnl_closed = 0.0
        self.pnl_open = 0.0
        self.pnl_net = 0.0
        self.last_report_bias = None
        self.last_report_snapshot = {}
        self.last_trade_exit = None
        self.last_exit_timestamp = None  # V14.9: loss cooldown anchor
        self.exit_cooldown_seconds = 900  # V14.9: standard 15-minute loss cooldown (overridden to 300s in production_config)
        self.v149_daily_realized_r = 0.0
        self.v149_consecutive_losses = 0
        self.v149_trading_locked = False
        self.v149_lock_reason = None
        self.v149_daily_loss_r_limit = 2.0
        self.v149_max_consecutive_losses = 2
        # Rule set switch: "v14_9" (original rules) or "v16" (v16_rules.py).
        self.rules_version = "v14_9"
        self.v16_expiry_day = False
        # V14.9 controlled scalp safeguards.  These never bypass the normal
        # Stage 9 and breakout gates; they only select a faster
        # management profile after those gates have already passed.
        self.entry_mode = "NORMAL"
        self.entry_reason = ""
        self.scalp_max_hold_minutes = 12
        self.scalp_min_progress_points = 3.0
        self.scalp_reversal_confirmations = 2
        self.scalp_reversal_count = 0
        self.stage9_report_sequence = 0
        self.last_scalp_reversal_report_sequence = None
        self.v149_context_exit_count = 0
        self.v149_context_exit_report_sequence = None
        self.option_price_fail_count = 0
        self.option_price_fail_since = None
        self.option_price_last_alert = None
        self.pending_journal_rows = []
        self._last_saved_trade_state = None
        self.last_spike_notified_time = None
        self.last_spike_notified_direction = None
        self.contract_reentry_cooldown_seconds = 900
        self.last_entry_by_contract = {}
        self.last_rejection_key = None
        self.last_rejection_time = None
        self.trade_prefix = datetime.now(IST).strftime("%Y%m%d")
        self.trade_id = 0
        self.current_trade_id = None

        # NEW: Option-specific fields
        self.option_strike = None
        self.option_type = None
        self.option_symbol = None
        self.option_expiry_date = None
        self.nifty_ltp_at_entry = None

        # NEW: Fast monitoring state (3-5 second checks independent of 30s Stage 9 refresh)
        self.last_option_check_time = None
        self.option_check_interval_seconds = 4  # Check every 4 seconds
        self.last_spike_sample_time = None
        self.spike_sample_interval_seconds = 2  # Sample spikes every 2 seconds

        # NEW: NFO instrument cache to avoid repeated scans
        self.nfo_instrument_cache = {}  # {(expiry_date, strike, type): symbol}

        # NEW: Track trade entry date for Friday-to-Monday recovery guard
        self.trade_entry_date = None

        # NEW: Track last observed option LTP for market-close exit
        self.last_option_ltp = None
        self.last_option_ltp_time = None

        # V11 intelligent risk-management state
        self.v11_entry_nifty = None
        self.v11_recent_nifty = []
        self.v14_session_nifty = []
        self.v11_peak_option = None
        self.v11_trailing_active = False
        self.v11_trailing_sl = None
        self.v11_emergency_sl = None
        self.v11_trailing_trigger = 15.0
        self.v11_trailing_distance = 10.0
        self.v11_profit_lock_points = 5.0
        self.v11_structure_break_count = 0

        # V14 intelligent risk engine: market-structure SL + confirmation +
        # capped emergency protection + profit-lock/trailing.
        self.v14_entry_nifty = None
        self.v14_support = None
        self.v14_resistance = None
        self.v14_last_telegram_support = None
        self.v14_last_telegram_resistance = None
        self.v14_sr_update_points = 10.0
        self.v14_structure_lookback_minutes = 10
        self.v14_structure_min_range_points = 10.0
        self.v14_initial_risk_points = None
        self.v14_emergency_sl = None
        self.v14_structure_break_count = 0
        self.v14_option_weak_count = 0
        self.v14_peak_option = None
        self.v14_trailing_active = False
        self.v14_trailing_sl = None
        self.v14_last_notified_trailing_sl = None
        self.v14_breakeven_active = False
        self.v14_tier1_active = False
        self.v14_tier2_active = False
        self.v14_tier1_trigger = 10.0      # Tier 1: +10 pts gain -> Lock Entry + 4 pts
        self.v14_tier1_lock_points = 4.0
        self.v14_tier2_trigger = 18.0      # Tier 2: +18 pts gain -> Lock Entry + 10 pts
        self.v14_tier2_lock_points = 10.0
        self.v14_tier3_trigger = 28.0      # Tier 3: +28 pts gain -> Trail 10 pts behind peak
        self.v14_entry_grace_seconds = 45
        self.v14_structure_buffer = 5.0
        self.v14_structure_confirmations = 2
        self.v14_option_weak_points = 8.0
        # V14.9 hard risk ceilings and anti-whipsaw noise buffers.
        self.v149_normal_max_risk_points = 12.0
        self.v149_normal_min_risk_points = 8.0
        self.v149_scalp_max_risk_points = 8.0
        self.v149_scalp_min_risk_points = 4.0
        self.v149_emergency_max_risk_points = 15.0
        self.v14_emergency_cap_points = 15.0
        self.v14_sl_noise_buffer = 4.0
        self.stopped_out_contracts = set()
        self.v14_sl_confirmations_required = 3
        self.v14_sl_breach_count = 0
        self.v14_breakeven_trigger = 10.0
        self.v14_profit_lock_points = 10.0
        self.v14_trailing_trigger = 28.0
        self.v14_trailing_distance = 10.0
        self.v14_trailing_notify_step_points = 2.0
        self.v14_last_notified_trailing_sl = None
        self.v14_option_history = []

        # V14.9 consolidation -> breakout gate. A raw spike is informational;
        # after a recent spike, an entry requires a confirmed break of the
        # established intraday range in the same direction.
        self.v14_consolidation_window_minutes = 10
        self.v14_consolidation_min_minutes = 6
        self.v14_consolidation_max_range_pct = 0.0035
        self.v14_breakout_buffer_points = 5.0
        self.v14_breakout_confirmations_required = 2
        self.v14_spike_entry_window_minutes = 15
        self.v14_breakout_confirm_count = 0
        self.v14_breakout_confirm_direction = None
        self.v14_breakout_notified_episode = None
        self.v14_breakout_gate_consumed = False

        self.csv_path.parent.mkdir(parents=True, exist_ok=True)

        if not self.csv_path.exists():
            self._create_csv()
        else:
            self._ensure_csv_header()
            self._initialize_trade_id_from_csv()
            self._recover_open_position()

        self.reconcile_pnl_from_csv()

    def _create_csv(self):
        with self.csv_path.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(CSV_HEADERS)

    def _ensure_csv_header(self):
        """Create or migrate the CSV without silently risking history loss."""
        try:
            with self.csv_path.open("r", newline="", encoding="utf-8") as fh:
                reader = csv.reader(fh)
                header = next(reader, [])
        except Exception:
            header = []

        if header == CSV_HEADERS:
            return

        backup = self.csv_path.with_name(
            f"{self.csv_path.stem}_legacy_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        )
        try:
            if self.csv_path.exists():
                self.csv_path.rename(backup)
                print(f"Legacy CSV moved to: {backup}")
        except Exception as exc:
            raise RuntimeError(
                f"Cannot safely migrate CSV; refusing to overwrite trade history: {exc}"
            ) from exc

        self._create_csv()

    def _initialize_trade_id_from_csv(self):
        try:
            with self.csv_path.open("r", newline="", encoding="utf-8") as fh:
                reader = csv.DictReader(fh)
                latest_number = 0

                for row in reader:
                    trade_id = (row.get("trade_id") or "").strip()
                    if not trade_id:
                        continue

                    if trade_id.startswith(f"{self.trade_prefix}-"):
                        try:
                            number = int(trade_id.split("-")[-1])
                            latest_number = max(latest_number, number)
                        except ValueError:
                            continue

                self.trade_id = latest_number

        except Exception:
            self.trade_id = 0

    @staticmethod
    def _parse_timestamp(value):
        if not value:
            return None
        try:
            # Try standard format first
            return datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass

        try:
            # Try ISO format with timezone
            # Handle "2026-08-14T13:06:40.021748+05:30" format
            from datetime import datetime as dt
            # Remove timezone info for parsing
            value_str = value.strip()
            if '+' in value_str:
                value_str = value_str.split('+')[0]
            elif value_str.count('-') > 2:  # More than 2 dashes means there's a timezone
                # Handle formats like 2026-08-14T13:06:40.021748-05:30
                parts = value_str.rsplit('-', 1)
                value_str = parts[0] if len(parts) == 2 and ':' in parts[1] else value_str

            # Try with microseconds
            if '.' in value_str:
                return datetime.strptime(value_str, "%Y-%m-%dT%H:%M:%S.%f")
            else:
                return datetime.strptime(value_str, "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None

    def _restore_session_protection(self, rows):
        """Rebuild today's loss limits from persisted OPEN/CLOSE events.

        Deduplicate terminal events by trade ID. Use original OPEN risk, not a
        trailing stop recorded at exit. A triggered lock stays latched today.
        """
        today = datetime.now(IST).date()
        opens = {}
        closes = {}
        for index, row in enumerate(rows):
            trade_id = str(row.get("trade_id") or "").strip()
            if not trade_id:
                continue
            event = str(row.get("event") or "").strip().upper()
            if event == "OPEN":
                opens[trade_id] = row
            elif event == "CLOSE":
                timestamp = self._parse_timestamp(row.get("exit_time") or row.get("timestamp"))
                if timestamp is not None and timestamp.date() == today:
                    closes.setdefault(trade_id, (timestamp, index, row))

        for timestamp, _, row in sorted(closes.values(), key=lambda item: (item[0], item[1])):
            opening = opens.get(str(row.get("trade_id") or "").strip(), {})
            entry = parse_float(row.get("option_entry_ltp"))
            exit_price = parse_float(row.get("option_exit_ltp"))
            side = normalize_label(row.get("side") or opening.get("side"))
            notes = str(opening.get("notes") or "")
            match = re.search(r"(?:^|;\s*)INITIAL_SL_POINTS=([^;]+)", notes)
            risk = parse_float(match.group(1)) if match else None
            if risk is None or risk <= 0:
                initial_stop = parse_float(opening.get("stop_loss"))
                initial_entry = parse_float(opening.get("option_entry_ltp"))
                if initial_stop is not None and initial_entry is not None:
                    risk = abs(initial_entry - initial_stop)
            if entry is None or exit_price is None or side not in ("LONG", "SHORT"):
                self.v149_trading_locked = True
                self.v149_lock_reason = "RECOVERY_INCOMPLETE_TRADE_DATA"
                continue
            points = exit_price - entry if side == "LONG" else entry - exit_price
            if points < 0:
                self.v149_consecutive_losses += 1
                self.last_exit_timestamp = timestamp.replace(tzinfo=IST)
            else:
                self.v149_consecutive_losses = 0
                self.last_exit_timestamp = None
            if risk is None or risk <= 0:
                self.v149_trading_locked = True
                self.v149_lock_reason = "RECOVERY_INITIAL_RISK_UNAVAILABLE"
            else:
                self.v149_daily_realized_r += points / risk
            if not self.v149_trading_locked:
                if self.v149_consecutive_losses >= self.v149_max_consecutive_losses:
                    self.v149_trading_locked = True
                    self.v149_lock_reason = "V14.9_TWO_CONSECUTIVE_LOSSES"
                elif self.v149_daily_realized_r <= -abs(self.v149_daily_loss_r_limit):
                    self.v149_trading_locked = True
                    self.v149_lock_reason = "V14.9_DAILY_MINUS_2R"

    def _recover_open_position(self):
        """
        Recover the latest OPEN event that has no corresponding CLOSE.
        This prevents a second position after a restart.
        """
        try:
            with self.csv_path.open("r", newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
        except Exception as exc:
            print(f"Position recovery skipped: {exc}")
            return

        self._restore_session_protection(rows)

        for row in rows:
            if (row.get("event") or "").strip().upper() != "OPEN":
                continue
            entry_timestamp = self._parse_timestamp(
                row.get("entry_time") or row.get("timestamp")
            )
            strike = parse_float(row.get("strike"))
            option_type = (row.get("option_type") or "").strip().upper()
            if (
                entry_timestamp is None
                or entry_timestamp.date() != datetime.now(IST).date()
                or strike is None
                or option_type not in ("CE", "PE")
            ):
                continue
            contract_key = (option_type, int(strike))
            previous = self.last_entry_by_contract.get(contract_key)
            if previous is None or entry_timestamp > previous.replace(tzinfo=None):
                self.last_entry_by_contract[contract_key] = entry_timestamp.replace(tzinfo=IST)

        events = {}

        for row in rows:
            trade_id = (row.get("trade_id") or "").strip()
            if not trade_id:
                continue
            events.setdefault(trade_id, []).append(row)

        candidates = []

        for trade_id, trade_rows in events.items():
            has_open = any((r.get("event") or "").upper() == "OPEN" for r in trade_rows)
            terminal_events = {"CLOSE", "CANCEL", "EXPIRED"}
            has_terminal = any((r.get("event") or "").upper() in terminal_events for r in trade_rows)

            if not has_open or has_terminal:
                continue

            open_rows = [
                r for r in trade_rows
                if (r.get("event") or "").upper() == "OPEN"
            ]
            if not open_rows:
                continue

            open_row = open_rows[-1]
            timestamp = self._parse_timestamp(open_row.get("entry_time") or open_row.get("timestamp"))
            candidates.append((timestamp or datetime.min, trade_id, open_row))

        if not candidates:
            return

        _, trade_id, row = max(candidates, key=lambda item: item[0])

        side = normalize_label(row.get("side"))
        entry_price = parse_float(row.get("option_entry_ltp")) or parse_float(row.get("entry_price"))
        stop_loss = parse_float(row.get("stop_loss"))
        target = parse_float(row.get("target"))
        entry_time = row.get("entry_time") or row.get("timestamp")
        signal = normalize_bias(row.get("market_bias"))

        # NEW: Recover option-specific fields
        strike = parse_float(row.get("strike"))
        option_type = (row.get("option_type") or "").strip().upper()
        option_symbol = (row.get("option_symbol") or "").strip()

        if side not in ("LONG", "SHORT") or entry_price is None:
            print(f"Could not safely recover open trade {trade_id}; ignoring it.")
            return

        entry_date = self._parse_timestamp(entry_time)
        if entry_date is not None and entry_date.date() != datetime.now(IST).date():
            print(
                f"[{self._now()}] RECOVERY SKIPPED | stale open trade {trade_id} "
                f"from {entry_date.date()} | today={datetime.now(IST).date()} | "
                f"Logging EXPIRED event"
            )
            # Preserve option details before logging EXPIRED
            self.option_strike = int(strike) if strike else None
            self.option_type = option_type
            self.option_symbol = option_symbol

            saved = self._read_trade_state(trade_id) or {}
            last_price = parse_float(saved.get("last_option_ltp"))
            stale_exit, stale_pnl, stale_note = "", "", ""
            if last_price is not None and entry_price is not None:
                stale_exit = last_price
                stale_pnl = round((last_price - entry_price) * self.lot_size, 2)
                stale_note = f"; MARKED_AT_LAST_KNOWN_PRICE={last_price:.2f}"
            self._clear_trade_state()

            self._log_event(
                "EXPIRED",
                (row.get("side") or "").strip().upper(),
                parse_float(row.get("option_entry_ltp")) or parse_float(row.get("entry_price")),
                stale_exit,
                stale_pnl,
                parse_float(row.get("stop_loss")),
                parse_float(row.get("target")),
                "STALE_POSITION_PREVIOUS_TRADING_DAY",
                row.get("market_bias") or "",
                row.get("bias_consistency") or "",
                row.get("confidence") or "",
                row.get("signal_quality") or "",
                row.get("volume_status") or "",
                row.get("pcr") or "",
                f"Trade from {entry_date.date()} not carried forward to {datetime.now(IST).date()}{stale_note}",
                trade_id=trade_id,
                entry_time=entry_time,
            )
            return

        self.position = side
        self.entry_price = entry_price
        self.entry_time = entry_time
        self.stop_loss = stop_loss
        self.target = target
        self.original_signal = signal
        self.current_trade_id = trade_id
        self.trade_entry_date = entry_date.date() if entry_date is not None else datetime.now(IST).date()

        notes = str(row.get("notes") or "")
        mode_match = re.search(r"(?:^|;\s*)ENTRY_MODE=([^;]+)", notes)
        reason_match = re.search(r"(?:^|;\s*)ENTRY_REASON=(.*)$", notes)
        recovered_mode = mode_match.group(1).strip().upper() if mode_match else "NORMAL"
        self.entry_mode = recovered_mode if recovered_mode in ("NORMAL", "SCALP") else "NORMAL"
        self.entry_reason = reason_match.group(1).strip() if reason_match else ""
        self.last_scalp_reversal_report_sequence = None

        # NEW: Restore option fields
        self.option_strike = int(strike) if strike else None
        self.option_type = option_type if option_type else None
        self.option_symbol = option_symbol if option_symbol else None

        option_info = f" | STRIKE={self.option_strike} | TYPE={self.option_type} | SYMBOL={self.option_symbol}" if self.option_strike else ""
        print(
            f"RECOVERED OPEN PAPER TRADE | ID={trade_id} | {side} | "
            f"ENTRY={entry_price} | SL={stop_loss} | TARGET={target} | ENTRY_TIME={entry_time}{option_info}"
        )
        self._load_trade_state(trade_id)

    @staticmethod
    def _safe_float(value):
        try:
            if value is None or str(value).strip() == "":
                return None
            return float(str(value).replace(",", "").strip())
        except (TypeError, ValueError):
            return None

    def _today_text(self):
        return datetime.now(IST).strftime("%Y-%m-%d")

    def _row_is_today(self, row):
        value = row.get("exit_time") or row.get("timestamp") or row.get("entry_time")
        return bool(value and str(value).strip().startswith(self._today_text()))

    def _read_csv_rows(self):
        try:
            with self.csv_path.open("r", newline="", encoding="utf-8") as fh:
                return list(csv.DictReader(fh))
        except FileNotFoundError:
            return []
        except Exception as exc:
            print(f"[V14 P&L] CSV read failed: {type(exc).__name__}: {exc}")
            return []

    def reconcile_pnl_from_csv(self, open_ltp=None):
        """Rebuild today's P&L from the CSV audit trail after restarts or closes."""
        closed = []
        seen_ids = set()
        for row in self._read_csv_rows():
            if not self._row_is_today(row):
                continue
            if str(row.get("event", "")).strip().upper() != "CLOSE":
                continue

            trade_id = str(row.get("trade_id", "")).strip()
            if trade_id and trade_id in seen_ids:
                continue
            pnl = self._safe_float(row.get("pnl"))
            if pnl is None:
                continue
            if trade_id:
                seen_ids.add(trade_id)
            closed.append(pnl)

        self.pnl_closed_trades = len(closed)
        self.pnl_winners = sum(1 for value in closed if value > 0)
        self.pnl_losers = sum(1 for value in closed if value < 0)
        self.pnl_gross_profit = sum(value for value in closed if value > 0)
        self.pnl_gross_loss = sum(value for value in closed if value < 0)
        self.pnl_closed = sum(closed)
        self.trade_count = self.pnl_closed_trades
        self.daily_pnl = self.pnl_closed

        self.pnl_open = 0.0
        current = open_ltp if open_ltp is not None else self.last_option_ltp
        if self.position == "LONG" and self.entry_price is not None and current is not None:
            try:
                self.pnl_open = (float(current) - float(self.entry_price)) * self.lot_size
            except (TypeError, ValueError):
                self.pnl_open = 0.0

        self.pnl_net = self.pnl_closed + self.pnl_open
        return self.get_pnl_summary()

    def get_pnl_summary(self):
        return {
            "closed_trades": int(self.pnl_closed_trades),
            "winners": int(self.pnl_winners),
            "losers": int(self.pnl_losers),
            "gross_profit": float(self.pnl_gross_profit),
            "gross_loss": float(self.pnl_gross_loss),
            "closed_pnl": float(self.pnl_closed),
            "open_pnl": float(self.pnl_open),
            "net_pnl": float(self.pnl_net),
            "position_open": self.position is not None,
        }

    def _next_trade_id(self):
        self.trade_id += 1
        return f"{self.trade_prefix}-{self.trade_id:03d}"

    def _now(self):
        # Use IST (Indian Standard Time) for all timestamps, not system timezone
        return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")

    def _format_time_12h(self, timestamp_str):
        """Convert timestamp to IST 12-hour format (e.g., 01:07:35 PM)."""
        if not timestamp_str:
            return ""
        try:
            dt = self._parse_timestamp(timestamp_str)
            if dt is None:
                return timestamp_str
            # Convert to IST if needed
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=IST)
            return dt.strftime("%I:%M:%S %p")  # 12-hour format with AM/PM
        except Exception:
            return timestamp_str

    def _duration_seconds(self, start_time, end_time):
        start = self._parse_timestamp(start_time)
        end = self._parse_timestamp(end_time)
        if start is None or end is None:
            return None
        return int((end - start).total_seconds())

    def _trade_pnl_points(self, side, price):
        if self.position is None or self.entry_price is None:
            return 0.0

        if side == "LONG":
            return price - self.entry_price
        if side == "SHORT":
            return self.entry_price - price

        return 0.0

    def _trade_pnl(self, side, price):
        return self._trade_pnl_points(side, price) * self.lot_size

    def _log_event(
        self,
        event,
        side,
        entry_price,
        exit_price,
        pnl,
        stop_loss,
        target,
        reason,
        bias,
        consistency,
        confidence,
        quality,
        volume_status,
        pcr,
        notes,
        trade_id=None,
        entry_time=None,
        exit_time=None,
        duration_seconds=None,
        spike_detected=None,
        spike_direction=None,
        spike_points=None,
        spike_window_minutes=None,
    ):
        trade_id = self.current_trade_id if trade_id is None else trade_id

        timestamp = self._now()

        if event == "OPEN":
            entry_time = entry_time or timestamp
            exit_time = ""
            duration_seconds = ""
        elif event == "CLOSE":
            entry_time = entry_time or self.entry_time or ""
            exit_time = exit_time or timestamp
            if duration_seconds is None:
                duration_seconds = self._duration_seconds(entry_time, exit_time)

        row = [
            timestamp,
            trade_id,
            event,
            self.instrument,
            self.instrument,  # underlying
            self.option_strike or "",  # strike
            self.option_type or "",  # option_type
            self.option_symbol or "",  # option_symbol
            side,
            entry_time or "",
            exit_time or "",
            duration_seconds if duration_seconds is not None else "",
            entry_price,  # option_entry_ltp
            exit_price,  # option_exit_ltp
            pnl,
            stop_loss,
            target,
            reason,
            bias,
            consistency,
            confidence,
            quality,
            volume_status,
            pcr,
            spike_detected or "",
            spike_direction or "",
            spike_points or "",
            spike_window_minutes or "",
            notes,
        ]

        pending = list(getattr(self, "pending_journal_rows", []) or [])
        try:
            with self.csv_path.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                for old_row in pending:
                    writer.writerow(old_row)
                writer.writerow(row)
            self.pending_journal_rows = []
            if pending:
                print(f"[{self._now()}] JOURNAL | wrote {len(pending)} queued row(s)")
            return True
        except OSError as exc:
            self.pending_journal_rows = pending + [row]
            print(
                f"[{self._now()}] JOURNAL WRITE FAILED ({type(exc).__name__}); "
                f"{len(self.pending_journal_rows)} row(s) queued in memory. "
                "Close the CSV if it is open in Excel."
            )
            return False

    def _calculate_dynamic_sl_points(self, report, bias, option_type=None):
        """Calculate dynamic SL based on technical confirmations instead of static values.

        Higher confidence/volume/technical confirmation = tighter SL (30-35 points)
        Normal conditions = standard SL (40 points)
        Lower confidence/low volume = wider SL (50-60 points)

        Args:
            report: Market report from Stage 9
            bias: "BULLISH" or "BEARISH" to correctly evaluate PCR
            option_type: "CE" or "PE" to reflect the actual long option being bought
        """
        if self.sl_points is None:
            return 40  # fallback to default

        base_sl = float(self.sl_points)
        dynamic_sl = base_sl

        signal_quality = normalize_label(report.get("signal_quality", "")).upper()
        volume_status = normalize_label(report.get("volume_status", "")).upper()
        confidence = normalize_label(report.get("confidence", "")).upper()
        pcr = parse_float(report.get("pcr"))
        technical_bias = normalize_bias(report.get("technical_bias"))

        confidence_score = 0

        if signal_quality == "STRONG":
            confidence_score += 2
        elif signal_quality == "MEDIUM":
            confidence_score += 1

        if volume_status == "HIGH":
            confidence_score += 2
        elif volume_status == "NORMAL":
            confidence_score += 1
        elif volume_status == "LOW":
            confidence_score -= 2

        if confidence == "STRONG":
            confidence_score += 2
        elif confidence == "MEDIUM":
            confidence_score += 1

        if bias == "BULLISH" and technical_bias == "BULLISH":
            confidence_score += 2
        elif bias == "BEARISH" and technical_bias == "BEARISH":
            confidence_score += 2

        if pcr is not None:
            option_type = (option_type or "").upper()
            if option_type == "CE" and pcr < 0.60:
                confidence_score += 1
            elif option_type == "PE" and pcr > 0.80:
                confidence_score += 1

        if confidence_score >= 7:
            dynamic_sl = base_sl * 0.75
            sl_reason = "TIGHT (Very High Confirmation)"
        elif confidence_score >= 5:
            dynamic_sl = base_sl * 0.875
            sl_reason = "NORMAL-TIGHT (High Confirmation)"
        elif confidence_score >= 2:
            dynamic_sl = base_sl
            sl_reason = "NORMAL (Standard SL)"
        else:
            dynamic_sl = base_sl * 1.25
            sl_reason = "WIDE (Low Confirmation)"

        pcr_text = f"{pcr:.2f}" if pcr is not None else "N/A"
        print(
            f"[{self._now()}] DYNAMIC SL CALC | Score={confidence_score} | "
            f"Quality={signal_quality} | Volume={volume_status} | Confidence={confidence} | "
            f"Technical={technical_bias} | PCR={pcr_text} | Bias={bias} | Option={option_type or 'N/A'} | "
            f"SL={dynamic_sl:.0f}pts ({sl_reason})"
        )

        return dynamic_sl

    def _select_best_option_type(self, report, bias):
        """
        Select CE or PE based on directional bias, with PCR confirmation.

        Logic:
        - BULLISH bias → CE (Call options) for upside profit
        - BEARISH bias → PE (Put options) for downside profit
        - PCR is used only as confirmation, not to flip direction
        - Technical disagreement results in NO TRADE (avoids conflicting signals)

        Returns: (selected_option_type, decision_string, reasoning_string)
        """
        pcr = parse_float(report.get("pcr"))
        technical_bias = normalize_bias(report.get("technical_bias"))
        confidence = normalize_label(report.get("confidence", "")).upper()
        volume_status = normalize_label(report.get("volume_status", "")).upper()
        signal_quality = normalize_label(report.get("signal_quality", "")).upper()

        default_type = "CE" if bias == "BULLISH" else "PE"
        reasons = []
        pcr_supportive = True

        if pcr is not None:
            if bias == "BULLISH":
                if pcr >= 0.95:
                    reasons.append(f"[PCR] PCR={pcr:.2f} supports bullish continuation -> CE preferred")
                else:
                    pcr_supportive = False
                    reasons.append(f"[PCR] PCR={pcr:.2f} is weak for bullish continuation -> hold CE default, but weak support")
            else:
                if pcr <= 1.05:
                    reasons.append(f"[PCR] PCR={pcr:.2f} supports bearish continuation -> PE preferred")
                else:
                    pcr_supportive = False
                    reasons.append(f"[PCR] PCR={pcr:.2f} is too strong for bearish continuation -> hold PE default, but weak support")

        if technical_bias and technical_bias != bias:
            reasons.append(f"[TECHNICAL] Technical={technical_bias} conflicts with Bias={bias} -> NO TRADE")
            return None, "NO TRADE: technical disagreement", " | ".join(reasons)
        elif technical_bias == bias:
            reasons.append(f"[TECHNICAL] Strong technical confirmation: {bias}")

        if signal_quality == "STRONG" and volume_status == "HIGH":
            reasons.append(f"[SIGNAL] Strong signal + High volume -> {default_type} preferred")
        elif signal_quality == "WEAK" or volume_status == "LOW":
            reasons.append(f"[WARNING] Weak signal or low volume -> prefer directional default only with caution")

        if confidence == "HIGH":
            reasons.append(f"[CONFIDENCE] High confidence -> Stick with {default_type}")
        elif confidence == "LOW":
            reasons.append(f"[CONFIDENCE] Low confidence -> avoid flipping direction")

        selected_type = default_type
        decision = f"PRIMARY: {bias} -> {default_type}"
        if not pcr_supportive:
            decision = f"PCR FILTER: {default_type} remains preferred but lower conviction"

        reasoning = " | ".join(reasons) if reasons else f"Bias={bias}"
        return selected_type, decision, reasoning

    def _compute_dynamic_target(self, initial_risk_points, report, bias):
        """Return an explicit target override or a confirmation-weighted target."""
        if self.target_points is not None:
            return float(self.target_points)

        quality = normalize_label(report.get("signal_quality"))
        confidence = normalize_label(report.get("confidence"))
        volume = normalize_label(report.get("volume_status"))
        technical = normalize_bias(report.get("technical_bias"))
        strong_confirmation = (
            quality in ("STRONG", "HIGH")
            and confidence in ("STRONG", "HIGH")
            and volume == "HIGH"
            and technical == bias
        )
        risk_reward = (
            self.strong_target_risk_reward
            if strong_confirmation
            else self.normal_target_risk_reward
        )
        target = float(initial_risk_points) * float(risk_reward)
        return max(
            float(self.dynamic_target_min_points),
            min(float(self.dynamic_target_max_points), target),
        )

    def _entry_diagnostic(self, report, reason, nifty_ltp=None, extra=None):
        """Emit only actionable, throttled paper-entry rejection notices.

        Stage 9 deliberately begins the day in a neutral/warm-up state while
        it accumulates technical and volume history. That is expected, not a
        rejected trade candidate, so it remains in the log but is not sent to
        Telegram. Directional gate failures remain visible at a low cadence.
        """
        now = datetime.now(IST)
        key = str(reason or "ENTRY_REJECTED")
        bias = normalize_bias(report.get("aggregated_bias"))
        confidence = normalize_label(report.get("confidence"))
        quality = normalize_label(report.get("signal_quality"))
        volume = normalize_label(report.get("volume_status"))

        if key == "NORMAL_GATE_REJECTED" and bias not in ("BULLISH", "BEARISH"):
            print(f"[{self._now()}] WARMUP / NO TRADE | {extra or key}")
            return

        # A directional-but-incomplete candidate is useful context, but not
        # every Stage 9 refresh.  Hard blocks can be shown more promptly.
        interval = 600 if key == "NORMAL_GATE_REJECTED" else 300
        if (self.last_rejection_key == key and self.last_rejection_time is not None
                and (now - self.last_rejection_time).total_seconds() < interval):
            return
        self.last_rejection_key, self.last_rejection_time = key, now
        # Rejection diagnostics are deliberately log-only. Telegram is kept
        # focused on actionable entry, protection, exit and expiry-plan events.
        print(f"[{self._now()}] NO PAPER TRADE | {key} | {extra or ''}")

    def _v148_select_entry_mode(self, report, bias, nifty_ltp, spike_gate):
        """Return (NORMAL|SCALP, reason) without ever bypassing normal gates.

        A controlled scalp may use either a confirmed full breakout or a
        recent, directionally aligned pre-spike that has continued into a
        fresh move. This makes scalp usable before a 30-point full spike while
        retaining technical, OI/PCR, volume and anti-chase confirmation.
        """
        volume_ratio = parse_float(report.get("volume_ratio"))
        aligned = normalize_bias(report.get("technical_bias")) == bias
        confirmed = normalize_label(report.get("bias_consistency")) in ("CONFIRMED", "STRONG")
        confidence = normalize_label(report.get("confidence"))
        quality = normalize_label(report.get("signal_quality"))
        volume = normalize_label(report.get("volume_status"))
        strong = (confidence in ("HIGH", "STRONG") and quality in ("HIGH", "STRONG")
                  and volume == "HIGH")
        scalp_ready = (confidence in ("MEDIUM", "HIGH", "STRONG")
                       and quality in ("MODERATE", "MEDIUM", "HIGH", "STRONG")
                       and volume in ("NORMAL", "HIGH")
                       and volume_ratio is not None and volume_ratio >= 1.25)
        direction = "UP" if bias == "BULLISH" else "DOWN"
        state = spike_gate or self._v14_consolidation_breakout_state(
            nifty_ltp, direction
        )
        support, resistance = state.get("support"), state.get("resistance")
        extension = None
        if nifty_ltp is not None and support is not None and resistance is not None:
            extension = (float(nifty_ltp) - float(resistance) if direction == "UP"
                         else float(support) - float(nifty_ltp))
        # A breakout far beyond its trigger is a chase, not a fresh scalp.
        not_chasing = extension is not None and 0 < extension <= 18.0
        if state.get("confirmed") and aligned and confirmed and strong and (volume_ratio is not None and volume_ratio >= 1.5) and not_chasing:
            return "SCALP", "FRESH_BREAKOUT+MOMENTUM+OI_PCR+VOLUME"

        last_watch = self.last_pre_spike_alert_by_direction.get(direction)
        pre_spike_fresh = (
            last_watch is not None
            and 0 <= (datetime.now(IST) - last_watch).total_seconds() <= 600
        )
        pre_direction = str(self.pre_spike_direction or "").upper()
        pre_extreme = self.pre_spike_extreme_price
        if nifty_ltp is not None and pre_extreme is not None:
            pre_extension = (float(nifty_ltp) - float(pre_extreme) if direction == "UP"
                             else float(pre_extreme) - float(nifty_ltp))
        else:
            pre_extension = None
        pre_not_chasing = pre_extension is not None and -5.0 <= pre_extension <= 25.0
        if (pre_spike_fresh and pre_direction == direction and aligned and confirmed
                and scalp_ready and pre_not_chasing):
            return "SCALP", "FRESH_PRE_SPIKE+MOMENTUM+OI_PCR+VOLUME"

        breakout_failures = []
        pre_failures = []
        for ok, reason in (
            (state.get("confirmed"), "BREAKOUT_NOT_CONFIRMED"),
            (aligned, "TECHNICAL_NOT_ALIGNED"),
            (confirmed, "BIAS_NOT_CONFIRMED"),
            (strong, "BREAKOUT_CONFIDENCE_QUALITY_VOLUME"),
            (volume_ratio is not None and volume_ratio >= 1.5, "VOLUME_RATIO_BELOW_1.50"),
            (not_chasing, "BREAKOUT_EXTENSION_NOT_0_TO_18"),
        ):
            if not ok:
                breakout_failures.append(reason)
        for ok, reason in (
            (pre_spike_fresh, "NO_WATCH_WITHIN_10_MIN"),
            (pre_direction == direction, "NO_MATCHING_ACTIVE_EPISODE"),
            (aligned, "TECHNICAL_NOT_ALIGNED"),
            (confirmed, "BIAS_NOT_CONFIRMED"),
            (scalp_ready, "PRE_SPIKE_CONFIDENCE_QUALITY_VOLUME_OR_RATIO"),
            (pre_not_chasing, "PRE_SPIKE_EXTENSION_OUTSIDE_MINUS5_TO_25"),
        ):
            if not ok:
                pre_failures.append(reason)
        watch_age = ((datetime.now(IST) - last_watch).total_seconds()
                     if last_watch is not None else None)
        if (pre_extension is not None and pre_extension > 45.0) or (extension is not None and extension > 35.0):
            return "BLOCKED", f"OVEREXTENDED_CHASE_BLOCKED; PRE_EXT={pre_extension}; EXT={extension}"
        return "NORMAL", (
            "NORMAL_V14_9_GATES; SCALP_BREAKOUT_BLOCKS=" + ",".join(breakout_failures)
            + "; SCALP_PRE_SPIKE_BLOCKS=" + ",".join(pre_failures)
            + f"; WATCH_AGE_SECONDS={watch_age}; ACTIVE_DIRECTION={pre_direction or 'NONE'}"
            + f"; BREAKOUT_EXTENSION={extension}; PRE_SPIKE_EXTENSION={pre_extension}"
            + f"; VOLUME_RATIO={volume_ratio}"
        )

    def open_position(self, direction, nifty_ltp, option_ltp, option_symbol, strike, option_type, report, expiry_date=None, entry_mode="NORMAL", entry_reason=""):
        with self.position_lock:
            if self.position is not None or nifty_ltp is None or option_ltp is None:
                return

            if option_symbol is None:
                option_symbol = get_option_symbol(strike, option_type)

            # Store expiry date for later reference
            if expiry_date is None:
                nearest_date, _ = get_nearest_weekly_nifty_expiry()
                expiry_date = nearest_date

            self.current_trade_id = self._next_trade_id()
            self.position = direction
            self.entry_price = float(option_ltp)
            self.entry_time = self._now()
            self.original_signal = report.get("aggregated_bias")
            self.entry_mode = entry_mode
            self.entry_reason = entry_reason
            self.scalp_reversal_count = 0
            self.last_scalp_reversal_report_sequence = self.stage9_report_sequence
            self.last_exit_timestamp = None  # Clear loss cooldown once a new entry is accepted
            self.trade_entry_date = datetime.now(IST).date()  # NEW: Track entry date for Friday recovery guard

            # NEW: Store option details
            self.option_strike = strike
            self.option_type = option_type
            self.option_symbol = option_symbol
            self.option_expiry_date = expiry_date
            self.nifty_ltp_at_entry = float(nifty_ltp)

            bias = normalize_bias(report.get("aggregated_bias"))
            # V14 is the sole initial-level authority. V11 only supplies the
            # rolling NIFTY history used by the V14 structure model.
            self._v11_update_nifty_structure(float(nifty_ltp))
            self._v14_init_trade_state(
                float(nifty_ltp), float(option_ltp), report, bias
            )
            if self.entry_mode == "SCALP":
                # Scalp risk is smaller, protection activates sooner and the
                # target is intentionally modest.  This cannot affect NORMAL.
                risk = min(
                    float(self.v149_scalp_max_risk_points),
                    float(self.v14_initial_risk_points) * 0.60,
                )
                risk = max(4.0, risk)
                self.v14_initial_risk_points = risk
                self.stop_loss = float(option_ltp) - risk
                self.v14_emergency_sl = float(option_ltp) - min(
                    float(self.v149_emergency_max_risk_points), risk * 1.5
                )
                target_points = max(8.0, min(20.0, risk * 1.20))
                self.target = float(option_ltp) + target_points
            if v16_rules.enabled(self):
                v16_rules.setup_risk(self, option_ltp, report)
            self.last_entry_by_contract[(option_type, int(strike))] = datetime.now(IST)
            # C4: a new trade starts with a clean reversal counter.
            self.v149_context_exit_count = 0
            self.v149_context_exit_report_sequence = None

        # Format expiry for display
        expiry_display = expiry_date.strftime("%d-%b-%Y") if expiry_date else "UNKNOWN"
        expiry_weekday = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][expiry_date.weekday()] if expiry_date else "?"

        option_info = f" | STRIKE={strike} | TYPE={option_type}"
        print(
            f"[{self._now()}] PAPER TRADE OPENED | {direction} | "
            f"{self.instrument} {option_info} | "
            f"NIFTY={self.nifty_ltp_at_entry:.2f} | OPTION LTP={self.entry_price:.2f} | "
            f"ID={self.current_trade_id} | SL={self.stop_loss:.2f} | "
            f"TARGET={self.target:.2f} | BIAS={self.original_signal}"
            f" | MODE={self.entry_mode} | REASON={self.entry_reason}"
        )

        self._log_event(
            "OPEN",
            direction,
            self.entry_price,
            None,
            0.0,
            self.stop_loss,
            self.target,
            f"New paper {option_type} trade from Stage 9 {direction} bias",
            normalize_bias(report.get("aggregated_bias")),
            normalize_label(report.get("bias_consistency")),
            normalize_label(report.get("confidence")),
            normalize_label(report.get("signal_quality")),
            normalize_label(report.get("volume_status")),
            report.get("pcr"),
            (
                f"Signal={normalize_bias(report.get('aggregated_bias'))}; "
                f"Final Bias={normalize_label(report.get('final_bias'))}; "
                f"NIFTY_SPOT={self.nifty_ltp_at_entry:.2f}; "
                f"INITIAL_SL_POINTS={self.v14_initial_risk_points:.2f}; "
                f"TARGET_POINTS={self.target - self.entry_price:.2f}; "
                f"RISK_REWARD={(self.target - self.entry_price) / self.v14_initial_risk_points:.2f}; "
                f"SUPPORT={self.v14_support if self.v14_support is not None else 'N/A'}; "
                f"RESISTANCE={self.v14_resistance if self.v14_resistance is not None else 'N/A'}; "
                f"ENTRY_MODE={self.entry_mode}; ENTRY_REASON={self.entry_reason}; "
                f"RULES={self.rules_version.upper()}"
            ),
            trade_id=self.current_trade_id,
            entry_time=self.entry_time,
        )

        print(
            f"[{self._now()}] WEEKLY EXPIRY CHECK | "
            f"Selected={expiry_display} | Weekday={expiry_weekday} | "
            f"Strike={strike} | Type={option_type} | Symbol={option_symbol}"
        )

        if self.db and self.db.enabled:
            try:
                self.db.record_signal(
                    self.session_id, report, self.nifty_ltp_at_entry,
                    self.v14_support, self.v14_resistance
                )
                self.db.record_trade_open({
                    "trade_id": self.current_trade_id,
                    "session_id": self.session_id,
                    "symbol": self.instrument,
                    "option_type": option_type,
                    "strike": strike,
                    "expiry": expiry_date,
                    "option_symbol": option_symbol,
                    "entry_time": self.entry_time,
                    "entry_price": self.entry_price,
                    "lot_size": self.lot_size,
                    "initial_sl": self.stop_loss,
                    "initial_sl_points": self.v14_initial_risk_points,
                    "target": self.target,
                    "target_points": self.target - self.entry_price,
                    "risk_reward": (self.target-self.entry_price)/self.v14_initial_risk_points if self.v14_initial_risk_points else None,
                    "support": self.v14_support,
                    "resistance": self.v14_resistance,
                    "report": report,
                })
                self.db.record_event(
                    self.current_trade_id, "OPEN", self.entry_price,
                    new_sl=self.stop_loss, support=self.v14_support,
                    resistance=self.v14_resistance, reason="PAPER_ENTRY"
                )
            except Exception as exc:
                log_error_once(
                    "POSTGRES_TRADE_OPEN",
                    f"PostgreSQL trade-open audit failed: {type(exc).__name__}: {exc}",
                )

        self.telegram_gui.paper_entry({
            "option_type": option_type,
            "trade_id": self.current_trade_id,
            "strike": strike,
            "expiry": expiry_display,
            "option_symbol": option_symbol,
            "entry_price": self.entry_price,
            "target": self.target,
            "stop_loss": self.stop_loss,
            "initial_sl_points": self.v14_initial_risk_points,
            "target_points": self.target - self.entry_price,
            "risk_reward": (self.target - self.entry_price) / self.v14_initial_risk_points,
            "support": self.v14_support,
            "resistance": self.v14_resistance,
            "nifty_ltp": self.nifty_ltp_at_entry,
            "bias": normalize_bias(report.get("aggregated_bias")),
            "consistency": normalize_label(report.get("bias_consistency")),
            "confidence": normalize_label(report.get("confidence")),
            "quality": normalize_label(report.get("signal_quality")),
            "volume": normalize_label(report.get("volume_status")),
            "volume_ratio": report.get("volume_ratio"),
            "trade_profile": report.get("trade_profile", "NORMAL_V14_8"),
            "pcr": report.get("pcr"),
            "entry_time": self.entry_time,
            "entry_mode": self.entry_mode,
            "entry_reason": self.entry_reason,
        })
        self._save_trade_state(force=True)

    def close_active_position(self, exit_price, reason, report=None):
        with self.position_lock:
            if self.position is None:
                return None

            report = dict(report or self.last_report_snapshot or {})

            if self.position is None:
                return None

            exit_time = self._now()
            pnl_points = self._trade_pnl_points(self.position, exit_price)
            gross_pnl = pnl_points * self.lot_size
            charges = (option_round_trip_charges(self.entry_price, exit_price, self.lot_size)
                       if getattr(self, "include_charges", False) else 0.0)
            pnl = round(gross_pnl - charges, 2)
            duration_seconds = self._duration_seconds(self.entry_time, exit_time)


            trade_id = (
                self.current_trade_id
                if self.current_trade_id is not None
                else self.trade_id
            )

            position_snapshot = self.position
            entry_price_snapshot = self.entry_price
            entry_time_snapshot = self.entry_time
            stop_loss_snapshot = self.stop_loss
            target_snapshot = self.target
            option_type_snapshot = self.option_type
            option_strike_snapshot = self.option_strike
            option_symbol_snapshot = self.option_symbol
            entry_mode_snapshot = self.entry_mode

            self._log_event(
                "CLOSE",
                position_snapshot,
                entry_price_snapshot,
                exit_price,
                pnl,
                stop_loss_snapshot,
                target_snapshot,
                reason,
                normalize_bias(report.get("aggregated_bias")),
                normalize_label(report.get("bias_consistency")),
                normalize_label(report.get("confidence")),
                normalize_label(report.get("signal_quality")),
                normalize_label(report.get("volume_status")),
                report.get("pcr"),
                (f"{position_snapshot} closed on {reason}; QTY={self.lot_size}; "
                 f"POINTS={pnl_points:+.2f}; GROSS={gross_pnl:+.2f}; CHARGES={charges:.2f}"),
                trade_id=trade_id,
                entry_time=entry_time_snapshot,
                exit_time=exit_time,
                duration_seconds=duration_seconds,
            )

            # B5: the CLOSE row is written (or queued) first; counters change once.
            risk_points = float(self.v14_initial_risk_points or 0.0)
            trade_r = (pnl_points / risk_points) if risk_points > 0 else 0.0
            self.v149_daily_realized_r += trade_r
            if pnl_points < 0:
                self.v149_consecutive_losses += 1
                if getattr(self, "stopped_out_contracts", None) is None:
                    self.stopped_out_contracts = set()
                if self.option_type and self.option_strike:
                    self.stopped_out_contracts.add((str(self.option_type), int(float(self.option_strike))))
                # Store the cooldown timestamp as an aware IST datetime.
                # Older/restarted sessions may have a serialized string, so
                # every read path normalizes it before arithmetic.
                self.last_exit_timestamp = self._parse_timestamp(exit_time)
                if self.last_exit_timestamp is not None and self.last_exit_timestamp.tzinfo is None:
                    self.last_exit_timestamp = self.last_exit_timestamp.replace(tzinfo=IST)
            else:
                self.v149_consecutive_losses = 0
                self.last_exit_timestamp = None

            if self.v149_consecutive_losses >= self.v149_max_consecutive_losses:
                self.v149_trading_locked = True
                self.v149_lock_reason = "V14.9_TWO_CONSECUTIVE_LOSSES"
            elif self.v149_daily_realized_r <= -abs(self.v149_daily_loss_r_limit):
                self.v149_trading_locked = True
                self.v149_lock_reason = "V14.9_DAILY_MINUS_2R"

            self.daily_pnl += pnl
            self.trade_count += 1

            option_info = f" | {option_type_snapshot}" if option_type_snapshot else ""
            print(
                f"[{exit_time}] PAPER TRADE CLOSED | {position_snapshot} | "
                f"ID={trade_id} | ENTRY={entry_price_snapshot:.2f} | "
                f"EXIT={exit_price:.2f} | P&L={pnl:+.2f} | "
                f"REASON={reason} | ENTRY_TIME={entry_time_snapshot} | "
                f"EXIT_TIME={exit_time} | DURATION={duration_seconds}s{option_info}"
            )

            if self.db and self.db.enabled:
                try:
                    self.db.record_trade_close({
                        "trade_id": trade_id,
                        "exit_time": exit_time,
                        "exit_price": exit_price,
                        "pnl_points": pnl_points,
                        "pnl_amount": pnl,
                        "exit_reason": reason,
                    })
                    self.db.record_event(
                        trade_id, "CLOSE", exit_price,
                        old_sl=stop_loss_snapshot,
                        support=self.v14_support,
                        resistance=self.v14_resistance,
                        reason=reason
                    )
                except Exception:
                    pass

            self.position = None
            self.entry_price = None
            self.entry_time = None
            self.stop_loss = None
            self.target = None
            self.original_signal = None
            self.last_trade_exit = exit_time
            self.current_trade_id = None
            self.option_strike = None
            self.option_type = None
            self.option_symbol = None
            self.option_expiry_date = None
            self.nifty_ltp_at_entry = None
            self.v11_entry_nifty = None
            self.v11_recent_nifty = []
            self.v11_peak_option = None
            self.v11_trailing_active = False
            self.v11_trailing_sl = None
            self.v11_emergency_sl = None
            self.v11_structure_break_count = 0
            self.v14_entry_nifty = None
            self.v14_support = None
            self.v14_resistance = None
            self.v14_initial_risk_points = None
            self.v14_emergency_sl = None
            self.v14_structure_break_count = 0
            self.v14_option_weak_count = 0
            self.v14_sl_breach_count = 0
            self.v14_peak_option = None
            self.v14_trailing_active = False
            self.v14_trailing_sl = None
            self.v14_breakeven_active = False
            self.v14_tier1_active = False
            self.v14_tier2_active = False
            self.entry_mode = "NORMAL"
            self.entry_reason = ""
            self.scalp_reversal_count = 0
            self.last_scalp_reversal_report_sequence = None
            self.v149_context_exit_count = 0
            self.v149_context_exit_report_sequence = None
            self._clear_trade_state()

            pnl_summary = self.reconcile_pnl_from_csv()

        reason_key = (reason or "").upper()
        notification_reason = {
            "TARGET_FAST": "TARGET",
            "STOP_LOSS_FAST": "STOP_LOSS",
        }.get(reason_key, reason_key)
        self.telegram_gui.trade_exit({
            "trade_id": trade_id,
            "option_type": option_type_snapshot,
            "strike": option_strike_snapshot,
            "option_symbol": option_symbol_snapshot,
            "position": position_snapshot,
            "entry_price": entry_price_snapshot,
            "exit_price": exit_price,
            "pnl": pnl,
            "gross_pnl": gross_pnl,
            "charges": charges,
            "quantity": self.lot_size,
            "target": target_snapshot,
            "stop_loss": stop_loss_snapshot,
            "reason": notification_reason,
            "bias": normalize_bias(report.get("aggregated_bias")),
            "confidence": normalize_label(report.get("confidence")),
            "quality": normalize_label(report.get("signal_quality")),
            "pcr": report.get("pcr"),
            "entry_time": entry_time_snapshot,
            "exit_time": exit_time,
            "duration_seconds": duration_seconds,
            "entry_mode": entry_mode_snapshot,
            "closed_trades": pnl_summary.get("closed_trades", 0),
            "winners": pnl_summary.get("winners", 0),
            "losers": pnl_summary.get("losers", 0),
            "closed_pnl": pnl_summary.get("closed_pnl", 0.0),
            "open_pnl": pnl_summary.get("open_pnl", 0.0),
            "net_pnl": pnl_summary.get("net_pnl", 0.0),
        })

        return trade_id

    # ------------------------------------------------------------------
    # V14 intelligent SL / trailing

    def _v14_structure_levels(self, reference_price=None):
        """Return meaningful prior-range support/resistance, excluding current price.

        Structure is built from a rolling 10-minute NIFTY range and excludes the
        newest 30 seconds so the current tick cannot define its own S/R. A small
        micro-range is widened only for display/risk calculations; breakout logic
        still requires a real move beyond the prior range plus its buffer.
        """
        if len(self.v14_session_nifty) < 20:
            return None, None

        now = datetime.now(IST)
        cutoff = now - timedelta(minutes=10)
        exclude_after = now - timedelta(seconds=30)
        observations = [
            (ts, float(px)) for ts, px in self.v14_session_nifty
            if cutoff <= ts <= exclude_after
        ]
        if len(observations) < 20:
            return None, None

        prices = [px for _, px in observations]
        support = min(prices)
        resistance = max(prices)
        reference = float(reference_price) if reference_price is not None else prices[-1]
        range_points = resistance - support

        # Do not expose a tick-sized range as "structure". Keep a minimum
        # 10-point band centered on the prior range midpoint for display and
        # risk calculations; the breakout gate itself uses the raw prior range.
        if range_points < 10.0:
            midpoint = (support + resistance) / 2.0
            half_band = 5.0
            support = midpoint - half_band
            resistance = midpoint + half_band

        # Keep reference in the returned band when a very fast move has already
        # carried price outside the old range. This avoids inverted levels.
        if support >= resistance:
            return None, None
        return float(support), float(resistance)

    def _v14_publish_structure_update(self, nifty_ltp):
        """Publish the initial and materially changed intraday structure levels."""
        support, resistance = self._v14_structure_levels(nifty_ltp)
        if support is None or resistance is None:
            return

        previous_support = self.v14_last_telegram_support
        previous_resistance = self.v14_last_telegram_resistance
        self.v14_support = support
        self.v14_resistance = resistance

        is_initial = previous_support is None or previous_resistance is None
        is_material_change = (
            not is_initial
            and (
                abs(float(support) - float(previous_support)) >= self.v14_sr_update_points
                or abs(float(resistance) - float(previous_resistance)) >= self.v14_sr_update_points
            )
        )
        if not is_initial and not is_material_change:
            return

        # S/R remains available internally for entry/risk logic, but routine
        # S/R changes are intentionally NOT sent to Telegram. Entry-time S/R
        # is included in the CE/PE PAPER ENTRY notification instead.
        self.v14_last_telegram_support = support
        self.v14_last_telegram_resistance = resistance
        return

    def _v14_initial_risk(self, report, bias, nifty_ltp=None, option_ltp=None, support=None, resistance=None):
        """Calculate a protective premium risk with volatility, spot structure anchor, and noise buffering."""
        base = float(self.sl_points or 40.0)
        prices = [float(p) for _, p in getattr(self, "v11_recent_nifty", [])]
        avg_move = 0.0
        if len(prices) >= 8:
            recent = prices[-20:]
            moves = [abs(recent[i] - recent[i-1]) for i in range(1, len(recent))]
            avg_move = sum(moves) / len(moves) if moves else 0.0

        volatility_risk = max(4.0, min(65.0, avg_move * 4.0))

        # Spot structural risk conversion to option points (delta ~ 0.50)
        structural_risk = 0.0
        bias_norm = normalize_bias(bias)
        if nifty_ltp is not None:
            if bias_norm == "BEARISH":
                # For PE (Bearish), risk is distance to spot resistance above current price
                ref_level = resistance if resistance is not None else support
                if ref_level is not None:
                    spot_dist = abs(float(ref_level) - float(nifty_ltp))
                    structural_risk = (spot_dist * 0.50)
            else:
                # For CE (Bullish), risk is distance to spot support below current price
                ref_level = support if support is not None else resistance
                if ref_level is not None:
                    spot_dist = abs(float(nifty_ltp) - float(ref_level))
                    structural_risk = (spot_dist * 0.50)

        combined_risk = max(volatility_risk, structural_risk)

        quality = normalize_label(report.get("signal_quality"))
        confidence = normalize_label(report.get("confidence"))
        volume = normalize_label(report.get("volume_status"))
        technical = normalize_bias(report.get("technical_bias"))

        score = 0
        if quality in ("STRONG", "HIGH"): score += 2
        elif quality in ("MEDIUM", "NORMAL"): score += 1
        if confidence in ("STRONG", "HIGH"): score += 2
        elif confidence in ("MEDIUM", "NORMAL"): score += 1
        if volume == "HIGH": score += 1
        elif volume == "LOW": score -= 1
        if technical == bias_norm: score += 2

        if score >= 5:
            risk = combined_risk if combined_risk > 0 else min(base, volatility_risk)
        elif score >= 3:
            risk = (combined_risk + 2.0) if combined_risk > 0 else min(base * 1.15, volatility_risk + 5.0)
        else:
            risk = (combined_risk + 4.0) if combined_risk > 0 else min(base * 1.30, volatility_risk + 10.0)

        is_scalp = getattr(self, "entry_mode", "NORMAL") == "SCALP"
        min_risk = float(getattr(self, "v149_scalp_min_risk_points", 4.0) if is_scalp else getattr(self, "v149_normal_min_risk_points", 8.0))
        max_risk = float(getattr(self, "v149_scalp_max_risk_points", 8.0) if is_scalp else getattr(self, "v149_normal_max_risk_points", 12.0))
        return max(min_risk, min(max_risk, risk))

    def _v14_init_trade_state(self, nifty_ltp, option_ltp, report, bias):
        self.v14_entry_nifty = float(nifty_ltp)
        self.v14_peak_option = float(option_ltp)
        self.v14_structure_break_count = 0
        self.v14_option_weak_count = 0
        self.v14_sl_breach_count = 0
        self.v14_trailing_active = False
        self.v14_trailing_sl = None
        self.v14_last_notified_trailing_sl = None
        self.v14_breakeven_active = False
        self.v14_tier1_active = False
        self.v14_tier2_active = False

        support, resistance = self._v14_structure_levels(nifty_ltp)
        self.v14_support = support
        self.v14_resistance = resistance

        risk = self._v14_initial_risk(
            report, bias, nifty_ltp=nifty_ltp, option_ltp=option_ltp, support=support, resistance=resistance
        )
        self.v14_initial_risk_points = risk
        emergency_points = min(
            float(getattr(self, "v14_emergency_cap_points", 15.0)),
            max(risk + 4.0, 12.0),
        )
        self.v14_emergency_sl = float(option_ltp) - emergency_points
        self.stop_loss = float(option_ltp) - risk
        target_points = self._compute_dynamic_target(risk, report, bias)
        self.target = float(option_ltp) + target_points

        if v16_rules.enabled(self):
            return      # v16_rules.setup_risk replaces these levels and logs the real ones
        noise_floor = self.stop_loss - getattr(self, "v14_sl_noise_buffer", 4.0)
        print(
            f"[{self._now()}] V14 RISK SETUP | "
            f"NIFTY={nifty_ltp:.2f} | OPTION={option_ltp:.2f} | "
            f"SUPPORT={support if support is not None else 'N/A'} | "
            f"RESISTANCE={resistance if resistance is not None else 'N/A'} | "
            f"PROTECTIVE_SL={self.stop_loss:.2f} ({risk:.1f}pts) | "
            f"NOISE_FLOOR={noise_floor:.2f} | "
            f"TARGET={self.target:.2f} ({target_points:.1f}pts) | "
            f"EMERGENCY_SL={self.v14_emergency_sl:.2f} | "
            f"PRIMARY_EXIT=STRUCTURE"
        )

    def _v14_should_notify_trailing(self, new_sl, reason):
        """Return True for state changes or meaningful SL movement."""
        if reason in ("PROFIT_LOCK", "TRAILING_ACTIVATED"):
            return True
        last = self.v14_last_notified_trailing_sl
        return last is None or float(new_sl) - float(last) >= self.v14_trailing_notify_step_points

    def _v14_mark_trailing_notified(self, new_sl):
        self.v14_last_notified_trailing_sl = float(new_sl)

    def _v14_update_trailing(self, option_ltp, nifty_ltp=None):
        """3-Tier Adaptive profit protection with throttled Telegram updates."""
        if v16_rules.enabled(self):
            return v16_rules.update_trailing(self, option_ltp, nifty_ltp)
        if option_ltp is None or self.entry_price is None:
            return
        option_ltp = float(option_ltp)
        entry = float(self.entry_price)
        self.v14_peak_option = max(float(self.v14_peak_option or option_ltp), option_ltp)
        peak_p = float(self.v14_peak_option)
        profit = option_ltp - entry
        peak_gain = peak_p - entry

        t1_trigger = float(getattr(self, "v14_tier1_trigger", getattr(self, "v14_breakeven_trigger", 10.0)))
        t1_lock = float(getattr(self, "v14_tier1_lock_points", getattr(self, "v14_profit_lock_points", 4.0)))

        t2_trigger = float(getattr(self, "v14_tier2_trigger", 18.0))
        t2_lock = float(getattr(self, "v14_tier2_lock_points", 10.0))

        t3_trigger = float(getattr(self, "v14_tier3_trigger", getattr(self, "v14_trailing_trigger", 28.0)))
        trail_dist = float(getattr(self, "v14_trailing_distance", 10.0))

        # Tier 1: Capital Protection
        if peak_gain >= t1_trigger and not getattr(self, "v14_tier1_active", False):
            self.v14_tier1_active = True
            self.v14_breakeven_active = True
            lock_price = entry + t1_lock
            old_sl = self.v14_trailing_sl if self.v14_trailing_sl is not None else self.stop_loss
            new_sl = max(float(self.v14_trailing_sl or 0.0), lock_price)
            self.v14_trailing_sl = new_sl
            print(f"[{self._now()}] V14 TIER 1 PROFIT LOCK (+{t1_trigger:.1f} pts peak) | Gain={peak_gain:.1f} | SL={new_sl:.2f} (Locked +{t1_lock:.1f} pts)")
            if new_sl > float(old_sl or 0.0) and self._v14_should_notify_trailing(new_sl, "TIER1_PROFIT_LOCK"):
                self._v14_mark_trailing_notified(new_sl)
                self.telegram_gui.trailing_sl_update({
                    "trade_id": self.current_trade_id,
                    "option_type": self.option_type,
                    "strike": self.option_strike,
                    "option_symbol": self.option_symbol,
                    "entry_price": entry,
                    "ltp": option_ltp,
                    "nifty_ltp": nifty_ltp,
                    "old_stop_loss": old_sl,
                    "new_stop_loss": new_sl,
                    "locked_points": new_sl - entry,
                    "reason": "TIER1_PROFIT_LOCK",
                })

        # Tier 2: Core Profit Lock (only when t2_trigger > t1_trigger)
        if t2_trigger > t1_trigger and peak_gain >= t2_trigger and not getattr(self, "v14_tier2_active", False):
            self.v14_tier2_active = True
            lock_price = entry + t2_lock
            old_sl = self.v14_trailing_sl if self.v14_trailing_sl is not None else self.stop_loss
            new_sl = max(float(self.v14_trailing_sl or 0.0), lock_price)
            self.v14_trailing_sl = new_sl
            print(f"[{self._now()}] V14 TIER 2 PROFIT LOCK (+{t2_trigger:.1f} pts peak) | Gain={peak_gain:.1f} | SL={new_sl:.2f} (Locked +{t2_lock:.1f} pts)")
            if new_sl > float(old_sl or 0.0) and self._v14_should_notify_trailing(new_sl, "TIER2_PROFIT_LOCK"):
                self._v14_mark_trailing_notified(new_sl)
                self.telegram_gui.trailing_sl_update({
                    "trade_id": self.current_trade_id,
                    "option_type": self.option_type,
                    "strike": self.option_strike,
                    "option_symbol": self.option_symbol,
                    "entry_price": entry,
                    "ltp": option_ltp,
                    "nifty_ltp": nifty_ltp,
                    "old_stop_loss": old_sl,
                    "new_stop_loss": new_sl,
                    "locked_points": new_sl - entry,
                    "reason": "TIER2_PROFIT_LOCK",
                })

        # Tier 3: Active Trailing
        active_floor = max(t1_lock, t2_lock if getattr(self, "v14_tier2_active", False) else t1_lock)
        if peak_gain >= t3_trigger and not getattr(self, "v14_trailing_active", False):
            self.v14_trailing_active = True
            candidate = max(
                entry + active_floor,
                peak_p - trail_dist,
            )
            old_sl = self.v14_trailing_sl if self.v14_trailing_sl is not None else self.stop_loss
            new_sl = max(float(self.v14_trailing_sl or 0.0), candidate)
            self.v14_trailing_sl = new_sl
            print(f"[{self._now()}] V14 TIER 3 TRAILING ACTIVATED (+{t3_trigger:.1f} pts peak) | Gain={peak_gain:.1f} | PEAK={peak_p:.2f} | SL={new_sl:.2f}")
            if new_sl > float(old_sl or 0.0) and self._v14_should_notify_trailing(new_sl, "TIER3_TRAILING_ACTIVATED"):
                self._v14_mark_trailing_notified(new_sl)
                self.telegram_gui.trailing_sl_update({
                    "trade_id": self.current_trade_id,
                    "option_type": self.option_type,
                    "strike": self.option_strike,
                    "option_symbol": self.option_symbol,
                    "entry_price": entry,
                    "ltp": option_ltp,
                    "nifty_ltp": nifty_ltp,
                    "old_stop_loss": old_sl,
                    "new_stop_loss": new_sl,
                    "locked_points": new_sl - entry,
                    "reason": "TIER3_TRAILING_ACTIVATED",
                })

        if getattr(self, "v14_trailing_active", False):
            candidate = max(
                entry + active_floor,
                peak_p - trail_dist,
            )
            if self.v14_trailing_sl is None or candidate > self.v14_trailing_sl:
                old_sl = self.v14_trailing_sl
                self.v14_trailing_sl = candidate
                print(f"[{self._now()}] V14 TRAILING UPDATE | PEAK={peak_p:.2f} | SL={candidate:.2f}")
                if self._v14_should_notify_trailing(candidate, "TRAILING_UPDATE"):
                    self._v14_mark_trailing_notified(candidate)
                    self.telegram_gui.trailing_sl_update({
                        "trade_id": self.current_trade_id,
                        "option_type": self.option_type,
                        "strike": self.option_strike,
                        "option_symbol": self.option_symbol,
                        "entry_price": entry,
                        "ltp": option_ltp,
                        "nifty_ltp": nifty_ltp,
                        "old_stop_loss": old_sl,
                        "new_stop_loss": candidate,
                        "locked_points": candidate - entry,
                        "reason": "TRAILING_UPDATE",
                    })

    def _v149_entry_allowed(self, now=None):
        """Apply V14.9 session-level protection before any new paper entry."""
        if self.v149_trading_locked:
            return False, self.v149_lock_reason or "V14.9_TRADING_LOCKED"
        if self.last_exit_timestamp is not None:
            if now is not None:
                now_ist = now if now.tzinfo is not None else now.replace(tzinfo=IST)
            else:
                parsed = self._parse_timestamp(self._now())
                now_ist = parsed.replace(tzinfo=IST) if (parsed and parsed.tzinfo is None) else (parsed or datetime.now(IST))
            # Normalize both legacy string values and naive datetimes before
            # subtraction. This prevents the restart/cooldown TypeError that
            # previously stopped the V14.9 engine after a losing trade.
            raw_last_exit = self.last_exit_timestamp
            if isinstance(raw_last_exit, datetime):
                last_exit = raw_last_exit
            else:
                last_exit = self._parse_timestamp(raw_last_exit)

            if last_exit is None:
                self.last_exit_timestamp = None
                return True, "V14.9_ENTRY_PROTECTION_CLEAR"

            if last_exit.tzinfo is None:
                last_exit = last_exit.replace(tzinfo=IST)
            else:
                last_exit = last_exit.astimezone(IST)
            self.last_exit_timestamp = last_exit

            elapsed = (now_ist - last_exit).total_seconds()
            if elapsed < self.exit_cooldown_seconds:
                return False, f"V14.9_LOSS_COOLDOWN_{self.exit_cooldown_seconds - elapsed:.0f}s"
        return True, "V14.9_ENTRY_PROTECTION_CLEAR"

    def _v14_should_exit(self, option_ltp, nifty_ltp, report=None, now=None):
        """
        Primary exit = NIFTY structure invalidation confirmed with option weakness.
        Premium-only emergency SL is capped at 80 points by default.
        A temporary premium dip alone does not exit a trade.
        """
        if self.position != "LONG" or option_ltp is None:
            return False, None

        report = report or self.last_report_snapshot or {}
        if now is not None:
            now_dt = now if now.tzinfo is not None else now.replace(tzinfo=IST)
        else:
            parsed = self._parse_timestamp(self._now())
            now_dt = parsed.replace(tzinfo=IST) if (parsed and parsed.tzinfo is None) else (parsed or datetime.now(IST))
        now = now_dt
        if v16_rules.enabled(self):
            return v16_rules.should_exit(self, option_ltp, nifty_ltp, report, now)
        option_ltp = float(option_ltp)
        self._v14_update_trailing(option_ltp, nifty_ltp)

        entry_dt = self._parse_timestamp(self.entry_time)
        in_grace = False
        if entry_dt is not None:
            in_grace = (now - entry_dt.replace(tzinfo=IST)).total_seconds() < self.v14_entry_grace_seconds

        if not in_grace and self.v14_emergency_sl is not None and option_ltp <= self.v14_emergency_sl:
            return True, "V14_EMERGENCY_SL"

        if not in_grace and self.v14_trailing_sl is not None and option_ltp <= self.v14_trailing_sl:
            return True, "V14_TRAILING_SL" if self.v14_trailing_active else "V14_PROFIT_LOCK"

        if not in_grace and self.stop_loss is not None:
            support = getattr(self, "v14_support", None)
            resistance = getattr(self, "v14_resistance", None)
            if nifty_ltp is not None and hasattr(self, "_v11_update_nifty_structure") and hasattr(self, "_v14_structure_levels"):
                self._v11_update_nifty_structure(float(nifty_ltp), now)
                cur_support, cur_resistance = self._v14_structure_levels(nifty_ltp)
                if cur_support is not None:
                    support = cur_support
                if cur_resistance is not None:
                    resistance = cur_resistance

            bias_norm = normalize_bias(self.original_signal)
            structure_broken = False
            if nifty_ltp is not None:
                buffer = getattr(self, "v14_structure_buffer", 5.0)
                if bias_norm == "BEARISH":
                    # For PE (Bearish), structure is broken if spot rallies ABOVE resistance
                    if resistance is not None:
                        structure_broken = float(nifty_ltp) > float(resistance) + buffer
                else:
                    # For CE (Bullish), structure is broken if spot drops BELOW support
                    if support is not None:
                        structure_broken = float(nifty_ltp) < float(support) - buffer

            sl_val = float(self.stop_loss)
            noise_floor = sl_val - getattr(self, "v14_sl_noise_buffer", 4.0)

            if option_ltp <= noise_floor:
                # Option dropped below the protective noise floor -> definitive stop loss hit
                return True, "STOP_LOSS"
            elif option_ltp <= sl_val:
                # Option is in the noise band (e.g. 87.0 - 90.0 on a 90.0 SL)
                if structure_broken:
                    # Confirmed by Nifty spot breaking technical structure (support for CE, resistance for PE)
                    return True, "STOP_LOSS_STRUCTURE_CONFIRMED"
                else:
                    # Spot structure is holding; check consecutive tick persistence to filter 1-tick wicks
                    self.v14_sl_breach_count = getattr(self, "v14_sl_breach_count", 0) + 1
                    req_confirmations = 2 if getattr(self, "entry_mode", "NORMAL") == "SCALP" else getattr(self, "v14_sl_confirmations_required", 3)
                    if self.v14_sl_breach_count >= req_confirmations:
                        return True, "STOP_LOSS_SUSTAINED"
            else:
                # Option is safely above SL -> Reset breach counter
                self.v14_sl_breach_count = 0

        # V14.9: confirmed neutral/reversal exits apply to NORMAL and SCALP.
        # Require two fresh Stage 9 reports so one transient refresh cannot close a trade.
        if not in_grace:
            current_bias = normalize_bias(report.get("aggregated_bias"))
            technical_bias = normalize_bias(report.get("technical_bias"))
            opposite = ((self.original_signal == "BULLISH" and current_bias == "BEARISH" and technical_bias == "BEARISH")
                        or (self.original_signal == "BEARISH" and current_bias == "BULLISH" and technical_bias == "BULLISH"))
            # Neutral/WAIT is missing direction, not confirmation of reversal.
            # SCALP keeps its dedicated reversal counter below.
            context_bad = opposite and self.entry_mode != "SCALP"
            with self.position_lock:
                if self.v149_context_exit_report_sequence != self.stage9_report_sequence:
                    self.v149_context_exit_count = self.v149_context_exit_count + 1 if context_bad else 0
                    self.v149_context_exit_report_sequence = self.stage9_report_sequence
            if self.v149_context_exit_count >= 2:
                return True, "V14_V149_CONFIRMED_NEUTRAL_OR_REVERSAL"

        # A scalp must either progress promptly or leave.  A confirmed opposite
        # Stage 9/technical signal is counted twice so one stale report cannot
        # close a position, but a real reversal is not allowed to become a
        # normal stagnation loss.
        if self.entry_mode == "SCALP" and not in_grace and entry_dt is not None:
            held_minutes = (now - entry_dt.replace(tzinfo=IST)).total_seconds() / 60.0
            current_bias = normalize_bias(report.get("aggregated_bias"))
            technical_bias = normalize_bias(report.get("technical_bias"))
            opposite = ((self.original_signal == "BULLISH" and current_bias == "BEARISH" and technical_bias == "BEARISH")
                        or (self.original_signal == "BEARISH" and current_bias == "BULLISH" and technical_bias == "BULLISH"))
            with self.position_lock:
                if self.last_scalp_reversal_report_sequence != self.stage9_report_sequence:
                    self.scalp_reversal_count = self.scalp_reversal_count + 1 if opposite else 0
                    self.last_scalp_reversal_report_sequence = self.stage9_report_sequence
            if self.scalp_reversal_count >= self.scalp_reversal_confirmations:
                return True, "V14_SCALP_SIGNAL_REVERSAL"
            if held_minutes >= self.scalp_max_hold_minutes:
                if option_ltp - float(self.entry_price) < self.scalp_min_progress_points:
                    return True, "V14_SCALP_TIME_STOP"

        # Avoid keeping a flat position alive for hours when momentum has
        # disappeared. Once the configured time has elapsed, close only if
        # the trade has not achieved meaningful profit and trailing protection
        # is not active.
        if not in_grace and entry_dt is not None and self.stagnation_minutes > 0:
            held_minutes = (now - entry_dt.replace(tzinfo=IST)).total_seconds() / 60.0
            if held_minutes >= self.stagnation_minutes and not self.v14_trailing_active:
                if option_ltp - float(self.entry_price) < self.stagnation_min_profit_points:
                    return True, "V14_STAGNATION_TIME_STOP"

        if nifty_ltp is None or in_grace:
            return False, None

        self._v11_update_nifty_structure(float(nifty_ltp), now)
        support, _ = self._v14_structure_levels(nifty_ltp)
        if support is None:
            return False, None

        structure_broken = float(nifty_ltp) < float(support) - getattr(self, "v14_structure_buffer", 5.0)
        option_weak = option_ltp <= float(self.entry_price) - getattr(self, "v14_option_weak_points", 8.0)

        self.v14_structure_break_count = (
            getattr(self, "v14_structure_break_count", 0) + 1 if structure_broken else 0
        )
        self.v14_option_weak_count = (
            getattr(self, "v14_option_weak_count", 0) + 1 if option_weak else 0
        )

        if (
            self.v14_structure_break_count >= getattr(self, "v14_structure_confirmations", 2)
            and self.v14_option_weak_count >= 1
        ):
            print(
                f"[{self._now()}] V14 STRUCTURE EXIT | "
                f"NIFTY={nifty_ltp:.2f} | SUPPORT={support:.2f} | "
                f"OPTION={option_ltp:.2f}"
            )
            return True, "V14_NIFTY_STRUCTURE_BREAK"

        return False, None

    # V11 intelligent SL / trailing
    # ------------------------------------------------------------------

    def _v11_update_nifty_structure(self, nifty_price, now=None):
        """Keep short volatility and bounded session structure histories."""
        if nifty_price is None:
            return
        now = now or datetime.now(IST)
        observation = (now, float(nifty_price))
        self.v11_recent_nifty.append(observation)
        cutoff = now - timedelta(minutes=8)
        self.v11_recent_nifty = [
            (ts, px) for ts, px in self.v11_recent_nifty if ts >= cutoff
        ]
        session_start = now.replace(hour=9, minute=15, second=0, microsecond=0)
        self.v14_session_nifty = [
            (ts, px) for ts, px in self.v14_session_nifty if ts >= session_start
        ]
        self.v14_session_nifty.append(observation)
        self.v14_session_nifty = self.v14_session_nifty[-3600:]

    def _v11_structure_level(self, direction="LONG"):
        """Recent swing level used as a confirmation boundary."""
        prices = [p for _, p in self.v11_recent_nifty]
        if len(prices) < 8:
            return None
        recent = prices[-min(20, len(prices)):]
        return min(recent) if direction == "LONG" else max(recent)

    def _v11_initial_risk(self, option_entry, report):
        """Adaptive option risk based on recent NIFTY movement and confirmation."""
        base = float(self.sl_points or 40.0)
        prices = [p for _, p in self.v11_recent_nifty]

        if len(prices) >= 8:
            recent = prices[-20:]
            moves = [abs(recent[i] - recent[i - 1]) for i in range(1, len(recent))]
            avg_move = sum(moves) / len(moves) if moves else 0.0
        else:
            avg_move = 0.0

        volatility_component = max(15.0, min(70.0, avg_move * 5.0))

        quality = normalize_label(report.get("signal_quality"))
        confidence = normalize_label(report.get("confidence"))
        volume = normalize_label(report.get("volume_status"))

        score = 0
        if quality in ("STRONG", "HIGH"):
            score += 2
        elif quality in ("MEDIUM", "NORMAL"):
            score += 1
        if confidence in ("STRONG", "HIGH"):
            score += 2
        elif confidence in ("MEDIUM", "NORMAL"):
            score += 1
        if volume == "HIGH":
            score += 1
        elif volume == "LOW":
            score -= 1

        if score >= 4:
            risk = max(25.0, min(base, volatility_component))
        elif score >= 2:
            risk = max(30.0, min(base * 1.20, volatility_component + 10.0))
        else:
            risk = max(35.0, min(base * 1.50, volatility_component + 20.0))

        emergency = min(120.0, max(base * 2.0, risk * 1.75))

        return risk, emergency

    def _v11_init_trade_state(self, nifty_ltp, option_ltp, report):
        self.v11_entry_nifty = float(nifty_ltp)
        self.v11_peak_option = float(option_ltp)
        self.v11_trailing_active = False
        self.v11_trailing_sl = None
        self.v11_structure_break_count = 0

        risk, emergency = self._v11_initial_risk(option_ltp, report)
        self.stop_loss = float(option_ltp) - risk
        self.v11_emergency_sl = float(option_ltp) - emergency

        print(
            f"[{self._now()}] V11 RISK SETUP | "
            f"Entry={option_ltp:.2f} | InitialSL={self.stop_loss:.2f} "
            f"| Risk={risk:.1f}pts | EmergencySL={self.v11_emergency_sl:.2f} "
            f"| NIFTY={nifty_ltp:.2f}"
        )

    def _v11_update_trailing(self, option_ltp):
        if option_ltp is None or self.entry_price is None:
            return

        option_ltp = float(option_ltp)
        self.v11_peak_option = max(
            float(self.v11_peak_option or option_ltp), option_ltp
        )

        profit = option_ltp - float(self.entry_price)

        if profit >= self.v11_trailing_trigger and not self.v11_trailing_active:
            self.v11_trailing_active = True
            self.v11_trailing_sl = float(self.entry_price) + self.v11_profit_lock_points
            print(
                f"[{self._now()}] V11 TRAILING ACTIVATED | "
                f"Profit={profit:.1f} | SL={self.v11_trailing_sl:.2f}"
            )

        if self.v11_trailing_active:
            candidate = self.v11_peak_option - self.v11_trailing_distance
            candidate = max(
                candidate,
                float(self.entry_price) + self.v11_profit_lock_points,
            )
            if self.v11_trailing_sl is None or candidate > self.v11_trailing_sl:
                self.v11_trailing_sl = candidate
                print(
                    f"[{self._now()}] V11 TRAILING UPDATE | "
                    f"Peak={self.v11_peak_option:.2f} | SL={candidate:.2f}"
                )

    def _v11_should_exit(self, option_ltp, nifty_ltp, report=None):
        """
        Intelligent exit:
        - Emergency premium cap always protects against a runaway loss.
        - A normal premium dip is not enough by itself.
        - Trailing protects profit after the trade proves itself.
        - NIFTY structure must break twice before a structure exit.
        """
        if self.position != "LONG" or option_ltp is None:
            return False, None

        report = report or self.last_report_snapshot or {}
        option_ltp = float(option_ltp)

        self._v11_update_trailing(option_ltp)

        if self.v11_emergency_sl is not None and option_ltp <= self.v11_emergency_sl:
            return True, "V11_EMERGENCY_SL"

        if self.v11_trailing_active and self.v11_trailing_sl is not None:
            if option_ltp <= self.v11_trailing_sl:
                return True, "V11_TRAILING_SL"

        if nifty_ltp is not None:
            self._v11_update_nifty_structure(nifty_ltp)
            structure = self._v11_structure_level("LONG")

            if structure is not None:
                broken = float(nifty_ltp) < float(structure) - 5.0
                self.v11_structure_break_count = (
                    self.v11_structure_break_count + 1 if broken else 0
                )

                if self.v11_structure_break_count >= 2:
                    return True, "V11_NIFTY_STRUCTURE_BREAK"

        return False, None

    def update_reference_price(self, price):
        if price is not None:
            self.reference_price = float(price)

    def _start_pre_spike_episode(self, direction, anchor_price, extreme, current_time):
        self.pre_spike_active = True
        self.pre_spike_direction = direction
        self.pre_spike_anchor_price = float(anchor_price)
        self.pre_spike_extreme_price = float(extreme)
        self.pre_spike_last_price = float(extreme)
        self.pre_spike_episode_id = (
            f"PS-{current_time.strftime('%Y%m%d-%H%M%S')}-"
            f"{direction}-{round(anchor_price)}-{round(extreme)}"
        )
        self.pre_spike_alert_written = False
        self.pre_spike_last_alert_ts = None

    def _close_pre_spike_episode(self):
        closed_direction = self.pre_spike_direction
        self.pre_spike_active = False
        self.pre_spike_direction = None
        self.pre_spike_extreme_price = None
        self.pre_spike_anchor_price = None
        self.pre_spike_last_price = None
        self.pre_spike_episode_id = None
        self.pre_spike_alert_written = False
        self.pre_spike_last_alert_ts = None
        self.last_pre_spike_alert_time = None
        self.last_pre_spike_alert_direction = None
        if closed_direction:
            self.last_pre_spike_alert_by_direction.pop(closed_direction, None)

    def _near_atm_oi_snapshot(self, spot_price, contracts_by_symbol, quote_map, strikes_each_side=2):
        """Build a small CE/PE near-ATM OI/LTP snapshot for audit/Telegram."""
        if spot_price is None:
            return []

        contracts = list(contracts_by_symbol.values())
        strikes = sorted({int(round(float(c.get("strike", 0)))) for c in contracts if c.get("strike")})
        if not strikes:
            return []

        atm = min(strikes, key=lambda s: abs(s - float(spot_price)))
        center = strikes.index(atm)
        chosen = set(strikes[max(0, center - strikes_each_side): center + strikes_each_side + 1])

        rows = []
        for symbol, contract in contracts_by_symbol.items():
            strike = int(round(float(contract.get("strike", 0))))
            opt_type = str(contract.get("instrument_type") or contract.get("option_type") or "").upper()
            if strike not in chosen or opt_type not in ("CE", "PE"):
                continue
            q = quote_map.get(symbol) or quote_map.get(f"NFO:{symbol}") or {}
            rows.append({
                "type": opt_type,
                "strike": strike,
                "distance": round(strike - float(spot_price), 2),
                "ltp": q.get("last_price"),
                "oi": q.get("oi"),
                "volume": q.get("volume"),
            })

        return sorted(rows, key=lambda r: (r["strike"], 0 if r["type"] == "CE" else 1))

    def _recent_duplicate_pre_spike_exists(self, direction, episode_id):
        try:
            if not self.csv_path.exists():
                return False
            with self.csv_path.open("r", newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            for row in reversed(rows[-100:]):
                if (row.get("event") or "").upper() != "PRE_SPIKE_WATCH":
                    continue
                if (row.get("spike_direction") or "").upper() != direction.upper():
                    continue
                if (row.get("trade_id") or "").strip():
                    continue
                if episode_id and episode_id in (row.get("notes") or ""):
                    return True
            return False
        except Exception:
            return False

    def detect_pre_spike(self, current_price, current_time=None):
        """
        V10 PRE-SPIKE state machine.

        Rules:
        1. One alert is generated when the excursion first enters the
           PRE-SPIKE band.
        2. While that episode remains active, no second PRE-SPIKE alert is
           generated, even if the rolling window continues to report the
           same excursion.
        3. A new episode can start only after a genuine retracement from
           the episode extreme by pre_spike_rearm_points.
        4. An open position suppresses PRE-SPIKE completely.
        """
        if current_time is None:
            current_time = datetime.now(IST)

        if not is_spike_monitoring_allowed(current_time) or current_price is None:
            return False, None, None, None, None, None, None

        with self.position_lock:
            if self.position is not None:
                return False, None, None, None, None, None, None

            if self.spike_active or len(self.price_history) < 2:
                return False, None, None, None, None, None, None

            current_price = float(current_price)
            prices = [float(p) for _, p in self.price_history]
            start_price = prices[0]
            peak_price = max(prices)
            low_price = min(prices)

            up_excursion = peak_price - start_price
            down_excursion = start_price - low_price

            if up_excursion >= down_excursion:
                direction = "UP"
                excursion = up_excursion
                extreme = peak_price
            else:
                direction = "DOWN"
                excursion = down_excursion
                extreme = low_price

            # Existing episode: update its extreme, then wait for real
            # retracement. Do NOT emit another alert.
            if self.pre_spike_active:
                if direction != self.pre_spike_direction:
                    # Direction reversal does not automatically create a
                    # second alert. The old episode must first re-arm.
                    return False, None, None, None, None, None, None

                if direction == "UP":
                    self.pre_spike_extreme_price = max(
                        float(self.pre_spike_extreme_price),
                        float(extreme),
                    )
                    retracement = (
                        self.pre_spike_extreme_price - current_price
                    )
                else:
                    self.pre_spike_extreme_price = min(
                        float(self.pre_spike_extreme_price),
                        float(extreme),
                    )
                    retracement = (
                        current_price - self.pre_spike_extreme_price
                    )

                self.pre_spike_last_price = current_price

                if retracement >= self.pre_spike_rearm_points:
                    self._close_pre_spike_episode()
                    # Reset the rolling baseline at the re-arm price. Without
                    # this, stale samples from the old move can immediately
                    # satisfy the PRE-SPIKE threshold again on the next scan.
                    self.price_history = [(current_time, current_price)]
                    self.spike_start_price = current_price
                    self.pre_spike_anchor_price = current_price
                    # Do not immediately fire a second alert in the same
                    # callback. A subsequent scan must establish a clean,
                    # new episode from the new baseline.
                    return False, None, None, None, None, None, None

                return False, None, None, None, None, None, None

            # New episode: only the first transition into the pre-spike band
            # may produce an alert.
            if self.pre_spike_points <= excursion < self.spike_points:
                self._start_pre_spike_episode(
                    direction=direction,
                    anchor_price=start_price,
                    extreme=extreme,
                    current_time=current_time,
                )
                return (
                    True,
                    direction,
                    round(start_price, 2),
                    round(current_price, 2),
                    round(peak_price, 2),
                    round(low_price, 2),
                    round(excursion, 2),
                )

        return False, None, None, None, None, None, None

    def detect_spike(self, current_price, current_time=None):
        """Detect rolling NIFTY spikes only during the strategy market window."""
        if current_time is None:
            current_time = datetime.now(IST)

        # Defensive protection: every spike-detection caller must obey
        # 09:15-15:25 IST, including handle_report()/Stage 9 callbacks.
        if not is_spike_monitoring_allowed(current_time):
            return False, None, None, None, None, None, None

        if current_price is None:
            return False, None, None, None, None, None, None

        current_price = float(current_price)

        with self.position_lock:
            if self.last_spike_sample_time is not None:
                time_since_sample = (current_time - self.last_spike_sample_time).total_seconds()
                if time_since_sample < self.spike_sample_interval_seconds:
                    return False, None, None, None, None, None, None
            self.last_spike_sample_time = current_time

            self.price_history.append((current_time, current_price))
            cutoff_time = current_time - timedelta(minutes=self.spike_window_minutes)
            self.price_history = [(t, p) for t, p in self.price_history if t >= cutoff_time]

            if len(self.price_history) < 2:
                return False, None, None, None, None, None, None

            self.spike_start_price = self.price_history[0][1]
            start_price = self.spike_start_price
            prices = [p for _, p in self.price_history]
            peak_price = max(prices)
            low_price = min(prices)

            upward_excursion = peak_price - start_price
            downward_excursion = start_price - low_price

            if upward_excursion > downward_excursion:
                max_excursion = upward_excursion
                direction = "UP"
            else:
                max_excursion = downward_excursion
                direction = "DOWN"

            # Treat a spike as an episode anchored to the actual trigger
            # extreme. Do NOT re-arm merely because the rolling 3-minute
            # window changes its first sample; that was the source of the
            # repeated 31-34 point alerts seen in the market log.
            if self.spike_active:
                if self.spike_direction == "UP" and self.spike_extreme_price is not None:
                    retraced = current_price <= (self.spike_extreme_price - self.spike_rearm_points)
                elif self.spike_direction == "DOWN" and self.spike_extreme_price is not None:
                    retraced = current_price >= (self.spike_extreme_price + self.spike_rearm_points)
                else:
                    retraced = False

                if not retraced:
                    return False, None, None, None, None, None, None

                # Genuine retracement: close the old episode and start a fresh
                # baseline at the current price so old rolling-window samples
                # cannot immediately retrigger the same move.
                self.spike_active = False
                self.spike_direction = None
                self.spike_extreme_price = None
                self.last_spike_alert_time = None
                self.last_spike_alert_direction = None
                self.last_pre_spike_alert_time = None
                self.last_pre_spike_alert_direction = None
                self.price_history = [(current_time, current_price)]
                self.spike_start_price = current_price
                return False, None, None, None, None, None, None

            if max_excursion >= self.spike_points:
                self.spike_active = True
                self.spike_direction = direction
                self.spike_extreme_price = peak_price if direction == "UP" else low_price
                self.last_spike_alert_time = current_time
                self.last_spike_alert_direction = direction
                self.v14_breakout_confirm_count = 0
                self.v14_breakout_confirm_direction = direction
                self.v14_breakout_notified_episode = None
                self.v14_breakout_gate_consumed = False
                self.pre_spike_active = True
                self.pre_spike_direction = direction
                self.pre_spike_extreme_price = self.spike_extreme_price
                self.pre_spike_alert_written = False
                self.pre_spike_last_alert_ts = datetime.now(IST)
                return (
                    True,
                    direction,
                    round(start_price, 2),
                    round(current_price, 2),
                    round(peak_price, 2),
                    round(low_price, 2),
                    round(max_excursion, 2),
                )

            return False, None, None, None, None, None, None

    def _pre_spike_is_still_early(self, direction, anchor_price, extreme_price, kite_client=None, fallback_price=None):
        """Return True only while the move is still below confirmed-spike size.

        PRE-SPIKE can be detected at one sample and then spend time doing NFO
        lookups before Telegram is called. Re-check the live NIFTY price first;
        otherwise a fast move can turn an early warning into a late notification.
        """
        try:
            live_price = None
            if kite_client is not None:
                live_price = get_nifty_spot_ltp(kite_client)
            if live_price is None:
                live_price = fallback_price
            if live_price is None or anchor_price is None:
                return True

            anchor = float(anchor_price)
            live = float(live_price)
            extreme = float(extreme_price) if extreme_price is not None else live
            direction = str(direction or "").upper()

            if direction == "UP":
                effective_extreme = max(extreme, live)
                excursion = effective_extreme - anchor
            elif direction == "DOWN":
                effective_extreme = min(extreme, live)
                excursion = anchor - effective_extreme
            else:
                return False

            return excursion < float(self.spike_points)
        except Exception as exc:
            log_error_once(
                "PRE_SPIKE_FRESHNESS",
                f"Pre-spike freshness check failed: {type(exc).__name__}",
            )
            # Fail closed: if freshness cannot be verified, do not send the
            # early-warning alert.
            return False

    def _handle_pre_spike_event(self, pre_result, kite_client=None, report=None):
        """Send one early momentum WATCH alert. Never opens a trade."""
        if not pre_result or not pre_result[0]:
            return False

        if not is_spike_monitoring_allowed():
            return False

        report = dict(report or self.last_report_snapshot or {})
        with self.position_lock:
            if self.position is not None:
                return False
            episode_id = self.pre_spike_episode_id
            if not episode_id or self.pre_spike_alert_written:
                return False

            # This handler must be one-shot per episode.
            self.pre_spike_alert_written = True
        _, direction, start_price, current_price, peak_price, low_price, excursion_points = pre_result

        # The detector may have crossed the PRE-SPIKE band while the handler
        # was running. Re-check the live spot immediately before any option
        # lookup or Telegram work. If the confirmed-spike threshold has already
        # been reached, suppress this stale PRE-SPIKE alert.
        if not self._pre_spike_is_still_early(
            direction, start_price, peak_price if direction == "UP" else low_price,
            kite_client=kite_client, fallback_price=current_price,
        ):
            with self.position_lock:
                self.pre_spike_alert_written = True
            print(
                f"[{self._now()}] [PRE-SPIKE SUPPRESSED] {direction} move is already at/above "
                f"confirmed threshold"
            )
            return False

        # Episode + CSV duplicate protection.
        now_dt = datetime.now(IST)
        if self._recent_duplicate_pre_spike_exists(direction, episode_id):
            return False
        self.last_pre_spike_alert_time = now_dt
        self.last_pre_spike_alert_direction = direction
        self.last_pre_spike_alert_by_direction[direction] = now_dt

        atm_strike = None
        ce_ltp = pe_ltp = None
        expiry_display = None
        ce_status = pe_status = "NO_LOOKUP"

        if current_price is not None and kite_client is not None:
            try:
                if not NFO_CACHE_LOADED:
                    refresh_nfo_cache(kite_client)

                # For PRE-SPIKE we deliberately do not require the premium band:
                # this is a watch alert, not an entry recommendation.
                ce_strike = select_atm_strike(
                    current_price, kite_client=kite_client,
                    option_type="CE", require_premium=False
                )
                pe_strike = select_atm_strike(
                    current_price, kite_client=kite_client,
                    option_type="PE", require_premium=False
                )
                if ce_strike is not None and pe_strike is not None and ce_strike == pe_strike:
                    atm_strike = ce_strike
                elif ce_strike is not None:
                    atm_strike = ce_strike
                elif pe_strike is not None:
                    atm_strike = pe_strike

                if atm_strike is not None:
                    expiry_date, expiry_display = get_nearest_weekly_nifty_expiry(kite_client)
                    if expiry_date is not None:
                        _, ce_ltp, ce_status = get_option_ltp_with_debug(
                            kite_client, atm_strike, "CE", expiry=expiry_date
                        )
                        _, pe_ltp, pe_status = get_option_ltp_with_debug(
                            kite_client, atm_strike, "PE", expiry=expiry_date
                        )
            except Exception as exc:
                log_error_once(
                    "PRE_SPIKE_OPTION_LOOKUP",
                    f"Pre-spike CE/PE lookup failed: {type(exc).__name__}",
                )

        signed_excursion_points = (
            -abs(float(excursion_points)) if direction == "DOWN"
            else abs(float(excursion_points))
        )
        # Use the actual episode anchor and directional extreme so Telegram's
        # displayed range always agrees with the reported point excursion.
        display_start = float(self.pre_spike_anchor_price or start_price)
        display_end = float(peak_price if direction == "UP" else low_price)
        signed_nifty_move = display_end - display_start
        # Option lookup can itself take time. Verify freshness one final time
        # immediately before queueing the Telegram alert.
        if not self._pre_spike_is_still_early(
            direction, display_start, display_end,
            kite_client=kite_client, fallback_price=current_price,
        ):
            with self.position_lock:
                self.pre_spike_alert_written = True
            print(
                f"[{self._now()}] [PRE-SPIKE SUPPRESSED] move completed during option lookup"
            )
            return False

        self.telegram_gui.pre_spike({
            "direction": direction,
            "nifty_move": f"{display_start:.0f} to {display_end:.0f} ({signed_nifty_move:+.1f} pts)",
            "spike_points": signed_excursion_points,
            "window": f"{self.spike_window_minutes} min",
            "strike": atm_strike,
            "ce_ltp": ce_ltp,
            "pe_ltp": pe_ltp,
            "option_expiry": expiry_display,
            "bias": report.get("aggregated_bias") or "UNKNOWN",
            "volume": report.get("volume_status") or "UNKNOWN",
            "pcr": report.get("pcr"),
            "watch_type": "CE" if direction == "UP" else "PE",
            "trade_id": None,
            "event_type": "PRE_SPIKE_WATCH",
            "entry_allowed": False,
        })

        self._log_event(
            event="PRE_SPIKE_WATCH", side="", entry_price="", exit_price="", pnl="",
            stop_loss="", target="",
            reason=f"PRE_SPIKE_{direction}_{excursion_points:.1f}_pts",
            bias=report.get("aggregated_bias") or "",
            consistency=report.get("bias_consistency") or "",
            confidence=report.get("confidence") or "",
            quality=report.get("signal_quality") or "",
            volume_status=report.get("volume_status") or "",
            pcr=report.get("pcr") or "",
            notes=(
                f"Episode={episode_id} State=PRE_SPIKE_ACTIVE "
                f"Rearm={self.pre_spike_rearm_points:.1f}pts "
                f"Start={start_price:.0f} Peak={peak_price:.0f} "
                f"Low={low_price:.0f} CE={ce_ltp} PE={pe_ltp} "
                f"CE_STATUS={ce_status} PE_STATUS={pe_status}"
            ),
            spike_detected="PRE",
            spike_direction=direction,
            spike_points=excursion_points,
            spike_window_minutes=self.spike_window_minutes,
            trade_id="",
        )
        with self.position_lock:
            self.pre_spike_alert_written = True
        print(
            f"[{self._now()}] [PRE-SPIKE WATCH] Direction={direction} | "
            f"Move={signed_excursion_points:+.1f}pts | "
            f"Watch={'CE' if direction == 'UP' else 'PE'} | "
            f"Re-arm={self.pre_spike_rearm_points:.1f}pts"
        )
        return True

    def _v14_consolidation_breakout_state(self, current_price, direction, now=None):
        """Evaluate the pre-spike range and require a confirmed S/R break."""
        if current_price is None:
            return {"consolidating": False, "breakout": False, "confirmed": False}

        now = now or datetime.now(IST)
        cutoff = now - timedelta(minutes=self.v14_consolidation_window_minutes)
        # Exclude the latest minute so the breakout does not redefine its own
        # support/resistance.
        base_cutoff = now - timedelta(minutes=1)
        observations = [
            (ts, float(px)) for ts, px in self.v14_session_nifty
            if ts >= cutoff and ts <= base_cutoff
        ]
        if len(observations) < 20:
            self.v14_breakout_confirm_count = 0
            return {
                "consolidating": False, "breakout": False, "confirmed": False,
                "reason": "INSUFFICIENT_RANGE_HISTORY"
            }

        duration_minutes = (
            observations[-1][0] - observations[0][0]
        ).total_seconds() / 60.0
        prices = [px for _, px in observations]
        support = min(prices)
        resistance = max(prices)
        range_points = resistance - support
        range_pct = range_points / max(abs(float(current_price)), 1.0)

        consolidating = (
            duration_minutes >= self.v14_consolidation_min_minutes
            and range_pct <= self.v14_consolidation_max_range_pct
        )

        direction = str(direction or "").upper()
        if direction == "UP":
            breakout = float(current_price) > resistance + self.v14_breakout_buffer_points
        elif direction == "DOWN":
            breakout = float(current_price) < support - self.v14_breakout_buffer_points
        else:
            breakout = False

        if consolidating and breakout:
            if self.v14_breakout_confirm_direction == direction:
                self.v14_breakout_confirm_count += 1
            else:
                self.v14_breakout_confirm_direction = direction
                self.v14_breakout_confirm_count = 1
        else:
            self.v14_breakout_confirm_count = 0
            self.v14_breakout_confirm_direction = direction

        return {
            "consolidating": consolidating,
            "breakout": breakout,
            "confirmed": (
                consolidating and breakout
                and self.v14_breakout_confirm_count >= self.v14_breakout_confirmations_required
            ),
            "support": support,
            "resistance": resistance,
            "range_points": range_points,
            "range_pct": range_pct,
            "duration_minutes": duration_minutes,
            "confirmations": self.v14_breakout_confirm_count,
            "reason": "CONFIRMED" if (
                consolidating and breakout
                and self.v14_breakout_confirm_count >= self.v14_breakout_confirmations_required
            ) else "WAIT_CONFIRMATION",
        }

    def _v14_spike_entry_gate(self, current_price, bias, now=None):
        """Require consolidation + confirmed breakout after a recent spike."""
        now = now or datetime.now(IST)
        if (
            self.last_spike_alert_time is None
            or (now - self.last_spike_alert_time).total_seconds()
            > self.v14_spike_entry_window_minutes * 60
        ):
            return True, None

        direction = str(self.last_spike_alert_direction or "").upper()
        normalized = normalize_bias(bias)
        expected = "UP" if normalized == "BULLISH" else "DOWN" if normalized == "BEARISH" else ""
        state = self._v14_consolidation_breakout_state(current_price, direction, now)

        if expected != direction:
            state["reason"] = "SPIKE_DIRECTION_CONFLICT"
            return False, state
        if not state.get("consolidating"):
            state["reason"] = "WAIT_CONSOLIDATION"
            return False, state
        if not state.get("breakout"):
            state["reason"] = "WAIT_BREAKOUT"
            return False, state
        if not state.get("confirmed"):
            state["reason"] = "WAIT_BREAKOUT_CONFIRMATION"
            return False, state

        self.v14_breakout_gate_consumed = True
        return True, state

    def _v14_evaluate_price_momentum_and_structure_gates(self, nifty_ltp, bias, now=None):
        """Guard against:
        1. Entering into an active adverse move (falling knife on CE / rising knife on PE).
        2. Buying right under resistance ceiling (CE) or selling right over support floor (PE).
        3. Entering false/unconfirmed breakouts with insufficient clearance.
        """
        if nifty_ltp is None:
            return True, "PRICE_UNAVAILABLE"

        current_px = float(nifty_ltp)
        bias_norm = normalize_bias(bias)
        now_ist = now or datetime.now(IST)

        # -------------------------------------------------------------
        # 1. Micro-Momentum Gate (Anti-Falling-Knife / Anti-Rising-Knife)
        # -------------------------------------------------------------
        if len(self.v14_session_nifty) >= 8:
            cutoff_5m = now_ist - timedelta(minutes=5)
            recent_5m = [
                (ts, float(px)) for ts, px in self.v14_session_nifty
                if ts >= cutoff_5m
            ]
            if len(recent_5m) >= 6:
                recent_prices = [px for _, px in recent_5m]
                peak_5m = max(recent_prices)
                trough_5m = min(recent_prices)

                cutoff_1m = now_ist - timedelta(minutes=1)
                recent_1m = [
                    float(px) for ts, px in self.v14_session_nifty
                    if ts >= cutoff_1m
                ]

                if bias_norm == "BULLISH":
                    drop_from_peak = peak_5m - current_px
                    if drop_from_peak >= 8.0 and current_px <= (trough_5m + 2.5):
                        return False, (
                            f"FALLING_KNIFE_PULLBACK_UNCONFIRMED: recent drop {drop_from_peak:.1f}pts "
                            f"(peak {peak_5m:.2f} -> current {current_px:.2f}) without bounce confirmation"
                        )
                    if len(recent_1m) >= 4 and (recent_1m[0] - recent_1m[-1]) >= 4.5:
                        return False, (
                            f"RAPID_DOWNWARD_VELOCITY: 1-min drop {recent_1m[0] - recent_1m[-1]:.1f}pts"
                        )

                elif bias_norm == "BEARISH":
                    surge_from_trough = current_px - trough_5m
                    if surge_from_trough >= 8.0 and current_px >= (peak_5m - 2.5):
                        return False, (
                            f"RISING_KNIFE_PULLBACK_UNCONFIRMED: recent surge {surge_from_trough:.1f}pts "
                            f"(trough {trough_5m:.2f} -> current {current_px:.2f}) without rejection confirmation"
                        )
                    if len(recent_1m) >= 4 and (recent_1m[-1] - recent_1m[0]) >= 4.5:
                        return False, (
                            f"RAPID_UPWARD_VELOCITY: 1-min surge {recent_1m[-1] - recent_1m[0]:.1f}pts"
                        )

        # -------------------------------------------------------------
        # 2. Structure / S-R Ceiling & Floor Proximity Gate
        # -------------------------------------------------------------
        support, resistance = self._v14_structure_levels(current_px)
        if support is not None and resistance is not None:
            range_points = float(resistance) - float(support)
            if range_points >= 10.0:
                if bias_norm == "BULLISH":
                    if (resistance - 2.5) <= current_px < resistance:
                        return False, (
                            f"APPROACHING_RESISTANCE_CEILING: spot {current_px:.2f} is only "
                            f"{resistance - current_px:.2f}pts below resistance {resistance:.2f}; insufficient room to target"
                        )
                    elif resistance <= current_px < (resistance + 2.5):
                        return False, (
                            f"RESISTANCE_CEILING_TRAP: spot {current_px:.2f} is only "
                            f"+{current_px - resistance:.2f}pts above resistance {resistance:.2f}; requires >=2.5pts clearance"
                        )

                elif bias_norm == "BEARISH":
                    if support < current_px <= (support + 2.5):
                        return False, (
                            f"APPROACHING_SUPPORT_FLOOR: spot {current_px:.2f} is only "
                            f"{current_px - support:.2f}pts above support {support:.2f}; insufficient room to target"
                        )
                    elif (support - 2.5) < current_px <= support:
                        return False, (
                            f"SUPPORT_FLOOR_TRAP: spot {current_px:.2f} is only "
                            f"-{support - current_px:.2f}pts below support {support:.2f}; requires >=2.5pts clearance"
                        )

        return True, "STRUCTURE_AND_MOMENTUM_CONFIRMED"

    def _handle_spike_event(self, spike_result, kite_client=None, report=None):
        """Publish and log one spike event from either fast sampling or Stage 9."""
        if not spike_result or not spike_result[0]:
            return False

        if not is_spike_monitoring_allowed():
            return False
        report = dict(report or self.last_report_snapshot or {})
        _, direction, start_price, current_price, peak_price, low_price, excursion_points = spike_result

        # Defensive duplicate guard for the confirmed event. It uses its own
        # "last notified" stamp: detect_spike() stamps last_spike_alert_time
        # just before this handler runs, so guarding on that stamp silenced
        # every confirmed spike (gap report C2).
        now_dt = datetime.now(IST)
        last_notified = getattr(self, "last_spike_notified_time", None)
        if (
            last_notified is not None
            and getattr(self, "last_spike_notified_direction", None) == direction
            and (now_dt - last_notified).total_seconds() < 30
        ):
            return False
        self.last_spike_notified_time = now_dt
        self.last_spike_notified_direction = direction
        self.last_spike_alert_time = now_dt
        self.last_spike_alert_direction = direction

        # Use the live NFO cache and exact listed contracts for spike alerts.
        atm_strike = None
        ce_ltp = pe_ltp = None
        if current_price is not None and kite_client is not None:
            try:
                if not NFO_CACHE_LOADED:
                    refresh_nfo_cache(kite_client)

                ce_strike = select_atm_strike(
                    current_price,
                    kite_client=kite_client,
                    option_type="CE",
                    require_premium=False,
                )
                pe_strike = select_atm_strike(
                    current_price,
                    kite_client=kite_client,
                    option_type="PE",
                    require_premium=False,
                )

                if ce_strike is not None and pe_strike is not None and ce_strike == pe_strike:
                    atm_strike = ce_strike
                elif ce_strike is not None:
                    atm_strike = ce_strike
                elif pe_strike is not None:
                    atm_strike = pe_strike

                if atm_strike is not None:
                    # Use the same selected strike and the actual nearest expiry
                    # for both CE and PE. Never guess a symbol.
                    expiry_date, expiry_display = get_nearest_weekly_nifty_expiry(kite_client)
                    if expiry_date is None:
                        ce_status = pe_status = "NO_NEAREST_EXPIRY"
                    else:
                        _, ce_ltp, ce_status = get_option_ltp_with_debug(
                            kite_client, atm_strike, "CE", expiry=expiry_date
                        )
                        _, pe_ltp, pe_status = get_option_ltp_with_debug(
                            kite_client, atm_strike, "PE", expiry=expiry_date
                        )
                    if ce_ltp is None or pe_ltp is None:
                        log_error_once(
                            "SPIKE_OPTION_LTP_MISSING",
                            f"Spike option LTP incomplete | strike={atm_strike} "
                            f"CE={ce_status} PE={pe_status}",
                        )
            except Exception as exc:
                log_error_once(
                    "SPIKE_OPTION_LOOKUP",
                    f"Spike CE/PE lookup failed: {type(exc).__name__}",
                )

        # Raw spikes are intentionally not sent as standalone Telegram alerts.
        # If a consolidation range exists, publish a useful breakout watch;
        # otherwise retain the spike only in the audit log.
        breakout_state = self._v14_consolidation_breakout_state(
            current_price, direction, now_dt
        )
        if breakout_state.get("consolidating"):
            self.telegram_gui.breakout_watch({
                "direction": direction,
                "nifty_move": f"{start_price:.0f} to {current_price:.0f}",
                "spike_points": excursion_points,
                "window": f"{self.spike_window_minutes} min",
                "support": breakout_state.get("support"),
                "resistance": breakout_state.get("resistance"),
                "range_points": breakout_state.get("range_points"),
                "duration_minutes": breakout_state.get("duration_minutes"),
                "bias": report.get("aggregated_bias") or "UNKNOWN",
                "volume": report.get("volume_status") or "UNKNOWN",
                "pcr": report.get("pcr"),
            })
        self._log_event(
            event="SPIKE_ALERT", side="", entry_price="", exit_price="", pnl="",
            stop_loss="", target="", reason=f"SPIKE_{direction}_{excursion_points:.1f}_pts",
            bias=report.get("aggregated_bias") or "",
            consistency=report.get("bias_consistency") or "",
            confidence=report.get("confidence") or "",
            quality=report.get("signal_quality") or "",
            volume_status=report.get("volume_status") or "",
            pcr=report.get("pcr") or "",
            #notes=f"Start={start_price:.0f} Peak={peak_price:.0f} Low={low_price:.0f} CE={ce_str} PE={pe_str}",
            notes=(
    f"Start={start_price:.0f} "
    f"Peak={peak_price:.0f} "
    f"Low={low_price:.0f} "
    f"CE={ce_ltp} PE={pe_ltp}"
),
            spike_detected="YES", spike_direction=direction,
            spike_points=excursion_points, spike_window_minutes=self.spike_window_minutes,
        )
        print(f"[{self._now()}] [SPIKE ALERT] Direction={direction} | Excursion={excursion_points:+.1f}pts")
        return True

    def monitor_open_position_fast(self, kite_client, current_time=None):
        """Fast option check with a locked snapshot of position state."""
        if current_time is None:
            current_time = datetime.now(IST)
        if kite_client is None:
            return False

        with self.position_lock:
            if self.position is None or self.option_strike is None or self.option_type is None:
                return False
            if self.last_option_check_time is not None:
                if (current_time - self.last_option_check_time).total_seconds() < self.option_check_interval_seconds:
                    return False
            self.last_option_check_time = current_time
            position = self.position
            strike = self.option_strike
            option_type = self.option_type
            stop_loss = self.stop_loss
            target = self.target
            trade_id = self.current_trade_id
            expiry = self.option_expiry_date

        try:
            _, option_ltp = get_option_ltp(kite_client, strike, option_type, expiry=expiry)
            if option_ltp is None:
                self._on_option_price_missing(kite_client, strike, option_type, current_time)
                return False
            self._on_option_price_ok(current_time)
            nifty_ltp = get_nifty_spot_ltp(kite_client)
            with self.position_lock:
                if (self.position != position or self.current_trade_id != trade_id
                        or self.option_strike != strike or self.option_type != option_type
                        or self.option_expiry_date != expiry):
                    return False
                # Track last observed LTP for market-close exit
                self.last_option_ltp = option_ltp
                self.last_option_ltp_time = datetime.now(IST)

                if nifty_ltp is not None:
                    self._v11_update_nifty_structure(nifty_ltp, current_time)

                if position == "LONG":
                    should_exit, reason = self._v14_should_exit(
                        option_ltp, nifty_ltp, self.last_report_snapshot, now=datetime.now(IST)
                    )
                    if should_exit:
                        return self.close_active_position(
                            option_ltp, reason, self.last_report_snapshot
                        ) is not None
                    if option_ltp >= target:
                        return self.close_active_position(
                            option_ltp, "TARGET_FAST", self.last_report_snapshot
                        ) is not None
                else:
                    if option_ltp >= stop_loss:
                        return self.close_active_position(option_ltp, "STOP_LOSS_FAST", self.last_report_snapshot) is not None
                    if option_ltp <= target:
                        return self.close_active_position(option_ltp, "TARGET_FAST", self.last_report_snapshot) is not None
                self._save_trade_state()
        except Exception as exc:
            print(f"[{self._now()}] Fast monitor error: {exc}")
        return False

    # ------------------------------------------------------------------
    # Gap fixes B1 (price outage alerts) and B6 (full restart state)
    # ------------------------------------------------------------------
    def _send_ops_alert(self, text):
        print(f"[{self._now()}] {text}")
        sender = getattr(getattr(self, "telegram_gui", None), "send", None)
        if callable(sender):
            try:
                sender(text)
            except Exception:
                pass

    def _on_option_price_missing(self, kite_client, strike, option_type, current_time):
        self.option_price_fail_count += 1
        if self.option_price_fail_since is None:
            self.option_price_fail_since = current_time
        error = LAST_OPTION_LTP_ERROR or "UNKNOWN"
        if _looks_like_token_error(error) and hasattr(kite_client, "set_access_token"):
            try:
                _, token = resolve_zerodha_credentials()
                if token and token != getattr(kite_client, "access_token", None):
                    kite_client.set_access_token(token)
                    print(f"[{self._now()}] OPTION PRICE | auth error; reloaded access token from file")
            except Exception as exc:
                print(f"[{self._now()}] OPTION PRICE | token reload failed: {type(exc).__name__}")
        n = self.option_price_fail_count
        due = n == OPTION_PRICE_ALERT_AFTER or (
            n > OPTION_PRICE_ALERT_AFTER and self.option_price_last_alert is not None
            and (current_time - self.option_price_last_alert).total_seconds() >= OPTION_PRICE_REALERT_SECONDS
        )
        if due:
            self.option_price_last_alert = current_time
            seconds = int((current_time - self.option_price_fail_since).total_seconds())
            last = (f"{self.last_option_ltp:.2f}" if self.last_option_ltp is not None else "none")
            self._send_ops_alert(
                f"\u26a0\ufe0f OPTION PRICE MISSING | trade {self.current_trade_id} "
                f"{strike} {option_type} | {n} failed checks over {seconds}s | "
                f"stops are NOT being checked | last price {last} | error: {error[:80]}"
            )

    def _on_option_price_ok(self, current_time):
        if self.option_price_fail_count >= OPTION_PRICE_ALERT_AFTER and self.option_price_fail_since is not None:
            seconds = int((current_time - self.option_price_fail_since).total_seconds())
            self._send_ops_alert(
                f"\u2705 OPTION PRICE RESTORED | trade {self.current_trade_id} | after {seconds}s"
            )
        self.option_price_fail_count = 0
        self.option_price_fail_since = None
        self.option_price_last_alert = None

    TRADE_STATE_FIELDS = (
        "current_trade_id", "position", "entry_price", "entry_time", "stop_loss", "target",
        "original_signal", "option_strike", "option_type", "option_symbol", "option_expiry_date",
        "nifty_ltp_at_entry", "entry_mode", "entry_reason", "trade_entry_date",
        "v14_entry_nifty", "v14_support", "v14_resistance", "v14_initial_risk_points",
        "v14_emergency_sl", "v14_sl_noise_buffer", "v14_structure_break_count",
        "v14_option_weak_count", "v14_sl_breach_count", "v14_peak_option",
        "v14_trailing_active", "v14_trailing_sl", "v14_breakeven_active",
        "v14_tier1_active", "v14_tier2_active", "v11_peak_option", "v11_trailing_active",
        "v11_trailing_sl", "v11_emergency_sl", "v149_context_exit_count",
        "scalp_reversal_count", "v16_expiry_day",
        "last_option_ltp", "last_option_ltp_time",
    )

    def _trade_state_path(self):
        return Path(self.csv_path).with_name("open_trade_state.json")

    @staticmethod
    def _state_encode(value):
        if isinstance(value, _dt.datetime):
            return {"__datetime__": value.isoformat()}
        if isinstance(value, _dt.date):
            return {"__date__": value.isoformat()}
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        return str(value)

    @staticmethod
    def _state_decode(value):
        if isinstance(value, dict) and "__datetime__" in value:
            return _dt.datetime.fromisoformat(value["__datetime__"])
        if isinstance(value, dict) and "__date__" in value:
            return _dt.date.fromisoformat(value["__date__"])
        return value

    def _save_trade_state(self, force=False):
        """Write the open trade's full state so a restart can restore it."""
        if self.position is None or self.current_trade_id is None:
            return False
        state = {k: self._state_encode(getattr(self, k, None)) for k in self.TRADE_STATE_FIELDS}
        if not force and state == self._last_saved_trade_state:
            return False
        path = self._trade_state_path()
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
            os.replace(tmp, path)
            self._last_saved_trade_state = state
            return True
        except Exception as exc:
            log_error_once("TRADE_STATE_SAVE", f"Could not save trade state: {type(exc).__name__}")
            return False

    def _read_trade_state(self, trade_id):
        path = self._trade_state_path()
        try:
            if not path.exists():
                return None
            state = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if str(state.get("current_trade_id")) != str(trade_id):
            return None
        return {k: self._state_decode(v) for k, v in state.items()}

    def _load_trade_state(self, trade_id):
        state = self._read_trade_state(trade_id)
        if not state:
            print(f"[{self._now()}] RECOVERY | no saved state for {trade_id}; using journal values only")
            return False
        for key in self.TRADE_STATE_FIELDS:
            if key in state:
                setattr(self, key, state[key])
        self._last_saved_trade_state = None
        print(
            f"[{self._now()}] RECOVERY | restored full state for {trade_id} | "
            f"SL={self.stop_loss} | EMERGENCY={self.v14_emergency_sl} | "
            f"RISK={self.v14_initial_risk_points} | PEAK={self.v14_peak_option}"
        )
        return True

    def _clear_trade_state(self):
        self._last_saved_trade_state = None
        try:
            self._trade_state_path().unlink()
        except FileNotFoundError:
            pass
        except Exception as exc:
            log_error_once("TRADE_STATE_CLEAR", f"Could not remove trade state: {type(exc).__name__}")

    def sample_spike_fast(self, current_price, current_time=None, kite_client=None, report=None):
        """Single owner for NIFTY spike state and spike/pre-spike notifications.

        IMPORTANT:
        - This is the only runtime path that calls detect_spike()/detect_pre_spike().
        - Stage 9 report processing must NOT independently run spike detection.
        - This prevents the 30-second Stage 9 callback and 2-second sampler from
          producing duplicate PRE-SPIKE/SPIKE audit rows or Telegram alerts.
        """
        if current_time is None:
            current_time = datetime.now(IST)

        result = self.detect_spike(current_price, current_time)
        if result[0]:
            self._handle_spike_event(
                result, kite_client=kite_client, report=report
            )
            return result

        pre_result = self.detect_pre_spike(current_price, current_time)
        if pre_result[0]:
            self._handle_pre_spike_event(
                pre_result, kite_client=kite_client, report=report
            )

        return result

    def cache_nfo_instruments(self, kite_client):
        """Build and cache NFO instrument lookup to avoid repeated scans."""
        if kite_client is None:
            return

        refresh_nfo_cache(kite_client)
        self.nfo_instrument_cache = dict(NFO_INSTRUMENT_CACHE)

    def handle_report(self, report, kite_client=None, stage8_output=None):
        """Process one Stage 9 report and execute entry/exit logic."""
        if report is None:
            return

        with self.position_lock:
            self.stage9_report_sequence += 1

        bias = normalize_bias(report.get("aggregated_bias"))

        nifty_ltp = None
        if kite_client is not None:
            try:
                nifty_ltp = get_nifty_spot_ltp(kite_client)
                if nifty_ltp is not None:
                    report["current_price"] = nifty_ltp
                    self.reference_price = nifty_ltp
            except Exception:
                pass

        current_price = report.get("current_price")
        if nifty_ltp is None and current_price is not None:
            self.reference_price = float(current_price)
            nifty_ltp = float(current_price)

        self.last_report_snapshot = dict(report)

        # Refresh current structure before persisting this observation so the
        # database snapshot matches the levels used for the decision.
        if nifty_ltp is not None:
            try:
                self._v14_publish_structure_update(float(nifty_ltp))
            except Exception as exc:
                print(f"S/R UPDATE WARNING | {type(exc).__name__}: {exc}")

        # V14.9 DB FIX: persist the completed Stage 9 market state.
        # This intentionally records one snapshot per Stage 9 report rather
        # than every 2-second fast-monitor sample, avoiding unnecessary DB load
        # while keeping a time-series audit of the strategy's decision inputs.
        if self.db and self.db.enabled and nifty_ltp is not None:
            try:
                self.db.record_snapshot(
                    self.session_id,
                    nifty_ltp,
                    self.v14_support,
                    self.v14_resistance,
                    bias=bias,
                    pcr=report.get("pcr"),
                    payload={
                        "source": "V14.9_STAGE9_REPORT",
                        "technical_bias": report.get("technical_bias"),
                        "bias_consistency": report.get("bias_consistency"),
                        "final_bias": report.get("final_bias"),
                        "confidence": report.get("confidence"),
                        "signal_quality": report.get("signal_quality"),
                        "volume_status": report.get("volume_status"),
                        "volume_ratio": report.get("volume_ratio"),
                        "current_price": report.get("current_price"),
                    },
                )
            except Exception as exc:
                log_error_once(
                    "POSTGRES_SNAPSHOT",
                    f"PostgreSQL market snapshot failed: {type(exc).__name__}",
                )

        # Spike/pre-spike detection is intentionally NOT performed here.
        # The 2-second fast sampler is the single owner of that state machine.
        # Stage 9 reports continue to supply bias/PCR/volume/technical context
        # for trade decisions and are stored in last_report_snapshot.

        with self.position_lock:
            exit_snapshot = (self.current_trade_id, self.position, self.option_strike,
                             self.option_type, self.option_expiry_date)
        trade_id, position, strike, option_type, expiry = exit_snapshot
        if position is not None and nifty_ltp is not None and option_type:
            _, option_ltp = get_option_ltp(
                kite_client, strike, option_type,
                stage8_output_lines=stage8_output, expiry=expiry
            )
            with self.position_lock:
                current_snapshot = (self.current_trade_id, self.position, self.option_strike,
                                    self.option_type, self.option_expiry_date)
                if current_snapshot != exit_snapshot:
                    return
                if option_ltp is not None:
                    if position == "LONG":
                        should_exit, reason = self._v14_should_exit(option_ltp, nifty_ltp, report)
                        if should_exit:
                            self.close_active_position(option_ltp, reason, report)
                            return
                        if option_ltp >= self.target:
                            self.close_active_position(option_ltp, "TARGET", report)
                            return
                    elif position == "SHORT":
                        if option_ltp >= self.stop_loss:
                            self.close_active_position(option_ltp, "STOP_LOSS", report)
                            return
                        if option_ltp <= self.target:
                            self.close_active_position(option_ltp, "TARGET", report)
                            return

        if self.position is not None:
            return

        if v16_rules.blocks_entry(self, datetime.now(IST)):
            return

        v149_allowed, v149_reason = self._v149_entry_allowed()
        if not v149_allowed:
            self._entry_diagnostic(report, "V14_9_ENTRY_PROTECTION", nifty_ltp, v149_reason)
            return

        if self.last_exit_timestamp is not None:
            now_ist = datetime.now(IST)
            raw_last_exit = self.last_exit_timestamp
            last_exit = raw_last_exit if isinstance(raw_last_exit, datetime) else self._parse_timestamp(raw_last_exit)
            if last_exit is None:
                self.last_exit_timestamp = None
                return
            if last_exit.tzinfo is None:
                last_exit = last_exit.replace(tzinfo=IST)
            else:
                last_exit = last_exit.astimezone(IST)
            self.last_exit_timestamp = last_exit
            time_since_exit = (now_ist - last_exit).total_seconds()
            if time_since_exit < self.exit_cooldown_seconds:
                cooldown_remaining = self.exit_cooldown_seconds - time_since_exit
                print(
                    f"[{self._now()}] NO PAPER TRADE | "
                    f"Cooldown active: {cooldown_remaining:.0f}s remaining"
                )
                return

        now_ist = datetime.now(IST)

        if is_force_exit_time_reached(now_ist):
            print(
                f"[{self._now()}] STRATEGY CUTOFF | 15:25 IST reached; "
                "no new entries are permitted."
            )
            return

        if not is_strategy_entry_allowed(now_ist):
            if is_market_hours():
                print(
                    f"[{self._now()}] ENTRY CUTOFF | 15:20 IST reached; "
                    "skipping new entry checks."
                )
            else:
                print(
                    f"[{self._now()}] OUTSIDE ENTRY WINDOW | "
                    "New entries allowed only 09:15-15:20 IST."
                )
            return

        gate_allowed, gate_reason = evaluate_entry_gate(report)
        if not gate_allowed:
            # Persist every evaluated base-gate rejection locally. Telegram
            # remains reserved for actionable trade and protection events.
            print(
                f"[{self._now()}] NO PAPER TRADE | NORMAL_GATE_REJECTED | "
                f"RULE={gate_reason}; BIAS={bias}; "
                f"CONSISTENCY={report.get('bias_consistency')}; "
                f"CONFIDENCE={report.get('confidence')}; "
                f"QUALITY={report.get('signal_quality')}; "
                f"VOLUME={report.get('volume_status')}; "
                f"VOLUME_RATIO={report.get('volume_ratio')}; "
                f"PCR={report.get('pcr')}; TECHNICAL={report.get('technical_bias')}; "
                f"FINAL={report.get('final_bias')}"
            )
            return

        near_strike_allowed, near_strike_reason = evaluate_near_strike_support(
            bias, nifty_ltp, stage8_output
        )
        if not near_strike_allowed:
            self._entry_diagnostic(
                report, "NEAR_STRIKE_GATE_REJECTED", nifty_ltp, near_strike_reason
            )
            return

        # V14.9 entries retain confirmation, PCR, breakout, cooldown, and
        # exact-contract checks on every trading day.
        contract_profile = "NORMAL_V14_9"
        report["trade_profile"] = contract_profile

        spike_gate_allowed, spike_gate = self._v14_spike_entry_gate(
            nifty_ltp, bias, now_ist
        )
        if not spike_gate_allowed:
            self._entry_diagnostic(report, "BREAKOUT_GATE_REJECTED", nifty_ltp,
                f"STATE={(spike_gate or {}).get('reason', 'WAIT')}; "
                f"DIRECTION={self.last_spike_alert_direction or 'N/A'}; "
                f"CONFIRMATIONS={(spike_gate or {}).get('confirmations', 0)}")
            return

        with self.position_lock:
            entry_mode, entry_reason = self._v148_select_entry_mode(
                report, bias, nifty_ltp, spike_gate
            )
        mode_allowed, mode_reason = evaluate_mode_entry_gate(report, entry_mode)
        if not mode_allowed:
            self._entry_diagnostic(
                report, "V14_9_NORMAL_CONFIRMATION_REJECTED", nifty_ltp,
                f"RULE={mode_reason}; MODE={entry_mode}; {entry_reason}"
            )
            return

        if spike_gate and spike_gate.get("confirmed"):
            episode_key = (
                f"{self.last_spike_alert_time.isoformat()}-"
                f"{self.last_spike_alert_direction}"
            )
            if self.v14_breakout_notified_episode != episode_key:
                self.v14_breakout_notified_episode = episode_key
                try:
                    self.telegram_gui.breakout_confirmed({
                        "direction": self.last_spike_alert_direction,
                        "nifty": nifty_ltp,
                        "support": spike_gate.get("support"),
                        "resistance": spike_gate.get("resistance"),
                        "range_points": spike_gate.get("range_points"),
                        "duration_minutes": spike_gate.get("duration_minutes"),
                        "confirmations": spike_gate.get("confirmations"),
                        "bias": report.get("aggregated_bias"),
                        "volume": report.get("volume_status"),
                        "pcr": report.get("pcr"),
                        "confidence": report.get("confidence"),
                        "quality": report.get("signal_quality"),
                    })
                except Exception as exc:
                    print(
                        f"[{self._now()}] BREAKOUT TELEGRAM WARNING | "
                        f"{type(exc).__name__}: {exc}"
                    )

        if nifty_ltp is None:
            print(
                f"[{self._now()}] NO PAPER TRADE | "
                "LIVE NIFTY LTP unavailable; skipping new entry."
            )
            return

        # Structure clearance and adverse micro-momentum check
        if not (spike_gate and spike_gate.get("confirmed")):
            struct_allowed, struct_reason = self._v14_evaluate_price_momentum_and_structure_gates(
                nifty_ltp, bias, now_ist
            )
            if not struct_allowed:
                self._entry_diagnostic(
                    report, "STRUCTURE_MOMENTUM_GATE_REJECTED", nifty_ltp, struct_reason
                )
                return

        selected_type, decision, reasoning = self._select_best_option_type(report, bias)

        if selected_type is None:
            print(
                f"[{self._now()}] NO PAPER TRADE | {decision}\n"
                f"    {reasoning}"
            )
            return

        stage8_metrics = extract_option_metrics_from_stage8_output(
            stage8_output, selected_type
        )
        contract = select_contract(
            NFO_INSTRUMENT_CACHE,
            nifty_ltp=nifty_ltp,
            option_type=selected_type,
            stage8_metrics=stage8_metrics,
            min_premium=self.normal_min_premium,
            max_premium=self.normal_max_premium,
            search_points=min(
                self.normal_search_points,
                self.normal_max_strike_distance_points,
            ),
            require_premium=True,
        )
        if contract is None:
            self._entry_diagnostic(
                report, "NO_VALID_OPTION_CONTRACT", nifty_ltp,
                f"{selected_type}; normal required=Rs{self.normal_min_premium:.0f}-"
                f"Rs{self.normal_max_premium:.0f}",
            )
            return

        atm_strike = int(contract["strike"])
        expiry_date = contract["expiry_date"]
        option_symbol = contract["tradingsymbol"]

        if abs(float(atm_strike) - float(nifty_ltp)) > self.normal_max_strike_distance_points:
            self._entry_diagnostic(
                report, "STRIKE_DISTANCE_REJECTED", nifty_ltp,
                f"{selected_type} {atm_strike}; distance="
                f"{abs(float(atm_strike) - float(nifty_ltp)):.0f}pts; "
                f"maximum={self.normal_max_strike_distance_points:.0f}pts | PROFILE={contract_profile}",
            )
            return

        print(f"[{self._now()}] ENTRY MODE EVALUATED | MODE={entry_mode} | {entry_reason}")
        contract_key = (selected_type, atm_strike)
        if getattr(self, "stopped_out_contracts", None) and contract_key in self.stopped_out_contracts:
            self._entry_diagnostic(report, "REPEAT_LOSS_CONTRACT_BANNED", nifty_ltp, f"{selected_type} {atm_strike} took Stop Loss earlier today. Banned from re-entry.")
            return
        previous_entry = self.last_entry_by_contract.get(contract_key)
        if previous_entry is not None:
            age = (now_ist - previous_entry).total_seconds()
            if age < self.contract_reentry_cooldown_seconds:
                self._entry_diagnostic(report, "ANTI_REPEAT_CONTRACT_COOLDOWN", nifty_ltp,
                    f"{selected_type} {atm_strike}; retry in "
                    f"{self.contract_reentry_cooldown_seconds - age:.0f}s")
                return

        print(
            f"[{self._now()}] OPTION SELECTION | {decision}\n"
            f"    {reasoning}\n"
            f"    EXPIRY={contract['expiry']} | STRIKE={atm_strike} | "
            f"TYPE={selected_type} | SYMBOL={option_symbol} | "
            f"SELECTION={contract['selection']} | PROFILE={contract_profile}"
        )

        option_symbol, option_ltp = get_option_ltp(
            kite_client,
            atm_strike,
            selected_type,
            stage8_output_lines=stage8_output,
            expiry=expiry_date,
        )

        if option_ltp is None or option_symbol is None:
            debug_symbol, debug_ltp, debug_status = get_option_ltp_with_debug(
                kite_client, atm_strike, selected_type, expiry=expiry_date
            )
            print(
                f"[{self._now()}] NO PAPER TRADE | "
                f"Exact contract LTP unavailable: {contract['expiry']} "
                f"{atm_strike}{selected_type} | "
                f"symbol={debug_symbol or 'NONE'} | status={debug_status}"
            )
            return

        # The selector ranks candidates using the Stage 8 snapshot. Verify the
        # live premium immediately before paper entry so stale data cannot turn
        # a ₹100–₹150 strategy into an unsuitable low/high-premium trade.
        if not self.normal_min_premium <= float(option_ltp) <= self.normal_max_premium:
            self._entry_diagnostic(
                report, "OPTION_PREMIUM_RANGE_REJECTED", nifty_ltp,
                f"{selected_type} {atm_strike}; live LTP=₹{float(option_ltp):.2f}; "
                f"required=₹{self.normal_min_premium:.0f}-₹{self.normal_max_premium:.0f}; PROFILE={contract_profile}",
            )
            return

        # Final exact-contract validation immediately before opening the paper trade.
        validated_symbol = get_exact_option_symbol(
            kite_client, atm_strike, selected_type, expiry=expiry_date
        )
        if validated_symbol != option_symbol:
            print(
                f"[{self._now()}] [TRADE BLOCKED] EXACT CONTRACT VALIDATION FAILED | "
                f"expected={option_symbol} resolved={validated_symbol}"
            )
            return

        is_valid_expiry, validated_expiry, formatted_expiry, error_msg = validate_weekly_nifty_expiry_for_trade(kite_client)
        if not is_valid_expiry or validated_expiry != expiry_date:
            print(
                f"[{self._now()}] [TRADE BLOCKED] EXPIRY VALIDATION FAILED\n"
                f"    Selected={formatted_expiry} | Contract={contract['expiry']} | Error={error_msg or 'expiry changed'}"
            )
            return

        direction = "LONG"
        self.open_position(
            direction, nifty_ltp, option_ltp, option_symbol, atm_strike,
            selected_type, report, expiry_date, entry_mode, entry_reason
        )

    def check_friday_recovery(self):
        """Prevent stale Friday positions from being recovered into Monday."""
        if self.position is None or self.trade_entry_date is None:
            return False

        today = datetime.now(IST).date()
        if self.trade_entry_date != today:
            print(
                f"[{self._now()}] STALE POSITION DETECTED | "
                f"Entry Date={self.trade_entry_date} | Today={today} | "
                f"Closing position to prevent Friday-to-Monday carry"
            )
            return True

        return False

    def market_close_position(self, kite_client=None, reason="MARKET_CUTOFF"):
        """Close the open paper position using a fresh/recent option LTP.

        Returns True only when the position is actually closed. A failed LTP
        lookup returns False so the caller can retry.
        """
        if self.position is None:
            return True

        max_retries = 3
        retry_delay = 2
        max_ltp_age_seconds = 5

        for attempt in range(1, max_retries + 1):
            if self.position is None:
                return True

            ltp_to_use = None
            source = "last observed"

            if self.last_option_ltp is not None and self.last_option_ltp_time is not None:
                age_seconds = (
                    datetime.now(IST) - self.last_option_ltp_time
                ).total_seconds()
                if age_seconds <= max_ltp_age_seconds:
                    ltp_to_use = self.last_option_ltp
                else:
                    source = "stale cache"

            if (
                ltp_to_use is None
                and kite_client is not None
                and self.option_strike is not None
                and self.option_type
            ):
                try:
                    _, fresh_ltp = get_option_ltp(
                        kite_client,
                        self.option_strike,
                        self.option_type,
                        expiry=self.option_expiry_date,
                    )
                    if fresh_ltp is not None:
                        self.last_option_ltp = fresh_ltp
                        self.last_option_ltp_time = datetime.now(IST)
                        ltp_to_use = fresh_ltp
                        source = "fresh API fetch"
                except Exception as exc:
                    log_error_once(
                        "MARKET_CUTOFF_LTP",
                        f"Force-exit LTP fetch failed: {type(exc).__name__}",
                    )

            if ltp_to_use is not None:
                print(
                    f"[{self._now()}] {reason} | Closing {self.position} "
                    f"position at LTP=Rs{ltp_to_use:.2f} ({source})"
                )
                result = self.close_active_position(
                    ltp_to_use,
                    reason,
                    dict(
                        self.last_report_snapshot
                        or {"aggregated_bias": self.original_signal}
                    ),
                )
                return result is not None

            if attempt < max_retries:
                print(
                    f"[{self._now()}] {reason} | Retry {attempt}/{max_retries}: "
                    "option LTP unavailable; waiting 2s"
                )
                time.sleep(retry_delay)

        now_dt = datetime.now(IST)
        if self.last_option_ltp is not None and (now_dt.hour, now_dt.minute) >= STALE_PRICE_EXIT_TIME:
            age = ""
            if self.last_option_ltp_time is not None:
                age = f" from {int((now_dt - self.last_option_ltp_time).total_seconds())}s ago"
            self._send_ops_alert(
                f"\u26a0\ufe0f {reason} | no live option price; closing trade "
                f"{self.current_trade_id} at LAST KNOWN price {self.last_option_ltp:.2f}{age}"
            )
            result = self.close_active_position(
                self.last_option_ltp,
                f"{reason}_LAST_KNOWN_PRICE",
                dict(self.last_report_snapshot or {"aggregated_bias": self.original_signal}),
            )
            return result is not None

        print(
            f"[{self._now()}] {reason} | Position remains OPEN after "
            f"{max_retries} LTP attempts; caller must retry."
        )
        return False

    def end_of_day_report(self, kite_client=None):
        # NEW: Check for stale Friday positions and log EXPIRED event
        if self.check_friday_recovery():
            print(
                f"[{self._now()}] EOD: Stale position from previous day; logging EXPIRED event."
            )
            # Log EXPIRED event before clearing (never clear without terminal event)
            exit_time = self._now()
            duration_seconds = None
            if self.entry_time is not None:
                duration_seconds = self._duration_seconds(self.entry_time, exit_time)

            self._log_event(
                "EXPIRED",
                self.position or "",
                self.entry_price or "",
                "",
                "",
                self.stop_loss or "",
                self.target or "",
                "STALE_POSITION_PREVIOUS_TRADING_DAY",
                self.original_signal or "",
                "",
                "",
                "",
                "",
                "",
                f"Position from {self.trade_entry_date} not carried forward to {datetime.now(IST).date()}",
                entry_time=self.entry_time,
                exit_time=exit_time,
                duration_seconds=duration_seconds,
            )

            # Clear all position state after EXPIRED event
            self.position = None
            self.entry_price = None
            self.entry_time = None
            self.stop_loss = None
            self.target = None
            self.trade_entry_date = None
            self.current_trade_id = None
            self.option_strike = None
            self.option_type = None
            self.option_symbol = None
            self.option_expiry_date = None
            self.original_signal = None
            self.nifty_ltp_at_entry = None

        if self.position is not None and is_force_exit_time_reached():
            if not self.market_close_position(kite_client, reason="MARKET_CUTOFF"):
                print(
                    f"[{self._now()}] MARKET_CUTOFF | Position still OPEN; "
                    "no synthetic END_OF_DAY exit will be created."
                )
            if self.position is not None:
                return

        if self.position is not None:
            # For option positions, prefer current option LTP. Do not fabricate an exit if unavailable.
            last_price = None

            if self.option_strike and self.option_type and kite_client is not None:
                for attempt in range(3):
                    try:
                        option_symbol, current_option_ltp = get_option_ltp(
                            kite_client, self.option_strike, self.option_type
                        )
                        if current_option_ltp is not None:
                            last_price = current_option_ltp
                            print(f"[{self._now()}] EOD: Using current option LTP={last_price:.2f}")
                            break
                    except Exception as e:
                        print(f"[{self._now()}] EOD: Attempt {attempt + 1}/3 failed: {e}")

                    if attempt < 2:
                        time.sleep(1)

            if last_price is None:
                print(
                    f"[{self._now()}] EOD: Option LTP unavailable after retries; "
                    "skipping synthetic exit to avoid fake zero-P&L results."
                )
                return

            self.close_active_position(
                last_price,
                "END_OF_DAY",
                {"aggregated_bias": self.original_signal},
            )

        print()
        print("=" * 80)
        print(
            f"STAGE 14 - PAPER TRADING END OF DAY REPORT   "
            f"{self._now()}"
        )
        print("=" * 80)
        print(f"INSTRUMENT         : {self.instrument}")
        if self.option_type:
            print(f"OPTION TYPE        : {self.option_type}")
            print(f"STRIKE             : {self.option_strike}")
        print(f"LOT SIZE           : {self.lot_size}")
        print(f"TOTAL TRADES       : {self.trade_count}")
        print(f"DAILY PNL          : {self.daily_pnl:.2f}")
        print(f"ACTIVE POSITION    : {self.position or 'NONE'}")
        print(f"LAST REFERENCE     : {self.reference_price}")
        if self.db and self.db.enabled:
            try:
                total = int(self.trade_count)
                winners = 0
                losers = 0
                gross_profit = 0.0
                gross_loss = 0.0
                if self.csv_path.exists():
                    import csv as _csv
                    seen_ids = set()
                    today_text = datetime.now(IST).strftime("%Y-%m-%d")
                    with self.csv_path.open("r", encoding="utf-8", newline="") as fh:
                        for row in _csv.DictReader(fh):
                            try:
                                # EOD audit must use the same definition as
                                # reconcile_pnl_from_csv(): today's CLOSE events only.
                                if str(row.get("event", "")).strip().upper() != "CLOSE":
                                    continue
                                close_time = str(row.get("exit_time") or row.get("timestamp") or "").strip()
                                if not close_time.startswith(today_text):
                                    continue
                                trade_id = str(row.get("trade_id", "")).strip()
                                if trade_id and trade_id in seen_ids:
                                    continue
                                if trade_id:
                                    seen_ids.add(trade_id)
                                p = float(row.get("pnl") or 0.0)
                                if p > 0:
                                    winners += 1; gross_profit += p
                                elif p < 0:
                                    losers += 1; gross_loss += abs(p)
                            except Exception:
                                pass
                win_rate = (winners / total * 100.0) if total else 0.0
                self.db.record_daily_summary({
                    "trade_date": datetime.now(IST).date(),
                    "session_id": self.session_id,
                    "total_trades": total,
                    "winners": winners,
                    "losers": losers,
                    "gross_profit": gross_profit,
                    "gross_loss": gross_loss,
                    "net_pnl": self.daily_pnl,
                    "win_rate": win_rate,
                    "details": {"mode":"PAPER","source":"V14.9_EOD"},
                })
                self.db.end_session(self.session_id)
            except Exception as exc:
                print(f"POSTGRESQL EOD AUDIT ERROR | {type(exc).__name__}: {exc}")

        print("=" * 80)
        print()


def build_arg_parser():
    parser = argparse.ArgumentParser(
        description="Stage 10 V14.9: protected normal/scalp paper trading."
    )
    parser.add_argument("--config-path", default="production_config.json")
    parser.add_argument("--disable-replay-capture", action="store_true",
                        help="Disable observational market capture; strategy rules are unaffected.")
    parser.add_argument("--refresh-seconds", type=int, default=None)
    parser.add_argument(
        "--cycles",
        type=int,
        default=None,
        help="Number of Stage 9 refresh cycles (0 = indefinite).",
    )
    parser.add_argument("--window", type=int, default=None)
    parser.add_argument("--threshold", type=int, default=None)
    parser.add_argument("--symbol", default=None)
    parser.add_argument(
        "--reference-price",
        type=float,
        default=None,
        help="Reference price for EOD fallback only.",
    )
    parser.add_argument("--lot-size", type=int, default=None)
    parser.add_argument(
        "--sl-points",
        type=float,
        default=None,
        help="Stop-loss in option premium points.",
    )
    parser.add_argument(
        "--target-points",
        type=float,
        default=None,
        help="Optional fixed target in option premium points. Default: dynamic risk/reward target.",
    )
    parser.add_argument(
        "--v11-trailing-trigger",
        type=float,
        default=15.0,
        help="Profit points before V11 trailing protection activates.",
    )
    parser.add_argument(
        "--v11-trailing-distance",
        type=float,
        default=10.0,
        help="Option premium points behind peak for V11 trailing SL.",
    )
    parser.add_argument("--v14-emergency-cap", type=float, default=15.0)
    parser.add_argument("--v14-structure-buffer", type=float, default=5.0)
    parser.add_argument("--v14-structure-confirmations", type=int, default=2)
    parser.add_argument("--v14-option-weak-points", type=float, default=8.0)
    parser.add_argument("--v14-breakeven-trigger", type=float, default=20.0)
    parser.add_argument("--v14-profit-lock-points", type=float, default=12.0, help="Minimum option-premium profit protected once V14 profit lock activates.")
    parser.add_argument("--v14-trailing-trigger", type=float, default=30.0)
    parser.add_argument("--v14-trailing-distance", type=float, default=12.0)
    parser.add_argument("--stagnation-minutes", type=int, default=20, help="Close an unproductive open trade after this many minutes if profit remains below the minimum.")
    parser.add_argument("--stagnation-min-profit-points", type=float, default=3.0, help="Minimum option-premium profit that avoids the stagnation time-stop.")
    parser.add_argument(
        "--csv-path",
        default=None,
        help="CSV file for paper-trade logging.",
    )
    parser.add_argument(
        "--spike-points",
        type=float,
        default=None,
        help="Spike detection threshold in NIFTY points (e.g., 30 means ±30 points).",
    )
    parser.add_argument(
        "--spike-window-minutes",
        type=int,
        default=None,
        help="Time window in minutes for spike detection (e.g., 3 minutes).",
    )
    parser.add_argument(
        "--spike-rearm-points",
        type=float,
        default=None,
        help="Retracement level required to re-arm a spike alert. Default: 50%% of spike threshold.",
    )
    parser.add_argument(
        "--pre-spike-points",
        type=float,
        default=None,
        help="Early PRE-SPIKE WATCH threshold in NIFTY points. Default: 50%% of confirmed spike threshold.",
    )
    parser.add_argument(
        "--pre-spike-rearm-points",
        type=float,
        default=None,
        help="Retracement required to re-arm PRE-SPIKE WATCH. Default: 50%% of pre-spike threshold.",
    )
    parser.add_argument(
        "--lock-path",
        default=None,
        help="Exclusive Stage 10 process lock. Default: <CSV directory>/stage10.lock.",
    )
    parser.add_argument(
        "--oi-near-strikes",
        type=int,
        default=2,
        help="Near-ATM CE/PE strikes to expose for OI/LTP diagnostics. Default: 2.",
    )
    parser.add_argument(
        "--ignore-strategy-cutoff",
        action="store_true",
        help="Test-only: do not stop processing at the 15:25 IST strategy cutoff.",
    )
    return parser


def run_stage10(args, unknown_args):
    args = apply_runtime_config(args)
    unknown_args = sanitize_passthrough_args(unknown_args)
    base_dir = Path(__file__).resolve().parent
    project_dir = base_dir.parent
    stage9_script = base_dir / "index_oi_scanner_stage9.py"
    ignore_strategy_cutoff = bool(getattr(args, "ignore_strategy_cutoff", False))

    csv_path = Path(args.csv_path)
    if not csv_path.is_absolute():
        csv_path = project_dir / csv_path

    archived_runtime_files = cleanup_old_runtime_files(project_dir, csv_path)
    # V14.9: dedicated daily runtime log while preserving console/cron output.
    install_stage10_daily_logging(project_dir / "logs")
    if archived_runtime_files:
        print(
            f"RUNTIME RETENTION | Archived {len(archived_runtime_files)} files "
            "older than the latest 5 calendar days under Backup/runtime_archive."
        )
    atexit.register(close_stage10_daily_logging)

    today_now = datetime.now(IST)
    if not ignore_strategy_cutoff and not is_trading_day(today_now.date()):
        day_name = ("Weekend" if today_now.weekday() >= 5
                    else get_nse_holiday_name(today_now.date()) or "NSE holiday")
        print(f"NOT A TRADING DAY ({day_name}): V16 exits without starting Stage 9.")
        try:
            tg = get_telegram_gui()
            if tg.configured:
                tg.market_status({
                    "greeting": "\U0001f319 Market Status \U0001f319",
                    "status": "NSE HOLIDAY" if today_now.weekday() < 5 else "WEEKEND",
                    "time": today_now.strftime("%I:%M %p IST"),
                    "description": f"{day_name}: no trading today. V16 starts again on the next trading day.",
                })
                tg.wait_until_idle(timeout=30)
        except Exception as exc:
            print(f"Holiday notice not sent: {type(exc).__name__}")
        return 0

    lock_path = Path(args.lock_path) if args.lock_path else (csv_path.parent / "stage10.lock")
    acquire_stage10_process_lock(lock_path)
    print(
        f"[{datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S')}] "
        f"Stage 14 V14.9 process lock acquired: {lock_path}"
    )
    cmd = [
        sys.executable,
        "-u",
        str(stage9_script),
        "--refresh-seconds",
        str(args.refresh_seconds),
        "--cycles",
        str(args.cycles),
        "--window",
        str(args.window),
        "--threshold",
        str(args.threshold),
    ]
    cmd.extend(unknown_args)

    telegram_gui = get_telegram_gui()
    # Keep the DB client explicitly disabled so this script stays CSV/Telegram-only.
    postgres_db = PostgresDB(enabled=False)
    session_id = datetime.now(IST).strftime("%Y%m%d-%H%M%S")
    print("POSTGRESQL AUDIT: DISABLED | CSV/TELEGRAM MODE ACTIVE")

    paper = PaperTradeManager(
        instrument=args.symbol,
        lot_size=args.lot_size,
        reference_price=args.reference_price,
        sl_points=args.sl_points,
        target_points=args.target_points,
        csv_path=csv_path,
        spike_points=args.spike_points,
        spike_window_minutes=args.spike_window_minutes,
        telegram_gui=telegram_gui,
        postgres_db=postgres_db,
        session_id=session_id,
    )
    paper.option_check_interval_seconds = max(
        1, int(args.option_check_interval_seconds)
    )
    paper.spike_sample_interval_seconds = max(
        1, int(args.spike_sample_interval_seconds)
    )
    paper.v11_trailing_trigger = max(1.0, float(args.v11_trailing_trigger))
    paper.v11_trailing_distance = max(1.0, float(args.v11_trailing_distance))

    paper.normal_min_premium = float(getattr(args, "premium_min", 110.0))
    paper.normal_max_premium = float(getattr(args, "premium_max", 220.0))
    paper.normal_search_points = float(getattr(args, "search_points", 200.0))
    paper.normal_max_strike_distance_points = float(getattr(args, "search_points", 200.0))
    paper.v149_normal_max_risk_points = max(8.0, min(25.0, float(getattr(args, "sl_points", 18.0) or 18.0)))
    paper.v149_emergency_max_risk_points = paper.v149_normal_max_risk_points * 1.35
    paper.v14_emergency_cap_points = paper.v149_emergency_max_risk_points
    paper.v14_sl_noise_buffer = 5.0
    paper.v14_structure_buffer = max(1.0, float(args.v14_structure_buffer))
    paper.v14_structure_confirmations = max(1, int(args.v14_structure_confirmations))
    paper.v14_option_weak_points = max(1.0, float(args.v14_option_weak_points))
    paper.v14_breakeven_trigger = max(1.0, float(args.v14_breakeven_trigger))
    paper.v14_profit_lock_points = max(1.0, float(args.v14_profit_lock_points))
    paper.v14_trailing_trigger = max(
        paper.v14_breakeven_trigger + 1.0, float(args.v14_trailing_trigger)
    )
    paper.v14_trailing_distance = max(1.0, float(args.v14_trailing_distance))
    paper.target_risk_reward = max(0.1, float(args.target_risk_reward))
    paper.strong_target_risk_reward = max(
        paper.target_risk_reward, float(args.strong_target_risk_reward)
    )
    paper.normal_target_risk_reward = max(
        paper.target_risk_reward, float(args.normal_target_risk_reward)
    )
    paper.dynamic_target_min_points = max(1.0, float(args.dynamic_target_min_points))
    paper.dynamic_target_max_points = max(
        paper.dynamic_target_min_points, float(args.dynamic_target_max_points)
    )
    paper.stagnation_minutes = max(1, int(args.stagnation_minutes))
    paper.stagnation_min_profit_points = max(0.0, float(args.stagnation_min_profit_points))
    requested_rules = str(getattr(args, "rules_version", None) or "v14_9").strip().lower()
    paper.rules_version = v16_rules.normalize_version(requested_rules)
    paper.include_charges = bool(getattr(args, "include_charges", False))
    print(f"P&L BASIS: qty {paper.lot_size} per trade, "
          f"{'net of Zerodha charges' if paper.include_charges else 'gross (no charges)'}")
    if paper.rules_version != requested_rules:
        print(f"WARNING: unknown rules_version '{requested_rules}'; using V14_9")
    print(f"STRATEGY RULES: {paper.rules_version.upper()}")

    if args.spike_rearm_points is not None:
        if args.spike_rearm_points <= 0 or args.spike_rearm_points >= args.spike_points:
            raise ValueError("--spike-rearm-points must be > 0 and < --spike-points")
        paper.spike_rearm_points = float(args.spike_rearm_points)

    if args.pre_spike_points is not None:
        if args.pre_spike_points <= 0 or args.pre_spike_points >= args.spike_points:
            raise ValueError("--pre-spike-points must be > 0 and < --spike-points")
        paper.pre_spike_points = float(args.pre_spike_points)

    if args.pre_spike_rearm_points is not None:
        if args.pre_spike_rearm_points <= 0 or args.pre_spike_rearm_points >= paper.pre_spike_points:
            raise ValueError("--pre-spike-rearm-points must be > 0 and < --pre-spike-points")
        paper.pre_spike_rearm_points = float(args.pre_spike_rearm_points)

    kite_client = create_kite_client()
    capture = start_capture(kite_client, paper, args, __file__,
                            lambda: NFO_INSTRUMENT_CACHE, is_market_hours)
    kite_client = capture.broker

    if kite_client is not None:
        print("Starting background NFO cache load for fast option LTP lookups...")

        def load_nfo_cache():
            try:
                paper.cache_nfo_instruments(kite_client)
                print(
                    f"NFO cache load complete: "
                    f"{len(paper.nfo_instrument_cache)} exact NIFTY option contracts."
                )
            except Exception as exc:
                print(f"WARNING: Background NFO cache load failed: {exc}")

        threading.Thread(target=load_nfo_cache, daemon=True).start()

    stop_fast_monitor = threading.Event()
    # Strategy state machine: entries stop at 15:20 and open trades are
    # force-closed from 15:25 onward.
    market_state = "BEFORE_MARKET"
    strategy_close_processed = False

    def fast_monitor_loop():
        nonlocal market_state, strategy_close_processed
        while not stop_fast_monitor.is_set():
            current_now = datetime.now(IST)

            if current_now.weekday() >= 5 or is_nse_holiday_for_date(current_now.date()):
                market_state = "MARKET_CLOSED"
            elif not ignore_strategy_cutoff and is_force_exit_time_reached(current_now):
                market_state = "STRATEGY_CUTOFF"
            elif is_market_hours():
                market_state = "MARKET_OPEN"
            else:
                market_state = "BEFORE_MARKET"

            if market_state == "BEFORE_MARKET":
                strategy_close_processed = False

            if market_state == "STRATEGY_CUTOFF" and not strategy_close_processed:
                print(
                    f"[{current_now.strftime('%Y-%m-%d %H:%M:%S')}] "
                    "STRATEGY CUTOFF 15:25 IST: attempting force exit."
                )
                closed = paper.market_close_position(
                    kite_client,
                    reason="MARKET_CUTOFF",
                )
                if closed or paper.position is None:
                    strategy_close_processed = True
                else:
                    print(
                        f"[{current_now.strftime('%Y-%m-%d %H:%M:%S')}] "
                        "STRATEGY CUTOFF: position still OPEN; retrying."
                    )

            if kite_client is not None and is_market_hours():
                if not (not ignore_strategy_cutoff and is_force_exit_time_reached(current_now)):
                    paper.monitor_open_position_fast(kite_client, current_now)
                try:
                    nifty_ltp = get_nifty_spot_ltp(kite_client)
                    capture.spot_sample(nifty_ltp, current_now)
                    if nifty_ltp is not None and is_spike_monitoring_allowed(current_now):
                        paper._v11_update_nifty_structure(nifty_ltp, current_now)
                        paper._v14_publish_structure_update(nifty_ltp)
                        paper.sample_spike_fast(
                            nifty_ltp,
                            current_now,
                            kite_client=kite_client,
                            report=paper.last_report_snapshot,
                        )
                except Exception as e:
                    log_error_once("SPIKE_FAST_SAMPLE", f"Spike sampling failed: {type(e).__name__}: {str(e)[:80]}")
            time.sleep(2.0)

    fast_thread = threading.Thread(target=fast_monitor_loop, daemon=True)
    fast_thread.start()

    if kite_client is not None:
        print("Stage 10 using live Zerodha NIFTY LTP for market price.")
    else:
        print(
            "Stage 10 running without live Kite LTP; "
            "new paper entries will be skipped."
        )

    if ignore_strategy_cutoff:
        print("TEST MODE: 15:25 IST strategy cutoff is disabled for this run.")

    target_label = "DYNAMIC" if args.target_points is None else int(args.target_points)

    if telegram_gui.configured:
        print("Telegram notifications: ENABLED")

        current_time = datetime.now(IST)
        is_market_open = is_market_hours()
        time_str = current_time.strftime("%I:%M %p IST")

        if not is_market_open:
            if current_time.weekday() >= 5:
                status_text = "WEEKEND"
                description = "Trade monitor is paused for the weekend."
                greeting = "🌙 Market Status 🌙"
            elif is_nse_holiday_for_date(current_time.date()):
                status_text = "NSE HOLIDAY"
                description = "Market is closed for a scheduled holiday."
                greeting = "🌙 Market Status 🌙"
            elif current_time < current_time.replace(hour=9, minute=15, second=0, microsecond=0):
                status_text = "PRE-MARKET"
                description = "Market has not opened yet. No trading signals will be generated."
                greeting = "🌅 Good Morning 🌅"
            elif current_time >= current_time.replace(hour=15, minute=25, second=0, microsecond=0) and not ignore_strategy_cutoff:
                status_text = "STRATEGY CLOSED"
                description = "Strategy cutoff reached. No new entries or spike alerts."
                greeting = "🔔 Strategy Status"
            else:
                status_text = "MARKET CLOSED"
                description = "Market is closed."
                greeting = "🌙 Market Status 🌙"

            telegram_gui.market_status({
                "greeting": greeting,
                "status": status_text,
                "time": time_str,
                "description": description,
            })
        else:
            telegram_gui.startup(
                symbol=args.symbol,
                sl_points=args.sl_points,
                target_points=target_label,
                lot_size=args.lot_size,
                dynamic_sl_enabled=True,
            )
    else:
        print("Telegram notifications: NOT CONFIGURED")

    holiday_warning = holiday_calendar_warning()
    if holiday_warning:
        print(f"WARNING: {holiday_warning}")
        if telegram_gui.configured:
            telegram_gui.send(f"\u26a0\ufe0f {holiday_warning}")

    print("Running Stage 9 with command:", " ".join(cmd))

    market_open_notified = False  # Track if market open notification sent
    market_close_notified = False  # Track if market close notification sent
    out_of_hours_notified = False  # Track if out of hours notification sent
    trading_started = False  # Track if trading mode has started
    MAX_STAGE9_RESTARTS = 20
    stage9_restarts = 0
    proc = None

    try:
        while True:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            in_stage9 = False
            stage9_block = []
            stage8_output_buffer = []  # Capture Stage 8 output lines
            for raw_line in proc.stdout:
                line = raw_line.rstrip("\n")
                print(line)

                # Check market hours status and send notifications
                now = datetime.now(IST)
                is_market_open = is_market_hours()

                # The strategy must stop processing new Stage 9 reports at 15:25.
                # The finally block performs the final force-exit/reconciliation.
                if not ignore_strategy_cutoff and is_force_exit_time_reached(now):
                    print(f"[{now.strftime('%H:%M:%S')}] STRATEGY CUTOFF reached; stopping Stage 9 processing.")
                    break

                # Detect when running outside market hours
                if not is_market_open and not out_of_hours_notified and not trading_started:
                    out_of_hours_notified = True
                    current_time = now.strftime("%I:%M %p")
                    weekday_name = now.strftime("%A")
                    telegram_gui.market_out_of_hours({
                        "time": current_time,
                        "day": weekday_name,
                        "symbol": args.symbol,
                    })

                if is_market_open and not market_open_notified:
                    # Market just opened
                    trading_started = True
                    market_open_notified = True
                    market_close_notified = False  # Reset close notification
                    out_of_hours_notified = False  # Reset out of hours notification
                    current_time = now.strftime("%I:%M %p")
                    telegram_gui.market_opened({
                        "time": current_time,
                        "symbol": args.symbol,
                    })

                elif not is_market_open and market_open_notified and not market_close_notified:
                    # Market just closed
                    market_close_notified = True
                    current_time = now.strftime("%I:%M %p")
                    telegram_gui.market_closed({
                        "time": current_time,
                        "symbol": args.symbol,
                        "total_trades": paper.trade_count,
                        "daily_pnl": paper.daily_pnl,
                        "closed_pnl": paper.pnl_closed,
                        "open_pnl": paper.pnl_open,
                        "net_pnl": paper.pnl_net,
                        "winners": paper.pnl_winners,
                        "losers": paper.pnl_losers,
                        "active_position": "CLOSED" if paper.position is None else "OPEN - action needed",
                    })

                if STAGE9_MARKER in line:
                    in_stage9 = True
                    stage9_block = [line]
                    continue

                if in_stage9:
                    stage9_block.append(line)

                    if is_stage9_report_end(line, stage9_block):
                        report = parse_stage9_block(stage9_block)

                        if report.get("aggregated_bias") is not None:
                            capture.report(report, stage8_output_buffer, "input")
                            paper.handle_report(
                                report,
                                kite_client=kite_client,
                                stage8_output=stage8_output_buffer,
                            )
                            capture.report(report, stage8_output_buffer, "complete")

                        in_stage9 = False
                        stage9_block = []
                        stage8_output_buffer = []
                        continue

                    if line.startswith("Running Stage 8"):
                        report = parse_stage9_block(stage9_block)

                        if report.get("aggregated_bias") is not None:
                            capture.report(report, stage8_output_buffer, "input")
                            paper.handle_report(
                                report,
                                kite_client=kite_client,
                                stage8_output=stage8_output_buffer,
                            )
                            capture.report(report, stage8_output_buffer, "complete")

                        in_stage9 = False
                        stage9_block = []
                        stage8_output_buffer = []
                else:
                    # NEW: Capture Stage 8 output lines
                    stage8_output_buffer.append(line)

            # Stage 9 is normally indefinite. Terminate it at the market cutoff
            # before waiting, otherwise EOD can be blocked forever.
            if not ignore_strategy_cutoff and is_force_exit_time_reached():
                print("15:25 cutoff reached; terminating Stage 9 subprocess...")
                try:
                    proc.terminate()
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                break
            rc = proc.wait()
            print(f"Stage 9 process exited with code {rc}")
            now = datetime.now(IST)
            if ignore_strategy_cutoff or not is_trading_day(now.date()) or is_force_exit_time_reached(now):
                break
            stage9_restarts += 1
            if stage9_restarts > MAX_STAGE9_RESTARTS:
                held = paper.position is not None
                notice = (f"\U0001f6a8 <b>V16 ENGINE STOPPED</b>\n"
                          f"Stage 9 scanner exited (code {rc}) and was restarted "
                          f"{MAX_STAGE9_RESTARTS} times. No new paper trades today."
                          + ("\nThe open paper trade is still watched until 15:25." if held else ""))
                print(notice)
                telegram_gui.send(notice)
                while paper.position is not None and not is_force_exit_time_reached():
                    time.sleep(5)
                break
            delay = min(60 * stage9_restarts, 300)
            reloaded = reload_kite_access_token(kite_client)
            notice = (f"\u26a0\ufe0f <b>V16 SCANNER RESTART {stage9_restarts}/{MAX_STAGE9_RESTARTS}</b>\n"
                      f"Stage 9 exited with code {rc} at {now.strftime('%H:%M:%S')} IST. "
                      f"Restarting in {delay}s"
                      + ("; Kite token reloaded from file." if reloaded else ".")
                      + ("\nOpen paper trade is still monitored." if paper.position is not None else ""))
            print(notice)
            telegram_gui.send(notice)
            time.sleep(delay)

    except KeyboardInterrupt:
        print(
            "Interrupted, terminating Stage 9 subprocess..."
        )
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    finally:
        stop_fast_monitor.set()
        fast_thread.join(timeout=5)

        if not ignore_strategy_cutoff and is_force_exit_time_reached():
            if paper.position is not None:
                paper.market_close_position(
                    kite_client,
                    reason="MARKET_CUTOFF",
                )
            if paper.position is None:
                paper.end_of_day_report(kite_client=kite_client)
        else:
            paper.end_of_day_report(kite_client=kite_client)

        # Always reconcile once more in the finalizer.  The old guard depended
        # on the local trading_started flag, which could remain False when the
        # Stage 9 child ended/was interrupted even though the CSV contained
        # completed trades.  That caused the EOD Telegram summary to be skipped.
        pnl_summary = paper.reconcile_pnl_from_csv(
            open_ltp=paper.last_option_ltp
        )

        session_has_activity = bool(
            trading_started
            or is_force_exit_time_reached()
            or pnl_summary.get("closed_trades", 0) > 0
            or paper.position is not None
        )

        if session_has_activity:
            # Build the trade-by-trade EOD Telegram report from today's CLOSE
            # records so the displayed trades and summary totals use one source.
            eod_trades = []
            try:
                import csv as _csv
                today_text = datetime.now(IST).strftime("%Y-%m-%d")
                seen_ids = set()
                if paper.csv_path.exists():
                    with paper.csv_path.open("r", encoding="utf-8", newline="") as fh:
                        for row in _csv.DictReader(fh):
                            if str(row.get("event", "")).strip().upper() != "CLOSE":
                                continue
                            exit_time = str(row.get("exit_time") or row.get("timestamp") or "").strip()
                            if not exit_time.startswith(today_text):
                                continue
                            trade_id = str(row.get("trade_id", "")).strip()
                            if trade_id and trade_id in seen_ids:
                                continue
                            if trade_id:
                                seen_ids.add(trade_id)
                            eod_trades.append({
                                "trade_id": trade_id,
                                "option_type": row.get("option_type", ""),
                                "strike": row.get("strike", ""),
                                "entry_price": row.get("option_entry_ltp", ""),
                                "exit_price": row.get("option_exit_ltp", ""),
                                "entry_time": row.get("entry_time", ""),
                                "exit_time": exit_time,
                                "pnl": row.get("pnl", ""),
                                "exit_reason": row.get("reason", ""),
                            })
            except Exception as exc:
                print(f"[V14 EOD] Trade detail extraction failed: {type(exc).__name__}: {exc}")

            if eod_trades:
                closed_values = []
                for trade in eod_trades:
                    try:
                        closed_values.append(float(trade.get("pnl") or 0.0))
                    except (TypeError, ValueError):
                        pass
                total_trades = len(eod_trades)
                winners = sum(1 for value in closed_values if value > 0)
                losers = sum(1 for value in closed_values if value < 0)
                gross_profit = sum(value for value in closed_values if value > 0)
                gross_loss = sum(abs(value) for value in closed_values if value < 0)
                closed_pnl = sum(closed_values)
            else:
                total_trades = pnl_summary.get("closed_trades", 0)
                winners = pnl_summary.get("winners", 0)
                losers = pnl_summary.get("losers", 0)
                gross_profit = pnl_summary.get("gross_profit", 0.0)
                gross_loss = pnl_summary.get("gross_loss", 0.0)
                closed_pnl = pnl_summary.get("closed_pnl", 0.0)

            telegram_gui.session_summary({
                "total_trades": total_trades,
                "daily_pnl": closed_pnl,
                "closed_pnl": closed_pnl,
                "open_pnl": pnl_summary.get("open_pnl", 0.0),
                "net_pnl": closed_pnl + pnl_summary.get("open_pnl", 0.0),
                "gross_profit": gross_profit,
                "gross_loss": gross_loss,
                "winners": winners,
                "losers": losers,
                "position_open": paper.position is not None,
                "trade_date": datetime.now(IST).strftime("%d-%b-%Y"),
                "trades": eod_trades,
            })

        if not telegram_gui.wait_until_idle(timeout=45):
            print("[TELEGRAM] Shutdown timed out before the delivery queue drained")
        capture.close()



def format_v146_eod_summary(summary):
    """Complete paper-trading EOD summary for the Telegram layer."""
    total = int(summary.get("closed_trades", summary.get("total_trades", 0)) or 0)
    winners = int(summary.get("winners", 0) or 0)
    losers = int(summary.get("losers", 0) or 0)
    gross_profit = float(summary.get("gross_profit", 0) or 0)
    gross_loss = float(summary.get("gross_loss", 0) or 0)
    net = float(summary.get("net_pnl", summary.get("daily_pnl", 0)) or 0)
    closed_pnl = float(summary.get("closed_pnl", net) or 0)
    open_pnl = float(summary.get("open_pnl", 0) or 0)
    win_rate = (winners / total * 100.0) if total else 0.0
    icon = "✅" if net >= 0 else "❌"
    return (
        "📊 NIFTY — EOD PAPER TRADING SUMMARY\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🎯 Mode              `PAPER TRADING`\n"
        f"📈 Total Trades      `{total}`\n"
        f"✅ Winning Trades    `{winners}`\n"
        f"❌ Losing Trades     `{losers}`\n"
        f"Win Rate             `{win_rate:.2f}%`\n\n"
        f"Gross Profit         `₹{gross_profit:.2f}`\n"
        f"Gross Loss           `₹{gross_loss:.2f}`\n"
        f"Closed P/L           `₹{closed_pnl:.2f}`\n"
        f"Open P/L             `₹{open_pnl:.2f}`\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"NET P/L              {icon} `₹{net:.2f}`\n\n"
        "⚠️ No real orders placed"
    )

# V14.6 PAPER ONLY: no live broker order placement is enabled.
if __name__ == "__main__":
    parser = build_arg_parser()
    args, unknown = parser.parse_known_args()
    run_stage10(args, unknown)
