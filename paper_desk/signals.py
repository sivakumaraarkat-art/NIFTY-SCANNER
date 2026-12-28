"""Stage 8 + Stage 9 signals for NIFTY and SENSEX, using the repo's real Stage 8 functions.

Each cycle (every 30 s, as in production) builds the same Stage 8 report as
V16_ENGINE/scripts/index_oi_scanner_stage8.py: OI change since the previous
cycle, spot EMA trend + futures VWAP/volume technicals, option structure, PCR,
then market bias, confidence and signal quality. Stage 9 then votes over the
last 3 reports (2 must agree), exactly like index_oi_scanner_stage9.py.
"""
from __future__ import annotations

from collections import Counter, deque
from datetime import datetime

import pandas as pd

from feed import IST, STAGE8_STRIKES_EACH_SIDE, stage8

STAGE9_WINDOW, STAGE9_THRESHOLD = 3, 2


def combine_technicals(spot_t, fut_t):
    """Same combination as Stage 8's scanner loop: spot EMA trend, futures VWAP/volume."""
    t = {
        "vwap": fut_t["vwap"], "ema9": spot_t["ema9"], "ema20": spot_t["ema20"],
        "volume": fut_t["volume"], "average_volume": fut_t["average_volume"],
        "volume_ratio": fut_t["volume_ratio"], "technical_bias": "NEUTRAL",
        "vwap_status": fut_t["vwap_status"], "ema_status": spot_t["ema_status"],
        "volume_status": fut_t["volume_status"],
        "rejection_status": spot_t.get("rejection_status", "NONE"),
        "pattern_status": spot_t.get("pattern_status", "NONE"),
        "is_climax": fut_t.get("is_climax", False) or spot_t.get("is_climax", False),
    }
    bull = bear = 0
    if t["ema_status"] == "BULLISH":
        bull += 2
    elif t["ema_status"] == "BEARISH":
        bear += 2
    if t["vwap_status"] == "ABOVE":
        bull += 1
    elif t["vwap_status"] == "BELOW":
        bear += 1
    pattern, rejection = t.get("pattern_status"), t.get("rejection_status")
    if t.get("is_climax"):
        t["technical_bias"] = "CAUTION_CLIMAX_EXHAUSTION"
    elif bull >= 3:
        if rejection == "BEARISH_REJECTION" or pattern == "BULL_TRAP_CONFIRMED":
            t["technical_bias"] = "CAUTION_BULL_TRAP"
        elif pattern in ("BEARISH_CONFIRMED", "BEARISH_ENGULFING_CONFIRMED", "SHOOTING_STAR_CONFIRMED"):
            t["technical_bias"] = "CAUTION_UNCONFIRMED_REVERSAL"
        else:
            t["technical_bias"] = "BULLISH"
    elif bear >= 3:
        if rejection == "BULLISH_REJECTION" or pattern == "BEAR_TRAP_CONFIRMED":
            t["technical_bias"] = "CAUTION_BEAR_TRAP"
        elif pattern in ("BULLISH_CONFIRMED", "BULLISH_ENGULFING_CONFIRMED", "HAMMER_CONFIRMED"):
            t["technical_bias"] = "CAUTION_UNCONFIRMED_REVERSAL"
        else:
            t["technical_bias"] = "BEARISH"
    return t


def stage9_vote(window, last):
    """index_oi_scanner_stage9.print_stage9_report, without printing."""
    total = len(window)
    counts = Counter(window)
    bull, bear = counts.get("BULLISH", 0), counts.get("BEARISH", 0)
    if total < STAGE9_WINDOW:  # Stage 9 reports only once the window is full
        return dict(aggregated_bias="NEUTRAL", bias_consistency="WARMING_UP", conflict=False,
                    final_bias="NEUTRAL", votes=f"{total}/{STAGE9_WINDOW}", window=list(window))
    if bull >= STAGE9_THRESHOLD and bull > bear:
        bias, n = "BULLISH", bull
    elif bear >= STAGE9_THRESHOLD and bear > bull:
        bias, n = "BEARISH", bear
    else:
        bias, n = "NEUTRAL", counts.get("NEUTRAL", 0)
    if bias in ("BULLISH", "BEARISH"):
        consistency = "STRONG" if n == total else ("CONFIRMED" if n >= STAGE9_THRESHOLD else "WEAK")
    else:
        consistency = "UNCONFIRMED"
    conflict = False
    pcr = last.get("pcr")
    tech = str(last.get("technical_bias", "")).upper()
    vol = str(last.get("volume_status", "")).upper()
    if pcr is not None:
        pcr_bias = "BULLISH" if pcr > 1.10 else ("BEARISH" if pcr < 0.90 else "NEUTRAL")
        if bias == "BULLISH" and pcr_bias == "BEARISH":
            conflict = not (tech == "BULLISH" and vol in ("NORMAL", "HIGH", "STRONG") and pcr >= 0.60)
        elif bias == "BEARISH" and pcr_bias == "BULLISH":
            conflict = not (tech == "BEARISH" and vol in ("NORMAL", "HIGH", "STRONG") and pcr <= 1.40)
    if vol in ("LOW", "WEAK", "CLIMAX") and bias != "NEUTRAL":
        conflict = True
    if any(b in tech for b in ("CAUTION", "TRAP", "CLIMAX", "REJECTION")) and bias != "NEUTRAL":
        conflict = True
    final = f"{bias} WITH CAUTION" if conflict and bias != "NEUTRAL" else bias
    return dict(aggregated_bias=bias, bias_consistency=consistency, conflict=conflict,
                final_bias=final, votes=f"{n}/{total}", window=list(window))


