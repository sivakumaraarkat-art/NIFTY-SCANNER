"""Live market data for the paper desk: Zerodha Kite Connect (NSE NFO + BSE BFO).

Paper trading only: this module reads quotes, instruments and candles. It has
no order functions and never calls Kite's order APIs.

Credentials are read from local files only (never printed):
  API key     : KITE_API_KEY env, .credentials.json {"zerodha": {"api_key"}}, or .kite_api_key
  API secret  : KITE_API_SECRET env or .credentials.json {"zerodha": {"api_secret"}}
                (needed only for the in-app login)
  Access token: .kite_access_token in the repo root or a parent folder, or KITE_ACCESS_TOKEN env
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "V16_ENGINE" / "scripts"))
import index_oi_scanner_stage8 as stage8  # noqa: E402  (real Stage 8 functions)

IST = ZoneInfo("Asia/Kolkata")

# Index definitions. SENSEX trades on BSE derivatives (BFO) with 100-point strikes.
INDEX_SPECS = {
    "NIFTY": dict(exchange="NFO", spot="NSE:NIFTY 50", step=50),
    "SENSEX": dict(exchange="BFO", spot="BSE:SENSEX", step=100),
}
CHAIN_STRIKES_EACH_SIDE = 10      # fetched for contract choice / Hero Zero
STAGE8_STRIKES_EACH_SIDE = stage8.STRIKES_EACH_SIDE  # 5, as in Stage 8


@dataclass
class IndexSetup:
    name: str
    exchange: str
    spot_symbol: str
    step: int
    expiry: date | None = None
    lot_size: int = 0
    options: pd.DataFrame = field(default_factory=pd.DataFrame)
    future_symbol: str | None = None
    future_token: int | None = None
    spot_token: int | None = None


def _read(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="utf-8").strip()
        return value or None
    except OSError:
        return None


def _credentials_json() -> dict:
    for folder in (ROOT, *ROOT.parents):
        path = folder / ".credentials.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data.get("zerodha", {}) if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}
    return {}


def token_path() -> Path:
    for folder in (ROOT, *ROOT.parents):
        if (folder / ".kite_access_token").exists():
            return folder / ".kite_access_token"
    return ROOT / ".kite_access_token"


class RateLimiter:
    """Kite allows about 1 quote call per second; keep calls spaced."""

    def __init__(self, min_gap=0.4):
        self.min_gap, self.last, self.lock = min_gap, 0.0, threading.Lock()

    def wait(self):
        with self.lock:
            gap = time.monotonic() - self.last
            if gap < self.min_gap:
                time.sleep(self.min_gap - gap)
            self.last = time.monotonic()


class KiteFeed:
    kind = "LIVE"

    def __init__(self):
        self.kite = None
        self.error = None
        self.connected = False
        self.instruments = {}
        self.instruments_day = None
        self.limiter = RateLimiter()

    # ---------------- credentials ----------------
    def api_key(self):
        return (os.getenv("KITE_API_KEY") or _credentials_json().get("api_key")
                or _read(ROOT / ".kite_api_key"))

    def api_secret(self):
        return os.getenv("KITE_API_SECRET") or _credentials_json().get("api_secret")

    def access_token(self):
        return _read(token_path()) or os.getenv("KITE_ACCESS_TOKEN")

    def status(self):
        return dict(source="Zerodha Kite Connect", api_key=bool(self.api_key()),
                    api_secret=bool(self.api_secret()), access_token=bool(self.access_token()),
                    connected=self.connected, error=self.error)

    def _client(self):
        from kiteconnect import KiteConnect
        return KiteConnect(api_key=self.api_key())

    def connect(self):
        """Validate the saved access token with a profile call."""
        self.connected = False
        if not self.api_key():
            self.error = "No Kite API key found (.kite_api_key or .credentials.json)."
            return False
        if not self.access_token():
            self.error = "Not logged in: no .kite_access_token yet. Open the Kite Connect tab."
            return False
        try:
            kite = self._client()
            kite.set_access_token(self.access_token())
            self.limiter.wait()
            kite.profile()
            self.kite, self.connected, self.error = kite, True, None
            return True
        except Exception as exc:  # message only, never the token
            self.error = f"Kite rejected the session: {type(exc).__name__}: {str(exc)[:120]}"
            return False

    def login_url(self):
        return self._client().login_url() if self.api_key() else None

    def complete_login(self, request_token):
        secret = self.api_secret()
        if not secret:
            self.error = "API secret missing: add KITE_API_SECRET or .credentials.json zerodha.api_secret."
            return False
        try:
            kite = self._client()
            session = kite.generate_session(request_token, api_secret=secret)
            path = token_path()
            path.write_text(session["access_token"], encoding="utf-8")
            return self.connect()
        except Exception as exc:
            self.error = f"Kite login failed: {type(exc).__name__}: {str(exc)[:120]}"
            return False

    # ---------------- instruments ----------------
    def setup(self, name, today=None) -> IndexSetup:
        today = today or datetime.now(IST).date()
        spec = INDEX_SPECS[name]
        ex = spec["exchange"]
        if self.instruments_day != today:
            self.instruments, self.instruments_day = {}, today
        if ex not in self.instruments:
            self.limiter.wait()
            self.instruments[ex] = pd.DataFrame(self.kite.instruments(ex))
        df = self.instruments[ex]
        df = df[df["name"] == name]
        opts = df[df["instrument_type"].isin(["CE", "PE"])].copy()
        opts["expiry"] = pd.to_datetime(opts["expiry"]).dt.date
        opts = opts[opts["expiry"] >= today]
        setup = IndexSetup(name=name, exchange=ex, spot_symbol=spec["spot"], step=spec["step"])
        if opts.empty:
            return setup
        setup.expiry = min(opts["expiry"])
        setup.options = opts[opts["expiry"] == setup.expiry]
        setup.lot_size = int(setup.options["lot_size"].iloc[0])
        futs = df[df["instrument_type"] == "FUT"].copy()
        if not futs.empty:
            futs["expiry"] = pd.to_datetime(futs["expiry"]).dt.date
            futs = futs[futs["expiry"] >= today].sort_values("expiry")
            if not futs.empty:
                setup.future_symbol = f"{ex}:{futs.iloc[0]['tradingsymbol']}"
                setup.future_token = int(futs.iloc[0]["instrument_token"])
        return setup

    # ---------------- quotes ----------------
    def ltp(self, keys):
        self.limiter.wait()
        return self.kite.ltp(list(keys))

    def quote(self, keys):
        self.limiter.wait()
        return self.kite.quote(list(keys))

    def spot(self, setup: IndexSetup):
        data = self.ltp([setup.spot_symbol]).get(setup.spot_symbol) or {}
        if data.get("instrument_token"):
            setup.spot_token = int(data["instrument_token"])
        return data.get("last_price")

    def chain(self, setup: IndexSetup, atm, each_side=CHAIN_STRIKES_EACH_SIDE):
        """Stage 8-style chain frame (strike, type, symbol, quote_time, ltp, volume, oi, bid, ask)."""
        strikes = [atm + i * setup.step for i in range(-each_side, each_side + 1)]
        rows = setup.options[setup.options["strike"].isin(strikes)]
        if rows.empty:
            return pd.DataFrame()
        keys = [f"{setup.exchange}:{s}" for s in rows["tradingsymbol"]]
        quotes = self.quote(keys)
        out = []
        for _, c in rows.iterrows():
            q = quotes.get(f"{setup.exchange}:{c['tradingsymbol']}")
            if not q:
                continue
            depth = q.get("depth") or {}
            bid = ((depth.get("buy") or [{}])[0] or {}).get("price") or None
            ask = ((depth.get("sell") or [{}])[0] or {}).get("price") or None
            out.append(dict(strike=int(c["strike"]), type=c["instrument_type"],
                            symbol=c["tradingsymbol"], quote_time=q.get("timestamp"),
                            ltp=float(q.get("last_price") or 0), volume=int(q.get("volume") or 0),
                            oi=int(q.get("oi") or 0), bid=bid, ask=ask))
        return pd.DataFrame(out)

    def option_quotes(self, items):
        """items: [(exchange, tradingsymbol)] -> {tradingsymbol: (ltp, bid, ask)}."""
        if not items:
            return {}
        quotes = self.quote([f"{ex}:{sym}" for ex, sym in items])
        out = {}
        for ex, sym in items:
            q = quotes.get(f"{ex}:{sym}")
            if q:
                depth = q.get("depth") or {}
                bid = ((depth.get("buy") or [{}])[0] or {}).get("price") or None
                ask = ((depth.get("sell") or [{}])[0] or {}).get("price") or None
                out[sym] = (float(q.get("last_price") or 0), bid, ask)
        return out

    def candles(self, token, interval="3minute"):
        """Completed candles via the real Stage 8 loader (cached per candle boundary)."""
        if not token:
            return pd.DataFrame()
        self.limiter.wait()
        return stage8.get_3minute_candles(self.kite, token, interval=interval)
