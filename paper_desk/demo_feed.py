"""SIMULATED market data, for testing the desk when Kite is not connected or
the market is closed. Prices, OI and candles are generated here (random walk
with trending phases, Black-Scholes premiums). Nothing in this file is real
market data: the desk keeps simulated trades in a separate journal
(paper_desk/data/simulated/) and the UI shows a SIMULATED banner.
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta

import pandas as pd

from feed import IST, IndexSetup, INDEX_SPECS, CHAIN_STRIKES_EACH_SIDE

START = {"NIFTY": 25850.0, "SENSEX": 84600.0}
LOT = {"NIFTY": 65, "SENSEX": 20}
IV = 0.13


def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(spot, strike, years, kind, vol=IV):
    years = max(years, 1 / (365 * 24 * 12))
    d1 = (math.log(spot / strike) + 0.5 * vol * vol * years) / (vol * math.sqrt(years))
    d2 = d1 - vol * math.sqrt(years)
    if kind == "CE":
        return max(0.05, spot * _ncdf(d1) - strike * _ncdf(d2))
    return max(0.05, strike * _ncdf(-d2) - spot * _ncdf(-d1))


class _Index:
    def __init__(self, name, rng):
        self.name, self.rng = name, rng
        self.spot = START[name]
        self.drift = 0.0
        self.regime_left = 0
        self.bars = []
        self.oi = {}
        self.vol_base = 900_000 if name == "NIFTY" else 120_000
        now = datetime.now(IST)
        for k in range(45, 0, -1):      # history so EMA20 and volume averages exist
            self._bar(now - timedelta(seconds=30 * k))

    def _bar(self, when):
        if self.regime_left <= 0:
            self.drift = self.rng.choice([-1, 1]) * self.rng.uniform(0.0004, 0.0011)
            if self.rng.random() < 0.25:
                self.drift = 0.0
            self.regime_left = self.rng.randint(8, 22)
        self.regime_left -= 1
        o = self.spot
        c = o * (1 + self.drift + self.rng.gauss(0, 0.0007))
        h, l = max(o, c) * (1 + abs(self.rng.gauss(0, 0.0003))), min(o, c) * (1 - abs(self.rng.gauss(0, 0.0003)))
        v = self.vol_base * self.rng.uniform(0.7, 1.4) * (1.5 if abs(self.drift) > 0.0007 else 1.0)
        self.spot = c
        self.bars.append(dict(date=when, open=o, high=h, low=l, close=c, volume=v))
        self.bars = self.bars[-200:]

    def tick(self):
        self.spot *= 1 + self.drift / 8 + self.rng.gauss(0, 0.00015)


class DemoFeed:
    kind = "SIMULATED"

    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        self.idx = {n: _Index(n, self.rng) for n in INDEX_SPECS}
        self.connected = True
        self.error = None
        self.last_bar = datetime.now(IST)
        self.setups = {}
        self.oi = {}

    def status(self):
        return dict(source="SIMULATED (generated prices, not market data)", api_key=False,
                    api_secret=False, access_token=False, connected=True, error=None)

    def connect(self):
        return True

    def setup(self, name, today=None):
        today = today or datetime.now(IST).date()
        spec = INDEX_SPECS[name]
        s = IndexSetup(name=name, exchange=spec["exchange"], spot_symbol=spec["spot"], step=spec["step"],
                       expiry=today + timedelta(days=2 if name == "NIFTY" else 4),
                       lot_size=LOT[name], future_symbol=f"{spec['exchange']}:{name}FUT",
                       future_token=hash(name + "F") % 10**6, spot_token=hash(name) % 10**6)
        self.setups[name] = s
        return s

    def _advance(self):
        now = datetime.now(IST)
        while (now - self.last_bar).total_seconds() >= 30:   # one simulated candle per 30 s
            self.last_bar += timedelta(seconds=30)
            for ix in self.idx.values():
                ix._bar(self.last_bar)
        for ix in self.idx.values():
            ix.tick()

    def spot(self, setup):
        self._advance()
        return round(self.idx[setup.name].spot, 2)

    def _years(self, setup):
        # Fixed time to expiry so simulated premiums stay realistic at any clock time.
        return max(1, (setup.expiry - datetime.now(IST).date()).days) / 365

    def _row(self, setup, strike, kind):
        ix = self.idx[setup.name]
        price = bs_price(ix.spot, strike, self._years(setup), kind)
        price = round(price * (1 + self.rng.gauss(0, 0.004)), 2)
        key = (setup.name, strike, kind)
        dist = abs(strike - ix.spot) / setup.step
        base = int(4_000_000 / (1 + 0.35 * dist)) if setup.name == "NIFTY" else int(600_000 / (1 + 0.35 * dist))
        oi = self.oi.get(key, base)
        bull = ix.drift > 0.0002
        bear = ix.drift < -0.0002
        flow = self.rng.uniform(0.002, 0.012)
        if (kind == "PE" and bull) or (kind == "CE" and bear):
            oi = int(oi * (1 + flow))          # writers add on the supporting side
        elif (kind == "CE" and bull) or (kind == "PE" and bear):
            oi = int(oi * (1 - flow))          # covering on the losing side
        oi = int(oi * (1 + self.rng.gauss(0, 0.002)))   # background flow
        self.oi[key] = max(1000, oi)
        spread = max(0.05, round(price * 0.003, 2))
        sym = f"{setup.name}SIM{strike}{kind}"
        return dict(strike=strike, type=kind, symbol=sym, quote_time=datetime.now(IST).replace(tzinfo=None),
                    ltp=price, volume=int(self.rng.uniform(1e5, 9e5)), oi=self.oi[key],
                    bid=round(price - spread, 2), ask=round(price + spread, 2))

    def chain(self, setup, atm, each_side=CHAIN_STRIKES_EACH_SIDE):
        rows = [self._row(setup, atm + i * setup.step, k)
                for i in range(-each_side, each_side + 1) for k in ("CE", "PE")]
        self._last_chain = {(r["symbol"]): r for r in rows}
        return pd.DataFrame(rows)

    def ltp(self, keys):
        out = {}
        for k in keys:
            name = "NIFTY" if "NIFTY" in k else "SENSEX"
            out[k] = {"last_price": round(self.idx[name].spot * 1.0006, 2)}
        return out

    def option_quotes(self, items):
        self._advance()
        out = {}
        for ex, sym in items:
            name = "NIFTY" if sym.startswith("NIFTY") else "SENSEX"
            try:
                strike, kind = int(sym[len(name) + 3:-2]), sym[-2:]
            except ValueError:
                continue
            setup = self.setups.get(name) or self.setup(name)
            price = round(bs_price(self.idx[name].spot, strike, self._years(setup), kind), 2)
            spread = max(0.05, round(price * 0.003, 2))
            out[sym] = (price, round(price - spread, 2), round(price + spread, 2))
        return out

    def candles(self, token, interval="3minute"):
        for name, s in self.setups.items():
            if token in (s.spot_token, s.future_token):
                df = pd.DataFrame(self.idx[name].bars)
                if token == s.future_token:
                    df = df.assign(open=df.open * 1.0006, high=df.high * 1.0006,
                                   low=df.low * 1.0006, close=df.close * 1.0006)
                return df.iloc[:-1].copy()   # completed candles only
        return pd.DataFrame()
