#!/usr/bin/env python3
"""
crude_master_analyzer.py
═════════════════════════════════════════════════════════════════
Unified Production MCX Crude Oil Deep Technical, Options Chain & Best-Strike Engine.

Features:
  • Auto-detects active front-month & next-month MCX CRUDEOIL Futures (never expires).
  • Auto-detects nearest active CRUDEOIL Options expiry (>= today).
  • Computes 5m Intraday VWAP (IST), 15m EMA 9/21/50, 15m RSI(14), and Classic Pivots
    on the active underlying future.
  • Dynamically builds ATM ±8 strikes options chain, computing accurate PCR,
    Major Call Resistance, Major Put Support, and Max Pain on the exact same strike set.
  • Ranks and recommends the #1 Best Actionable Strike (ATM Primary + ITM Safe + Hedge)
    with Entry, Stop-Loss, Target 1, Target 2, and Bid-Ask spread audit.
  • Optional --telegram and --save-json flags for automation; --close for the session-close summary.

Review fixes 20-Dec-2026:
  • Capital / risk per lot use the contract size (CRUDEOIL 100 barrels, CRUDEOILM 10): Kite's
    lot_size is 1 on MCX, so the old figures were 100x too small.
  • The analysed future is the one the options are written on (Jan options -> Jan future), not
    simply the nearest future, which can be expiring.
  • VWAP is the exchange session VWAP from the quote (average_price), candles as a fallback.
  • No signal is sent when the last trade is stale (market closed, MCX holiday).
  • NEUTRAL bias sends no trade cards; --close sends levels only, no buy cards.
  • Options expiring today are skipped: the next series is used.

Usage:
  python src/scanners/crude_master_analyzer.py
  python src/scanners/crude_master_analyzer.py --telegram --save-json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests
from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from telegram_alerts import tg_ui as ui  # noqa: E402

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

IST = timezone(timedelta(hours=5, minutes=30))
CRUDE_MULTIPLIER = {"CRUDEOIL": 100, "CRUDEOILM": 10}   # barrels per lot; Kite's lot_size is 1 on MCX
STALE_QUOTE_MINUTES = 15                                   # older last trade = market closed / holiday


def contract_multiplier(name: str) -> int:
    return CRUDE_MULTIPLIER.get(str(name or "").upper(), 100)


def pick_underlying_future(futs: List[Dict[str, Any]], option_expiry) -> Optional[Dict[str, Any]]:
    """The future an MCX crude option settles into: the first future expiring on/after the option.

    MCX crude options expire a few days before their future (Jan options 15-Jan, Jan future 19-Jan),
    so in those days the nearest future is still the expiring month while the options are on the next."""
    eligible = sorted((f for f in futs if f["_exp"] >= option_expiry), key=lambda f: f["_exp"])
    return eligible[0] if eligible else (sorted(futs, key=lambda f: f["_exp"])[-1] if futs else None)


def pick_option_expiry(expiries, today):
    """Nearest option expiry AFTER today. On expiry day the old code recommended options that
    expired within the hour (16-Dec-2026: 7200CE at Rs19 at 22:30); roll to the next series instead."""
    later = sorted({e for e in expiries if e > today})
    return later[0] if later else min(expiries)


def last_trade_age_minutes(q: Dict[str, Any], now_ist: datetime) -> Optional[float]:
    """Minutes since the contract last traded (None when Kite gives no time)."""
    ltt = q.get("last_trade_time") or q.get("timestamp")
    if not ltt:
        return None
    if isinstance(ltt, str):
        try:
            ltt = datetime.fromisoformat(ltt)
        except ValueError:
            return None
    if ltt.tzinfo is None:
        ltt = ltt.replace(tzinfo=IST)
    return (now_ist - ltt).total_seconds() / 60.0


def session_vwap(q: Dict[str, Any], df_5m: "pd.DataFrame", session_date_str: str, fallback: float) -> float:
    """Exchange session VWAP (quote average_price); else 5-minute candles of the session day."""
    avg = float(q.get("average_price") or 0.0)
    if avg > 0:
        return avg
    if df_5m is not None and not df_5m.empty:
        d = df_5m[df_5m["date"].astype(str).str.startswith(session_date_str)]
        if not d.empty and d["volume"].sum() > 0:
            tp = (d["high"] + d["low"] + d["close"]) / 3.0
            return float((d["volume"] * tp).sum() / d["volume"].sum())
    return fallback
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")


def _get_kite() -> Any:
    """Resolve authenticated KiteConnect client via options_data_provider or local token files."""
    try:
        from src.scanners.options_data_provider import get_kite_client
        kite = get_kite_client()
        if kite is not None:
            return kite
    except Exception:
        pass

    from kiteconnect import KiteConnect

    search_roots = [
        Path("/home/ubuntu/NiftyScanner"),
        ROOT,
        Path("."),
    ]
    api_key = os.getenv("ZERODHA_API_KEY", "").strip()
    token = os.getenv("ZERODHA_ACCESS_TOKEN", "").strip()

    for base in search_roots:
        if not api_key and (base / ".kite_api_key").exists():
            api_key = (base / ".kite_api_key").read_text(encoding="utf-8").strip()
        if not token and (base / ".kite_access_token").exists():
            token = (base / ".kite_access_token").read_text(encoding="utf-8").strip()

    if not api_key or not token:
        raise RuntimeError("Kite API key or access token not found.")

    kite = KiteConnect(api_key=api_key)
    kite.set_access_token(token)
    kite.profile()
    return kite


def _normalize_date(val: Any) -> Optional[datetime.date]:
    if isinstance(val, datetime):
        return val.date()
    if hasattr(val, "year") and hasattr(val, "month") and hasattr(val, "day"):
        return val
    if isinstance(val, str) and len(val) >= 10:
        try:
            return datetime.strptime(val[:10], "%Y-%m-%d").date()
        except Exception:
            return None
    return None


def _compute_max_pain(strikes: List[float], ce_oi_map: Dict[float, int], pe_oi_map: Dict[float, int]) -> float:
    """Compute options Max Pain strike from Call and Put OI maps."""
    if not strikes:
        return 0.0
    best_strike = strikes[0]
    min_pain = float("inf")
    for test_s in strikes:
        pain = 0.0
        for s in strikes:
            if test_s > s:
                pain += (test_s - s) * ce_oi_map.get(s, 0)
            elif test_s < s:
                pain += (s - test_s) * pe_oi_map.get(s, 0)
        if pain < min_pain:
            min_pain = pain
            best_strike = test_s
    return best_strike


def _send_telegram(html_text: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("PORTFOLIO_TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("PORTFOLIO_TELEGRAM_CHAT_ID", "")
    ok = ui.send(token, chat_id, html_text)
    if ok:
        print("✅ Crude Oil analysis dispatched to Telegram.")
    return ok


def render_crude_signal(p: Dict[str, Any], future: str, chg_pct: float, plans: List[Dict[str, Any]],
                        close: bool = False) -> str:
    bias = p["bias"]
    icon = {"BULLISH": "🟢", "BEARISH": "🔴"}.get(bias, "⚪")
    ltp, vwap = float(p["future_ltp"]), float(p["vwap"])
    piv = p["pivots"]
    market = ui.kv([
        ("Future", f"₹{ltp:,.1f}  {chg_pct:+.2f}%"),
        ("VWAP", f"₹{vwap:,.1f}  {'above' if ltp >= vwap else 'below'}"),
        ("RSI 15m", f"{float(p['rsi14']):.0f}"),
        ("PCR", f"{float(p['pcr']):.2f}"),
        ("Max pain", f"{int(p['max_pain'])}"),
        ("OI support", f"{int(p['major_support'])} PE"),
        ("OI resist.", f"{int(p['major_resistance'])} CE"),
    ])
    pivots = ui.note(f"Pivots S2 {piv['s2']:.0f} · S1 {piv['s1']:.0f} · P {piv['pivot']:.0f} · R1 {piv['r1']:.0f} · R2 {piv['r2']:.0f}")
    cards = []
    trade_plans = [] if (close or bias == "NEUTRAL") else [x for x in plans if "HEDGE" not in x["role"].upper()][:2]
    for i, pl in enumerate(trade_plans, 1):
        cards.append(ui.option_card(
            f"{i} · BUY {ui.short_contract(pl['tradingsymbol'])}", "🟢" if pl["type"] == "CE" else "🔴",
            [ui.plain(pl["role"]).lower(), f"spread {float(pl['spread_pct']):.1f}%", f"OI {int(pl['oi']):,}"],
            float(pl["ltp"]), float(pl["sl"]), float(pl["t1"]), float(pl["t2"]),
            [("1 lot", ui.rupees(float(pl["capital_1lot"]), 0)), ("Loss at stop", ui.rupees(float(pl["risk_1lot"]), 0))]))
    title = f"MCX crude · session close · {bias.lower()}" if close else f"MCX crude · {bias.lower()}"
    head = ui.join(ui.header(icon, title,
                             f"{ui.short_contract(future)} · conviction {p['conviction']}/100"), market, pivots)
    hedge = next((pl for pl in plans if "HEDGE" in pl["role"].upper()), None)
    closing = []
    if close:
        closing.append(ui.note("Session closed: levels for the next session, not a trade signal."))
    elif not trade_plans:
        closing.append(ui.note("No clear side (bull and bear points equal): no trade."))
    if hedge and trade_plans:
        closing.append(ui.note(f"Hedge only if price breaks VWAP: {ui.short_contract(hedge['tradingsymbol'])} "
                               f"@ ₹{float(hedge['ltp']):.1f}, stop ₹{float(hedge['sl']):.1f}."))
    closing.append(ui.footer("signal, not advice"))
    if not cards:
        return ui.join(head, *closing)
    return ui.scan_message(head, cards, closing)


def run_analysis(send_tg: bool = False, save_json: bool = False, close: bool = False) -> Dict[str, Any]:
    now_ist = datetime.now(IST)
    today = now_ist.date()
    today_str = today.strftime("%Y-%m-%d")
    from_str = (today - timedelta(days=7)).strftime("%Y-%m-%d")

    kite = _get_kite()
    mcx_insts = kite.instruments("MCX")

    # 1. Active CRUDEOIL futures and options (expiry >= today)
    crude_futs = []
    crude_opts = []
    for i in mcx_insts:
        if i.get("name") != "CRUDEOIL":
            continue
        exp = _normalize_date(i.get("expiry"))
        if not exp or exp < today:
            continue
        row = dict(i)
        row["_exp"] = exp
        if i.get("instrument_type") == "FUT":
            crude_futs.append(row)
        elif i.get("instrument_type") in ("CE", "PE"):
            crude_opts.append(row)
    if not crude_futs:
        raise RuntimeError("No active MCX CRUDEOIL futures contracts found.")
    if not crude_opts:
        raise RuntimeError("No active MCX CRUDEOIL option contracts found.")
    crude_futs.sort(key=lambda x: x["_exp"])
    nearest_opt_exp = pick_option_expiry([o["_exp"] for o in crude_opts], today)

    # The options' own future drives every level below (ATM, VWAP, EMAs, pivots).
    active_fut = pick_underlying_future(crude_futs, nearest_opt_exp)
    later = [f for f in crude_futs if f["_exp"] > active_fut["_exp"]]
    next_fut = later[0] if later else None
    fut_syms = [f"MCX:{active_fut['tradingsymbol']}"]
    if next_fut:
        fut_syms.append(f"MCX:{next_fut['tradingsymbol']}")
    fut_quotes = kite.quote(fut_syms)

    af_key = f"MCX:{active_fut['tradingsymbol']}"
    af_q = fut_quotes.get(af_key, {})
    af_ltp = float(af_q.get("last_price", 0.0) or 0.0)
    af_ohlc = af_q.get("ohlc", {}) or {}
    af_open = float(af_ohlc.get("open", af_ltp) or af_ltp)
    af_high = float(af_ohlc.get("high", af_ltp) or af_ltp)
    af_low = float(af_ohlc.get("low", af_ltp) or af_ltp)
    af_close = float(af_ohlc.get("close", af_ltp) or af_ltp)
    af_chg_pct = ((af_ltp - af_close) / af_close * 100.0) if af_close > 0 else 0.0
    trade_age = last_trade_age_minutes(af_q, now_ist)
    ltt = af_q.get("last_trade_time")
    session_date_str = (ltt if isinstance(ltt, datetime) else datetime.fromisoformat(str(ltt))).strftime("%Y-%m-%d") \
        if ltt else today_str
    mult = contract_multiplier(active_fut.get("name"))

    # 2. Historical 5m & 15m technicals on active front-month future
    bars_5m = kite.historical_data(active_fut["instrument_token"], from_str, today_str, "5minute")
    bars_15m = kite.historical_data(active_fut["instrument_token"], from_str, today_str, "15minute")
    df_5m = pd.DataFrame(bars_5m)
    df_15m = pd.DataFrame(bars_15m)

    if df_15m.empty:
        raise RuntimeError(f"No 15-minute candles returned for {active_fut['tradingsymbol']}.")

    df_15m["ema9"] = df_15m["close"].ewm(span=9, adjust=False).mean()
    df_15m["ema21"] = df_15m["close"].ewm(span=21, adjust=False).mean()
    df_15m["ema50"] = df_15m["close"].ewm(span=50, adjust=False).mean()

    delta = df_15m["close"].diff()
    gain = delta.where(delta > 0, 0.0).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(14).mean()
    rs = gain / loss.replace(0, pd.NA)
    df_15m["rsi"] = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    current_vwap = session_vwap(af_q, df_5m, session_date_str, af_ltp)

    last_15m = df_15m.iloc[-1]
    ema9 = float(last_15m["ema9"])
    ema21 = float(last_15m["ema21"])
    ema50 = float(last_15m["ema50"])
    rsi14 = float(last_15m["rsi"])

    pivot = (af_high + af_low + af_ltp) / 3.0
    r1 = (2.0 * pivot) - af_low
    s1 = (2.0 * pivot) - af_high
    r2 = pivot + (af_high - af_low)
    s2 = pivot - (af_high - af_low)

    # 3. Nearest option expiry, ATM ±8 strikes around its own future
    exp_opts = [o for o in crude_opts if o["_exp"] == nearest_opt_exp]

    all_strikes = sorted(set(float(o["strike"]) for o in exp_opts))
    atm_strike = min(all_strikes, key=lambda s: abs(s - af_ltp))
    atm_idx = all_strikes.index(atm_strike)
    window_strikes = all_strikes[max(0, atm_idx - 8): min(len(all_strikes), atm_idx + 9)]
    window_set = set(window_strikes)

    window_opts = [o for o in exp_opts if float(o["strike"]) in window_set]
    opt_syms = [f"MCX:{o['tradingsymbol']}" for o in window_opts]
    opt_quotes: Dict[str, Any] = {}
    for i in range(0, len(opt_syms), 50):
        opt_quotes.update(kite.quote(opt_syms[i:i + 50]))

    # 4. Compute OI, PCR, Max Pain & Strike Table on the EXACT same strike set
    ce_oi_map: Dict[float, int] = {}
    pe_oi_map: Dict[float, int] = {}
    opt_lookup: Dict[Tuple[float, str], Dict[str, Any]] = {}

    for o in window_opts:
        st = float(o["strike"])
        ot = o["instrument_type"]
        sym = f"MCX:{o['tradingsymbol']}"
        q = opt_quotes.get(sym, {})
        oi = int(q.get("oi", 0) or 0)
        vol = int(q.get("volume", 0) or 0)
        ltp = float(q.get("last_price", 0.0) or 0.0)
        ohlc = q.get("ohlc", {}) or {}
        pc = float(ohlc.get("close", 0.0) or 0.0)
        chg_pct = ((ltp - pc) / pc * 100.0) if pc > 0 else 0.0
        depth = q.get("depth", {}) or {}
        bid = float(depth["buy"][0].get("price", 0.0)) if depth.get("buy") else 0.0
        ask = float(depth["sell"][0].get("price", 0.0)) if depth.get("sell") else 0.0
        spread_pct = round(((ask - bid) / ltp * 100.0), 2) if (bid > 0 and ask > 0 and ltp > 0) else 0.0

        entry = {
            "tradingsymbol": o["tradingsymbol"],
            "strike": st,
            "type": ot,
            "lot_size": int(o.get("lot_size", 100) or 100),
            "ltp": ltp,
            "chg_pct": round(chg_pct, 2),
            "oi": oi,
            "volume": vol,
            "bid": bid,
            "ask": ask,
            "spread_pct": spread_pct,
        }
        opt_lookup[(st, ot)] = entry
        if ot == "CE":
            ce_oi_map[st] = oi
        else:
            pe_oi_map[st] = oi

    total_ce_oi = sum(ce_oi_map.values())
    total_pe_oi = sum(pe_oi_map.values())
    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 0.0
    max_ce_strike = max(ce_oi_map, key=ce_oi_map.get) if ce_oi_map else atm_strike
    max_pe_strike = max(pe_oi_map, key=pe_oi_map.get) if pe_oi_map else atm_strike
    max_pain = _compute_max_pain(window_strikes, ce_oi_map, pe_oi_map)

    # 5. Algorithmic Direction & Conviction Scoring
    bull_pts = 0
    bear_pts = 0
    if af_ltp > current_vwap:
        bull_pts += 25
    else:
        bear_pts += 25

    if ema9 > ema21:
        bull_pts += 20
    else:
        bear_pts += 20

    if af_ltp > ema50:
        bull_pts += 15
    else:
        bear_pts += 15

    if rsi14 >= 55:
        bull_pts += 15
    elif rsi14 <= 45:
        bear_pts += 15

    if pcr >= 1.15:
        bull_pts += 15
    elif 0 < pcr <= 0.85:
        bear_pts += 15

    if af_ltp >= af_open:
        bull_pts += 10
    else:
        bear_pts += 10

    if bull_pts > bear_pts:
        bias = "BULLISH"
        conviction = min(98, 50 + (bull_pts - bear_pts) // 2 + (bull_pts // 4))
        primary_type = "CE"
    elif bear_pts > bull_pts:
        bias = "BEARISH"
        conviction = min(98, 50 + (bear_pts - bull_pts) // 2 + (bear_pts // 4))
        primary_type = "PE"
    else:
        bias = "NEUTRAL"
        conviction = 55
        primary_type = "CE" if af_ltp >= current_vwap else "PE"

    # 6. Pick Best Strikes: Primary ATM + Safe ITM + Counter-Trend Hedge
    step_below = all_strikes[max(0, atm_idx - 1)]
    step_above = all_strikes[min(len(all_strikes) - 1, atm_idx + 1)]

    primary_opt = opt_lookup.get((atm_strike, primary_type))
    itm_strike = step_below if primary_type == "CE" else step_above
    safe_itm_opt = opt_lookup.get((itm_strike, primary_type))
    hedge_type = "PE" if primary_type == "CE" else "CE"
    hedge_opt = opt_lookup.get((atm_strike, hedge_type))

    def _build_plan(opt: Optional[Dict[str, Any]], label: str, sl_pct: float = 0.18) -> Optional[Dict[str, Any]]:
        if not opt or opt["ltp"] <= 0:
            return None
        ltp = opt["ltp"]
        sl = round(max(0.5, ltp * (1.0 - sl_pct)), 1)
        t1 = round(ltp * 1.25, 1)
        t2 = round(ltp * 1.50, 1)
        lot = opt["lot_size"] * mult          # barrels per order lot (Kite lot_size is 1 on MCX)
        return {
            "role": label,
            "tradingsymbol": opt["tradingsymbol"],
            "strike": opt["strike"],
            "type": opt["type"],
            "ltp": ltp,
            "sl": sl,
            "t1": t1,
            "t2": t2,
            "lot_size": opt["lot_size"],
            "barrels_per_lot": lot,
            "capital_1lot": round(ltp * lot, 2),
            "risk_1lot": round((ltp - sl) * lot, 2),
            "bid": opt["bid"],
            "ask": opt["ask"],
            "spread_pct": opt["spread_pct"],
            "oi": opt["oi"],
            "volume": opt["volume"],
        }

    plans = [
        p for p in [
            _build_plan(primary_opt, f"PRIMARY ATM ({bias})", sl_pct=0.18),
            _build_plan(safe_itm_opt, f"HIGH-DELTA ITM ({bias})", sl_pct=0.14),
            _build_plan(hedge_opt, "REVERSAL HEDGE (ONLY ON VWAP BREAK)", sl_pct=0.18),
        ] if p is not None
    ]

    # Console Report
    print("=" * 88)
    print(f"🛢️  MCX CRUDE OIL MASTER ANALYZER | {now_ist.strftime('%d-%b-%Y %I:%M %p IST')}")
    print("=" * 88)
    print(f"Active Future: {active_fut['tradingsymbol']} (Exp {active_fut['_exp']}) | LTP: ₹{af_ltp:,.1f} ({af_chg_pct:+.2f}%)")
    if next_fut:
        nf_ltp = float(fut_quotes.get(f"MCX:{next_fut['tradingsymbol']}", {}).get("last_price", 0.0) or 0.0)
        print(f"Next Future:   {next_fut['tradingsymbol']} (Exp {next_fut['_exp']}) | LTP: ₹{nf_ltp:,.1f}")
    print(f"Bias:          {bias} (Conviction: {conviction}/100 | Bull {bull_pts} vs Bear {bear_pts})")
    print("-" * 88)
    print(f"• Today VWAP:     ₹{current_vwap:,.1f} (Spot {'ABOVE' if af_ltp >= current_vwap else 'BELOW'} by {abs(af_ltp - current_vwap):.1f} pts)")
    print(f"• 15m EMAs:       EMA9 ₹{ema9:,.1f} | EMA21 ₹{ema21:,.1f} | EMA50 ₹{ema50:,.1f}")
    print(f"• 15m RSI (14):   {rsi14:.1f}")
    print(f"• Day Range:      Low ₹{af_low:,.1f} — High ₹{af_high:,.1f} ({af_high - af_low:.0f} pts)")
    print(f"• Classic Pivots: S2 {s2:.0f} | S1 {s1:.0f} | Pivot {pivot:.0f} | R1 {r1:.0f} | R2 {r2:.0f}")
    print("-" * 88)
    print(f"OPTIONS CHAIN METRICS (Expiry: {nearest_opt_exp} | ATM: {int(atm_strike)})")
    print(f"• Call OI: {total_ce_oi:,} | Put OI: {total_pe_oi:,} | PCR: {pcr:.2f} | Max Pain: {int(max_pain)}")
    print(f"• Major Resistance: {int(max_ce_strike)} CE ({ce_oi_map.get(max_ce_strike, 0):,}) | Major Support: {int(max_pe_strike)} PE ({pe_oi_map.get(max_pe_strike, 0):,})")
    print("=" * 88)
    print("\n🎯 TOP ACTIONABLE STRIKES:")
    for idx, p in enumerate(plans, 1):
        print(
            f"  {idx}. [{p['role']}] {p['tradingsymbol']} | LTP: ₹{p['ltp']:.1f} "
            f"| SL: ₹{p['sl']:.1f} | T1: ₹{p['t1']:.1f} | T2: ₹{p['t2']:.1f}"
        )
        print(
            f"     1-Lot Capital: ₹{p['capital_1lot']:,.0f} | Risk: ₹{p['risk_1lot']:,.0f} "
            f"| Spread: {p['spread_pct']:.2f}% | Vol: {p['volume']:,} | OI: {p['oi']:,}"
        )

    summary_payload = {
        "timestamp_ist": now_ist.isoformat(),
        "mode": "close" if close else "signal",
        "session_date": session_date_str,
        "last_trade_age_min": round(trade_age, 1) if trade_age is not None else None,
        "active_future": active_fut["tradingsymbol"],
        "future_ltp": af_ltp,
        "future_change_pct": round(af_chg_pct, 2),
        "vwap": round(current_vwap, 2),
        "ema9": round(ema9, 2),
        "ema21": round(ema21, 2),
        "ema50": round(ema50, 2),
        "rsi14": round(rsi14, 2),
        "pivots": {"s2": round(s2, 1), "s1": round(s1, 1), "pivot": round(pivot, 1), "r1": round(r1, 1), "r2": round(r2, 1)},
        "option_expiry": str(nearest_opt_exp),
        "atm_strike": atm_strike,
        "pcr": pcr,
        "max_pain": max_pain,
        "major_resistance": max_ce_strike,
        "major_support": max_pe_strike,
        "bias": bias,
        "conviction": conviction,
        "recommended_strikes": plans,
    }

    stale = trade_age is None or trade_age > (90 if close else STALE_QUOTE_MINUTES)
    if send_tg and stale:
        age = "unknown" if trade_age is None else f"{trade_age:.0f} min"
        print(f"⏸️ Telegram skipped: last {active_fut['tradingsymbol']} trade {age} ago (market closed or MCX holiday).")
    elif send_tg and plans:
        tg_msg = render_crude_signal(summary_payload, active_fut["tradingsymbol"], af_chg_pct, plans, close=close)
        _send_telegram(tg_msg)

    if save_json:
        log_dir = ROOT / "logs"
        log_dir.mkdir(exist_ok=True)
        out_path = log_dir / f"crude_master_{now_ist.strftime('%Y%m%d_%H%M%S')}.json"
        out_path.write_text(json.dumps(summary_payload, indent=2, default=str), encoding="utf-8")
        print(f"\n✅ Saved JSON audit log: {out_path}")

    return summary_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="MCX Crude Oil Master Technical & Options Analyzer")
    parser.add_argument("--telegram", action="store_true", help="Dispatch top strike summary to Telegram")
    parser.add_argument("--save-json", action="store_true", help="Save analysis output to logs/")
    parser.add_argument("--close", action="store_true", help="Session-close summary: levels only, no buy cards")
    args = parser.parse_args()
    run_analysis(send_tg=args.telegram, save_json=args.save_json, close=args.close)


if __name__ == "__main__":
    main()
