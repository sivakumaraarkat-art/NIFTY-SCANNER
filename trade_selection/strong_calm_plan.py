"""10-day "strong + calm" swing plan (27-Dec-2026, paper trading).

Every Monday the 100 most-traded stocks are ranked on long-term strength, no jump at the open and small daily movement.
The best 10 are taken in order while the money limit allows. Stop 1.5 x ATR, NO target, sell on trading day 10.
Backtest and limits: docs/swing_10day_plan_fix_20261227.md. Set SWING_PLAN=old in .env to go back to the old rules.

Features use completed daily candles only (never today's part-formed one) plus today's opening price, as in the backtest.
"""
from __future__ import annotations

import os
from datetime import date

import pandas as pd

PLAN = "STRONG_CALM_10D"
SETUP = "STRONG AND CALM"
TOP = 10
STOP_ATR = 1.5
HISTORY_DAYS = 400            # calendar days: about 270 candles, enough for the 250-day high
MIN_CANDLES = 60
MIN_STOCKS = 80               # ranks among fewer stocks would not be the tested rule
STRENGTH = ("d200", "r120x20", "smooth", "hi250")


def enabled() -> bool:
    return os.getenv("SWING_PLAN", PLAN).strip().upper() == PLAN


def completed_candles(df: pd.DataFrame, today: date | None = None) -> pd.DataFrame:
    """Drop today's part-formed candle."""
    days = pd.to_datetime(df["date"]).dt.date
    return df[days < (today or date.today())].reset_index(drop=True)


def features(df: pd.DataFrame) -> dict | None:
    """Values at the last completed candle; None when the history is too short."""
    if len(df) < MIN_CANDLES:
        return None
    h, l, c = (df[k].astype(float) for k in ("high", "low", "close"))  # noqa: E741
    prev = c.shift()
    tr = pd.concat([h - l, (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1, skipna=False)
    atr = tr.rolling(14).mean().iloc[-1]
    r20, r60, r120 = (c.pct_change(n).iloc[-1] for n in (20, 60, 120))
    vol60 = c.pct_change().rolling(60).std().iloc[-1]
    last = c.iloc[-1]
    if not atr > 0 or not last > 0:
        return None
    return {"close": last, "atr": atr, "atrp": atr / last,
            "d200": last / c.rolling(200, min_periods=100).mean().iloc[-1] - 1,
            "hi250": last / h.rolling(250, min_periods=100).max().iloc[-1] - 1,
            "r120x20": (1 + r120) / (1 + r20) - 1,
            "smooth": r60 / (vol60 * 60 ** 0.5)}


def score_table(rows: pd.DataFrame) -> pd.Series:
    """0-1 score from ranks within `rows` (one scan day). Needs the feature columns and `gap`."""
    rk = lambda col: rows[col].rank(pct=True).fillna(0.5)  # noqa: E731
    strength = sum(rk(f) for f in STRENGTH) / len(STRENGTH)
    return (2 * strength + (1 - rk("gap")) + (1 - rk("atrp"))) / 4


def select(data: dict[str, pd.DataFrame], quotes: dict[str, dict], today: date | None = None) -> list[dict]:
    """Candidates for rank_trade_candidates(), best first. `quotes`: symbol -> {"open", "ltp"}."""
    today = today or date.today()
    rows = []
    for symbol, df in data.items():
        done = completed_candles(df, today)
        q = quotes.get(symbol) or {}
        day_open, ltp = float(q.get("open") or 0), float(q.get("ltp") or 0)
        if done.empty or day_open <= 0 or ltp <= 0:
            continue
        if (today - pd.to_datetime(done["date"].iloc[-1]).date()).days > 6:
            continue                                    # stale prices
        f = features(done)
        if f is None:
            continue
        gap = day_open / f["close"] - 1
        if not -0.2 < gap < 0.25:
            print(f"      {symbol}: opening price {gap:+.0%} from the last close (split or bad price?), left out.")
            continue
        rows.append({"symbol": symbol, "gap": gap, "ltp": ltp, **f})
    if len(rows) < MIN_STOCKS:
        raise RuntimeError(f"Only {len(rows)} stocks have usable prices; the plan needs {MIN_STOCKS}. No picks made.")
    table = pd.DataFrame(rows)
    table["s"] = score_table(table)
    out = []
    for place, r in enumerate(table.sort_values("s", ascending=False).head(TOP).itertuples(), 1):
        out.append({"symbol": r.symbol, "setup": SETUP, "score": 90 + r.s, "entry": r.ltp,
                    "stop_loss": max(r.ltp - STOP_ATR * r.atr, r.ltp * 0.8), "atr": r.atr, "high_20d": None,
                    "plan": PLAN, "place": place,
                    "reasons": [f"{r.d200:+.0%} above its 200-day average" if r.d200 > 0 else "long-term strength",
                                f"moves about {r.atrp:.1%} a day"]})
    return out


def finish(ranked: list[dict]) -> list[dict]:
    """After sizing: this plan has no targets, so the ones the ranker added are removed."""
    for c in ranked:
        c["score"] = round((c["score"] - 90) * 100)
        for k in ("target_1", "target_2", "target_3", "risk_reward", "risk_reward_t2", "risk_reward_t3", "target_allocation"):
            c[k] = None
    return ranked


def live_quotes(kite, symbols: list[str]) -> dict[str, dict]:
    got = kite.quote([f"NSE:{s}" for s in symbols])
    return {k.split(":", 1)[1]: {"open": (q.get("ohlc") or {}).get("open"), "ltp": q.get("last_price")} for k, q in got.items()}