def _direction(market_bias):
    text = str(market_bias or "").upper()
    return "BULLISH" if "BULLISH" in text else ("BEARISH" if "BEARISH" in text else "NEUTRAL")


class IndexSignals:
    """One index's Stage 8 + Stage 9 state."""

    def __init__(self, setup, feed):
        self.setup, self.feed = setup, feed
        self.previous = {}
        self.window = deque(maxlen=STAGE9_WINDOW)
        self.report = None
        self.chain = pd.DataFrame()
        self.spot = None
        self.cycles = 0

    def cycle(self, now=None):
        now = now or datetime.now(IST)
        s = self.setup
        spot = self.feed.spot(s)
        if spot is None:
            raise RuntimeError(f"No {s.name} spot price")
        self.spot = float(spot)
        atm = int(round(self.spot / s.step) * s.step)
        full = self.feed.chain(s, atm)
        self.chain = full
        lo, hi = atm - STAGE8_STRIKES_EACH_SIDE * s.step, atm + STAGE8_STRIKES_EACH_SIDE * s.step
        df = full[(full["strike"] >= lo) & (full["strike"] <= hi)].copy() if not full.empty else full
        ok, chain_reason = stage8.option_chain_quality(df, now)
        if not ok:
            df = pd.DataFrame()

        # OI change since the previous cycle (Stage 8 keeps the same per-symbol snapshot).
        if not df.empty:
            changes, acts = [], []
            for _, row in df.iterrows():
                old = self.previous.get(row["symbol"])
                if old:
                    changes.append(row["oi"] - old["oi"])
                    acts.append(stage8.classify_activity(old["ltp"], row["ltp"], old["oi"], row["oi"]))
                else:
                    changes.append(0)
                    acts.append("BASELINE")
                self.previous[row["symbol"]] = {"ltp": row["ltp"], "oi": row["oi"]}
            df["oi_change"], df["activity"] = changes, acts
            # Expose per-strike OI change on the full chain for the UI.
            if not self.chain.empty:
                m = dict(zip(df["symbol"], df["oi_change"]))
                self.chain = self.chain.assign(oi_change=self.chain["symbol"].map(m).fillna(0))

        spot_candles = self.feed.candles(s.spot_token)
        fut_candles = self.feed.candles(s.future_token)
        fut_price = None
        if s.future_symbol:
            fut_price = (self.feed.ltp([s.future_symbol]).get(s.future_symbol) or {}).get("last_price")
        if fut_price is None and not fut_candles.empty:
            fut_price = float(fut_candles["close"].iloc[-1])
        technical = combine_technicals(stage8.calculate_technical_analysis(spot_candles, self.spot),
                                       stage8.calculate_technical_analysis(fut_candles, fut_price))

        if not df.empty:
            ce, pe = df[df["type"] == "CE"], df[df["type"] == "PE"]
            call_oi, put_oi = ce["oi"].sum(), pe["oi"].sum()
            pcr = float(put_oi / call_oi) if call_oi > 0 else 0.0
            structure = stage8.calculate_option_structure(ce["oi_change"].sum(), pe["oi_change"].sum(), pcr)
            s8 = stage8.calculate_stage8_market_bias(technical=technical, option_structure=structure, pcr=pcr)
            max_call = int(ce.loc[ce["oi"].idxmax(), "strike"]) if not ce.empty else None
            max_put = int(pe.loc[pe["oi"].idxmax(), "strike"]) if not pe.empty else None
        else:
            pcr, max_call, max_put = None, None, None
            structure = {"bias": "NEUTRAL", "score": 0, "reasons": []}
            s8 = {"market_bias": "NEUTRAL", "bullish_points": 0, "bearish_points": 0,
                  "confidence": "LOW", "volume_confirmation": technical["volume_status"],
                  "signal_quality": "WAIT", "reasons": [f"option chain rejected: {chain_reason}"]}

        report = dict(index=s.name, time=now.strftime("%H:%M:%S"), spot=self.spot, atm=atm,
                      expiry=str(s.expiry), pcr=None if pcr is None else round(pcr, 3),
                      chain_ok=ok, chain_reason=chain_reason, max_call_oi_strike=max_call,
                      max_put_oi_strike=max_put, market_bias=s8["market_bias"],
                      bullish_points=s8["bullish_points"], bearish_points=s8["bearish_points"],
                      confidence=s8["confidence"], signal_quality=s8["signal_quality"],
                      reasons=s8["reasons"], option_structure=structure["bias"],
                      technical_bias=technical["technical_bias"], ema_status=technical["ema_status"],
                      vwap_status=technical["vwap_status"], volume_status=technical["volume_status"],
                      volume_ratio=technical["volume_ratio"], ema9=technical["ema9"],
                      ema20=technical["ema20"], vwap=technical["vwap"])
        self.window.append(_direction(s8["market_bias"]))
        report.update(stage9_vote(self.window, report))
        self.report = report
        self.cycles += 1
        return report
