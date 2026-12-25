"""Cached, rate-limited reads of real expired-option candles from Fyers. Data only; no order code.

Every answer is kept in fyers_options/cache.sqlite, so a stopped download continues where it was.
Run with D:/NiftyScanner/backtest_data_local/fyers_venv/Scripts/python.exe after shared/fyers/1_LOGIN.bat.
"""
import json
import os
import sqlite3
import sys
import threading
import zlib
from pathlib import Path

sys.path.insert(0, "D:/NiftyScanner/shared/fyers")
import fyers_sensex as F  # noqa: E402  (its limiter keeps us under Fyers' 10/s and 500/min)

DATA = Path("D:/NiftyScanner/backtest_data_local")
OUT = DATA / "fyers_options"
F.PER_MIN = int(os.getenv("FY_PER_MIN", F.PER_MIN))   # share the limit when two downloads run together
_db = sqlite3.connect(OUT / "cache.sqlite", check_same_thread=False, timeout=60)
_db.execute("create table if not exists c(k text primary key, v blob)")
_lock = threading.Lock()
_client = None


def client():
    global _client
    if _client is None:
        _client = F.client()
    return _client


def cached(key, fetch=None):
    with _lock:
        row = _db.execute("select v from c where k=?", (key,)).fetchone()
    if row:
        return json.loads(zlib.decompress(row[0]))
    if fetch is None:
        return None
    val = fetch()                    # raises F.ApiError on a real failure: nothing is stored then
    with _lock:
        _db.execute("insert or replace into c values(?,?)", (key, zlib.compress(json.dumps(val).encode())))
        _db.commit()
    return val


def expiries(under, a, b, online=True):
    return cached(f"exp|{under}|{a}|{b}", (lambda: sorted(set(F.call(client().expiry_dates, {
        "symbol": under, "range_from": a, "range_to": b, "date_format": "1"}).get("data", {}).get("expiry_dates", {}).get("options", [])))) if online else None)


def book(under, expiry, online=True):
    def fetch():
        try:
            return F.call(client().history_underlying_symbols, {"symbol": under, "expiry_date": expiry}).get("data", {}).get("contracts", {})
        except F.ApiError as e:
            if "Invalid input" in str(e):     # a name Fyers does not know for that month: remember it as empty
                return {}
            raise
    return cached(f"book|{under}|{expiry}", fetch if online else None)


def bars(sym, a, b, online=True, res="1", live=False):
    """[[epoch, o, h, l, c, volume, oi], ...]; live=True for contracts that have not expired yet."""
    def fetch():
        q = {"symbol": sym, "resolution": res, "date_format": "1", "range_from": a, "range_to": b}
        r = F.call(client().history, dict(q, cont_flag="0", oi_flag="1")) if live else F.call(client().fno_historical_data, dict(q, include_oi="1"))
        return r.get("candles") or []
    return cached(f"{res}|{sym}|{a}|{b}", fetch if online else None)
