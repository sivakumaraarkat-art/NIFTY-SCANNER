"""Robust NIFTY option contract selection from the live NFO instrument master.

The selector deliberately treats Zerodha's NFO instrument cache as the source of
truth for expiry, strike availability and the exact trading symbol. It never
constructs a trading symbol for a contract that is not present in the cache.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Dict, Iterable, Optional, Tuple
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def parse_expiry_date(value, reference_date: Optional[date] = None) -> Optional[date]:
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

    for fmt in ("%d%b",):
        try:
            parsed = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        ref = reference_date or datetime.now(IST).date()
        parsed = parsed.replace(year=ref.year)
        if parsed < ref:
            parsed = parsed.replace(year=ref.year + 1)
        return parsed

    return None


def expiry_text(expiry_date: Optional[date]) -> str:
    return expiry_date.strftime("%d%b").upper() if expiry_date else ""


def future_expiries(nfo_cache: Dict[Tuple[str, int, str], str], today: Optional[date] = None):
    """Return sorted future NIFTY expiry dates actually present in the cache.

    No weekday assumption is made here. This is intentional: if an exchange
    holiday changes the weekly expiry to another trading day, the instrument
    master remains authoritative.
    """
    today = today or datetime.now(IST).date()
    expiries = set()
    for key in nfo_cache:
        if not isinstance(key, tuple) or len(key) != 3:
            continue
        expiry_key, _, option_type = key
        if str(option_type).upper() not in {"CE", "PE"}:
            continue
        expiry = parse_expiry_date(expiry_key, today)
        if expiry is not None and expiry >= today:
            expiries.add(expiry)
    return sorted(expiries)


def nearest_expiry(nfo_cache: Dict[Tuple[str, int, str], str], today: Optional[date] = None) -> Optional[date]:
    expiries = future_expiries(nfo_cache, today=today)
    return expiries[0] if expiries else None


def available_contracts_for_expiry(
    nfo_cache: Dict[Tuple[str, int, str], str],
    expiry_date: date,
    option_type: str,
):
    option_type = str(option_type).strip().upper()
    if option_type not in {"CE", "PE"}:
        return {}
    prefix = expiry_date.isoformat()
    out = {}
    for key, symbol in nfo_cache.items():
        if not isinstance(key, tuple) or len(key) != 3:
            continue
        expiry_key, strike, typ = key
        if str(expiry_key) != prefix or str(typ).upper() != option_type:
            continue
        try:
            strike_value = int(float(strike))
        except (TypeError, ValueError):
            continue
        if strike_value > 0 and symbol:
            out[strike_value] = str(symbol)
    return out


def nearest_available_strike(strikes: Iterable[int], nifty_ltp: float) -> Optional[int]:
    try:
        price = float(nifty_ltp)
    except (TypeError, ValueError):
        return None
    candidates = sorted({int(s) for s in strikes if int(s) > 0})
    if not candidates or price <= 0:
        return None
    return min(candidates, key=lambda strike: (abs(strike - price), strike))


def select_contract(
    nfo_cache: Dict[Tuple[str, int, str], str],
    nifty_ltp: float,
    option_type: str,
    stage8_metrics: Optional[dict] = None,
    min_premium: float = 100.0,
    max_premium: float = 150.0,
    search_points: float = 200.0,
    require_premium: bool = True,
):
    """Select one exact, currently-listed NIFTY option contract.

    Selection order:
      1. nearest expiry actually present in NFO cache;
      2. nearby strikes actually present in that expiry;
      3. if premium data exists, prefer the 100-150 band and rank by OI/dOI;
      4. otherwise use nearest available strike only when premium filtering is
         disabled. With require_premium=True, no suitable contract means NO TRADE.
    """
    option_type = str(option_type).strip().upper()
    if option_type not in {"CE", "PE"}:
        return None

    expiry = nearest_expiry(nfo_cache)
    if expiry is None:
        return None

    contracts = available_contracts_for_expiry(nfo_cache, expiry, option_type)
    if not contracts:
        return None

    atm = nearest_available_strike(contracts.keys(), nifty_ltp)
    if atm is None:
        return None

    try:
        spot = float(nifty_ltp)
    except (TypeError, ValueError):
        return None

    nearby = [
        strike for strike in contracts
        if abs(strike - spot) <= float(search_points)
    ]
    if not nearby:
        nearby = [atm]

    metrics = stage8_metrics or {}
    ranked = []
    premium_candidates = []

    for strike in nearby:
        metric = metrics.get(strike, {}) if isinstance(metrics, dict) else {}
        premium = metric.get("ltp")
        oi = metric.get("oi")
        oi_change = metric.get("oi_change")

        if premium is not None:
            try:
                premium = float(premium)
            except (TypeError, ValueError):
                premium = None

        if premium is not None and min_premium <= premium <= max_premium:
            premium_candidates.append(strike)
            oi_score = abs(float(oi or 0))
            oi_change_score = max(float(oi_change or 0), 0.0)
            proximity = abs(strike - atm)
            score = (oi_change_score * 0.6) + (oi_score * 0.00001) - (proximity * 0.01)
            ranked.append((score, strike, premium))

    if ranked:
        _, strike, premium = max(ranked, key=lambda item: item[0])
        return {
            "expiry_date": expiry,
            "expiry": expiry_text(expiry),
            "strike": int(strike),
            "option_type": option_type,
            "tradingsymbol": contracts[int(strike)],
            "premium": premium,
            "selection": "PREMIUM_RANGE",
        }

    if require_premium:
        return None

    strike = atm
    return {
        "expiry_date": expiry,
        "expiry": expiry_text(expiry),
        "strike": int(strike),
        "option_type": option_type,
        "tradingsymbol": contracts[int(strike)],
        "premium": None,
        "selection": "NEAREST_AVAILABLE_STRIKE",
    }


def resolve_exact_symbol(
    nfo_cache: Dict[Tuple[str, int, str], str],
    strike: int,
    option_type: str,
    expiry=None,
) -> Optional[str]:
    option_type = str(option_type).strip().upper()
    if option_type not in {"CE", "PE"}:
        return None

    target = parse_expiry_date(expiry) if expiry is not None else nearest_expiry(nfo_cache)
    if target is None:
        return None

    try:
        strike_value = int(float(strike))
    except (TypeError, ValueError):
        return None

    return nfo_cache.get((target.isoformat(), strike_value, option_type))


def validate_selected_contract(
    nfo_cache: Dict[Tuple[str, int, str], str],
    selection: Optional[dict],
) -> bool:
    """Return True only when the selected contract still exists in the NFO cache."""
    if not isinstance(selection, dict):
        return False
    symbol = selection.get("tradingsymbol")
    strike = selection.get("strike")
    option_type = str(selection.get("option_type", "")).upper()
    expiry = parse_expiry_date(selection.get("expiry_date") or selection.get("expiry"))
    if not symbol or expiry is None or option_type not in {"CE", "PE"}:
        return False
    try:
        strike = int(float(strike))
    except (TypeError, ValueError):
        return False
    return nfo_cache.get((expiry.isoformat(), strike, option_type)) == str(symbol)
