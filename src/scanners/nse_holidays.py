"""NSE trading holidays shared by every scanner.

Reads ``trader-in/holidays.json`` in any of the formats that have been written to it:

* the india-entry / india-alerts cache: ``{"holidays": {"2026-01-26": "Republic Day", ...}}``
* a list of entries: ``{"holidays": [{"date": "2026-01-26", "name": "..."}, ...]}``
* NSE's raw holiday-master API: ``{"CM": [{"tradingDate": "26-Jan-2026", ...}, ...]}``

and always adds the built-in calendar below, so a missing or partial file never turns a
holiday into a trading day. Weekends are not listed: callers check ``weekday() >= 5``.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOLIDAYS_FILE = ROOT / "trader-in" / "holidays.json"

# NSE circular for 2026 (weekday holidays only).
NSE_HOLIDAYS_2026 = {
    date(2026, 1, 15): "Municipal Corporation Election - Maharashtra",
    date(2026, 1, 26): "Republic Day",
    date(2026, 3, 3): "Holi",
    date(2026, 3, 26): "Shri Ram Navami",
    date(2026, 3, 31): "Shri Mahavir Jayanti",
    date(2026, 4, 3): "Good Friday",
    date(2026, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2026, 5, 1): "Maharashtra Day",
    date(2026, 5, 28): "Bakri Id",
    date(2026, 6, 26): "Muharram",
    date(2026, 9, 14): "Ganesh Chaturthi",
    date(2026, 10, 2): "Mahatma Gandhi Jayanti",
    date(2026, 10, 20): "Dussehra",
    date(2026, 11, 10): "Diwali-Balipratipada",
    date(2026, 11, 24): "Prakash Gurpurb Sri Guru Nanak Dev",
    date(2026, 12, 25): "Christmas",
}

# TENTATIVE (third-party lists, 19-Dec-2026): replace with the NSE 2027 circular.
NSE_HOLIDAYS_2027_TENTATIVE = {
    date(2027, 1, 26): "Republic Day",
    date(2027, 3, 10): "Id-ul-Fitr (Ramzan Eid)",
    date(2027, 3, 22): "Holi",
    date(2027, 3, 26): "Good Friday",
    date(2027, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2027, 4, 15): "Shri Ram Navami",
    date(2027, 4, 19): "Shri Mahavir Jayanti",
    date(2027, 5, 17): "Bakri Id",
    date(2027, 6, 16): "Muharram",
    date(2027, 10, 29): "Diwali Laxmi Pujan (Muhurat trading)",
}

BUILT_IN = {**NSE_HOLIDAYS_2026, **NSE_HOLIDAYS_2027_TENTATIVE}


def _parse_day(text) -> date | None:
    text = str(text or "").strip()
    for fmt, piece in (("%Y-%m-%d", text[:10]), ("%d-%b-%Y", text), ("%d-%B-%Y", text), ("%d-%m-%Y", text)):
        try:
            return datetime.strptime(piece, fmt).date()
        except ValueError:
            continue
    return None


def holidays_from_payload(data) -> dict[date, str]:
    """Holidays in one parsed holidays.json payload, whatever its format."""
    found: dict[date, str] = {}
    if not isinstance(data, dict):
        return found
    block = data.get("holidays")
    if isinstance(block, dict):
        for key, name in block.items():
            day = _parse_day(key)
            if day:
                found[day] = str(name)
    elif isinstance(block, list):
        for item in block:
            if isinstance(item, dict):
                day = _parse_day(item.get("date") or item.get("tradingDate"))
                if day:
                    found[day] = str(item.get("name") or item.get("description") or "")
    for item in data.get("CM", []) or []:
        if isinstance(item, dict):
            day = _parse_day(item.get("tradingDate"))
            if day:
                found[day] = str(item.get("description") or "")
    return found


def load_holiday_names(paths=None) -> dict[date, str]:
    """Built-in calendar plus every readable holidays file in ``paths`` (default: trader-in)."""
    merged = dict(BUILT_IN)
    for path in paths or [HOLIDAYS_FILE]:
        path = Path(path)
        if not path.exists():
            continue
        try:
            merged.update(holidays_from_payload(json.loads(path.read_text(encoding="utf-8"))))
        except Exception:
            continue
    return merged


def load_nse_holidays(paths=None) -> set[date]:
    return set(load_holiday_names(paths))


def is_nse_holiday(day: date, paths=None) -> bool:
    return day in load_holiday_names(paths)
