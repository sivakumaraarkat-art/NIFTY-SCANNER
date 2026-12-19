"""
nifty_hero_zero_expiry_scanner.py
═════════════════════════════════════════════════════════════════
Dedicated NIFTY Expiry Hero-Zero Options Scanner (Stage 10 V14.7 Alert Format)
  • Target Days: Tuesday/Thursday (NIFTY Weekly F&O Expiry Day).
  • Execution Window: Dispatches at 03:05 PM - 03:10 PM IST (Peak Gamma Surge Window — 3:05 PM to 3:25 PM!)
  • Hero-Zero Filtering: High-conviction Quality CE & PE options (₹10 - ₹40) filtered by technical momentum, high Open Interest & volume surge (2x to 5x+ payoff).
  • Dedicated Telegram Bot: @Nifty_stage10_paper_bot
"""

from __future__ import annotations

import sys
import io
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding='utf-8')
            sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

import os
import json
import time
import argparse
import requests
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional, Union
from html import escape as html_escape
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

DIVIDER = "──────────────────────"

HERO_ZERO_BOT_TOKEN = os.getenv("HERO_ZERO_TELEGRAM_BOT_TOKEN", "")
HERO_ZERO_CHAT_ID = os.getenv("HERO_ZERO_TELEGRAM_CHAT_ID", "")


def tg_code(val: Any) -> str:
    if val is None or val == "":
        return "N/A"
    return f"<code>{html_escape(str(val))}</code>"


def tg_money(val: Any) -> str:
    if val is None or val == "":
        return "N/A"
    try:
        return f"₹{float(val):,.2f}"
    except (TypeError, ValueError):
        return str(val)


def tg_points(val: Any, signed: bool = False) -> str:
    if val is None or val == "":
        return "N/A"
    try:
        num = float(val)
        return f"{num:+.2f} pts" if signed else f"{num:.2f} pts"
    except (TypeError, ValueError):
        return str(val)


def _send_hero_zero_tg(text: str) -> bool:
    """Send alert specifically via @Nifty_stage10_paper_bot with V14.7 retry logic."""
    token = HERO_ZERO_BOT_TOKEN
    chat = HERO_ZERO_CHAT_ID
    if not token or not chat:
        print("⚠️ Hero-Zero Telegram credentials missing.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    for attempt in range(1, 4):
        try:
            r = requests.post(url, json=payload, timeout=10)
            r.raise_for_status()
            res = r.json()
            if isinstance(res, dict) and res.get("ok"):
                print(f"✅ Alert delivered via @Nifty_stage10_paper_bot")
                return True
        except Exception as e:
            if attempt < 3:
                time.sleep(1.0)
                continue
            print(f"❌ [Telegram @Nifty_stage10_paper_bot] Error: {e}")
            return False
    return False


try:
    from src.scanners.options_data_provider import get_kite_client, get_nfo_instruments, calculate_greeks, implied_volatility
except ImportError:
    def get_kite_client():
        return None
    def get_nfo_instruments(kite):
        return []
    def calculate_greeks(spot, strike, t_days, r, iv, opt_type):
        return 0.38, -35.0, 1.2
    def implied_volatility(price, spot, strike, t_days):
        return 18.5


def _normalize_expiry(exp_val: Any) -> Optional[datetime.date]:
    """Normalize expiry value to date object."""
    if isinstance(exp_val, datetime):
        return exp_val.date()
    if isinstance(exp_val, date):
        return exp_val
    if isinstance(exp_val, str) and exp_val:
        try:
            return datetime.strptime(exp_val[:10], "%Y-%m-%d").date()
        except Exception:
            return None
    return None


def get_default_time_slot_label() -> str:
    """Dynamically determine session label based on execution time (supports 2:00 PM to 3:30 PM)."""
    now = datetime.now()
    curr_hour = now.hour
    curr_minute = now.minute
    if curr_hour == 14 and curr_minute < 30:
        return "02:00 PM Early Afternoon Gamma Setup"
    elif curr_hour == 14:
        return "02:30 PM Mid Afternoon Acceleration"
    elif curr_hour == 15 and curr_minute < 10:
        return "03:00 PM - 03:05 PM Peak Volatility Window"
    elif curr_hour == 15 and curr_minute <= 25:
        return "03:10 PM Peak Gamma Expiry Surge"
    else:
        return f"{now.strftime('%I:%M %p')} Gamma Expiry Window"


def load_nse_holidays() -> set[date]:
    """Load official NSE trading holidays from trader-in/holidays.json."""
    holidays = set()
    h_path = ROOT / "trader-in" / "holidays.json"
    if h_path.exists():
        try:
            data = json.loads(h_path.read_text(encoding="utf-8"))
            for item in data.get("CM", []):
                td = item.get("tradingDate")
                if td:
                    holidays.add(datetime.strptime(td, "%d-%b-%Y").date())
        except Exception:
            pass
    # Built-in fallback
    if not holidays:
        holidays = {
            date(2026, 1, 26), date(2026, 3, 3), date(2026, 3, 31),
            date(2026, 4, 14), date(2026, 5, 1), date(2026, 10, 20),
            date(2026, 11, 10), date(2026, 11, 24), date(2026, 12, 25)
        }
    return holidays


def is_nifty_expiry_day(check_dt: Optional[datetime] = None, target_weekday: int = 1) -> bool:
    """
    Check if today is NIFTY Expiry Day.
    • Standard rule: Tuesday (weekday == 1).
    • Holiday Shift Rule: If Tuesday is an NSE Holiday, weekly expiry automatically shifts to Monday (weekday == 0)!
    """
    if check_dt is None:
        check_dt = datetime.now()
    today_d = check_dt.date()
    weekday = check_dt.weekday()

    holidays = load_nse_holidays()

    # 1. If today is an NSE holiday, market is closed
    if today_d in holidays:
        return False

    # 2. Case A: Standard Tuesday Expiry
    if weekday == 1:
        return True

    # 3. Case B: Tuesday Holiday -> Shift to Monday!
    if weekday == 0:
        tomorrow_d = today_d + timedelta(days=1)
        if tomorrow_d in holidays:
            print(f"🔔 NIFTY EXPIRY SHIFT DETECTED: Tomorrow ({tomorrow_d.strftime('%d-%b-%Y')}) is an NSE Holiday!")
            print(f"   -> Weekly NIFTY Expiry has shifted to TODAY ({today_d.strftime('%A, %d-%b-%Y')})!")
            return True

    return False


def resolve_nifty_hero_zero_candidates(kite: Optional[Any], account_size: float = 500000.0, single_best: bool = True, lots: Optional[int] = None, verbose: bool = False, include_fallback_status: bool = False) -> Union[List[Dict[str, Any]], tuple[List[Dict[str, Any]], bool]]:
    """Resolve NIFTY Hero-Zero options, returning candidates by default.

    Set ``include_fallback_status`` for the internal ``(candidates, is_fallback)``
    result. Synthetic fallback candidates are marked non-tradable and are not
    intended as live option recommendations.
    """
    spot_price = 22700.0
    day_open = 22700.0
    is_fallback = False
    if kite is not None:
        try:
            quote = kite.quote(["NSE:NIFTY 50"])
            if "NSE:NIFTY 50" in quote:
                q = quote["NSE:NIFTY 50"]
                spot_price = float(q.get("last_price", 22700.0))
                day_open = float(q.get("ohlc", {}).get("open", spot_price))
        except Exception as e:
            print(f"⚠️ [KiteConnect] Could not fetch NSE:NIFTY 50 spot price: {e}")

    spot_change = spot_price - day_open
    instruments = get_nfo_instruments(kite)
    today = datetime.now().date()
    now_dt = datetime.now()

    # Dynamic target premium and window based on time of day:
    # 2:00 PM - 2:59 PM: slightly higher premium window (₹12 - ₹55, target ~₹25, 2 Lots)
    # 3:00 PM - 3:30 PM: peak gamma surge window (₹10 - ₹42, target ~₹20, 4 Lots)
    if now_dt.hour == 14:
        min_prem = 12.0
        max_prem = 55.0
        target_prem = 25.0
        default_lots = 2
    else:
        min_prem = 10.0
        max_prem = 42.0
        target_prem = 20.0
        default_lots = 4

    selected_lots = lots if (lots is not None and lots > 0) else default_lots

    # Find today's or nearest upcoming expiry Nifty options
    nifty_options = []
    for inst in instruments:
        if inst.get("name") == "NIFTY" and inst.get("instrument_type") in {"CE", "PE"}:
            exp = _normalize_expiry(inst.get("expiry"))
            if exp and exp >= today:
                inst_copy = dict(inst)
                inst_copy["expiry"] = exp
                nifty_options.append(inst_copy)

    candidates = []

    if kite is not None and nifty_options:
        earliest_expiry = min(o["expiry"] for o in nifty_options)
        expiry_opts = [o for o in nifty_options if o["expiry"] == earliest_expiry]

        tokens = [f"NFO:{o['tradingsymbol']}" for o in expiry_opts]
        quotes = {}
        for i in range(0, len(tokens), 50):
            chunk = tokens[i:i+50]
            try:
                q = kite.quote(chunk)
                if q:
                    quotes.update(q)
            except Exception:
                pass

        qualified_ce = []
        qualified_pe = []
        spot_change = spot_price - day_open

        for opt in expiry_opts:
            t_sym = f"NFO:{opt['tradingsymbol']}"
            q_data = quotes.get(t_sym, {})
            ltp = float(q_data.get("last_price", 0.0))
            oi = int(q_data.get("oi", 0))
            vol = int(q_data.get("volume", 0))
            depth = q_data.get("depth", {})
            bid = depth.get("buy", [{}])[0].get("price", 0) if depth.get("buy") else 0
            ask = depth.get("sell", [{}])[0].get("price", 0) if depth.get("sell") else 0

            # Quality criteria: premium in sweet spot & active market
            if min_prem <= ltp <= max_prem:
                if vol <= 0 and ltp > 0:
                    continue
                # ── LIQUIDITY GUARD: Reject illiquid NIFTY contracts ──
                MIN_OI = 100_000
                MIN_VOL = 500_000
                if vol < MIN_VOL or oi < MIN_OI:
                    if verbose:
                        print(f"   ⚠️ Reject {opt['tradingsymbol']}: vol={vol:,} oi={oi:,} below min (vol>={MIN_VOL:,}, oi>={MIN_OI:,})")
                    continue

                opt_data = dict(opt)
                opt_data["ltp"] = ltp
                opt_data["oi"] = oi
                opt_data["vol"] = vol
                opt_data["bid"] = bid
                opt_data["ask"] = ask
                opt_data["spot_price"] = spot_price

                # Multi-tier Volume & Liquidity scoring
                prem_dist = abs(ltp - target_prem)
                score = 80
                if prem_dist <= 6.0:
                    score += 5

                # Volume scoring
                if vol >= 10000000:
                    score += 10
                elif vol >= 2000000:
                    score += 7
                elif vol >= 500000:
                    score += 4

                # Open interest scoring
                if oi >= 5000000:
                    score += 10
                elif oi >= 2000000:
                    score += 6
                elif oi >= 500000:
                    score += 3

                # Bid/Ask spread check
                if ask > 0 and bid > 0:
                    spread = ask - bid
                    if spread <= 0.50:
                        score += 3
                    elif spread > 1.50:
                        score -= 5

                # Trend alignment
                if opt["instrument_type"] == "CE":
                    if spot_change > 0:
                        score += 4
                    opt_data["quality_score"] = max(50, min(99, score))
                    qualified_ce.append(opt_data)
                else:
                    if spot_change < 0:
                        score += 4
                    opt_data["quality_score"] = max(50, min(99, score))
                    qualified_pe.append(opt_data)

        # Pick best CE based on quality score, volume, OI, and premium target
        if qualified_ce:
            qualified_ce.sort(key=lambda x: (-x["quality_score"], -x["vol"], -x["oi"], abs(x["ltp"] - target_prem)))
            best_ce = qualified_ce[0]
            ltp = best_ce["ltp"]
            lot_sz = int(best_ce.get("lot_size", 65))
            lots = selected_lots
            tot_qty = lots * lot_sz
            capital = round(ltp * tot_qty, 2)

            t1 = round(ltp * 2.0, 2)
            t2 = round(ltp * 4.0, 2)
            sl = round(ltp * 0.50, 2)
            risk = round((ltp - sl) * tot_qty, 2)

            chg_sign = "+" if spot_change >= 0 else ""
            sent_str = f"BULLISH EXPIRY GAMMA SURGE ({chg_sign}{spot_change:,.0f} pts) 🚀" if spot_change >= 0 else "BULLISH COUNTER-TREND PULLBACK 🚀"

            candidates.append({
                "symbol": "NIFTY",
                "option_symbol": best_ce["tradingsymbol"],
                "strike": float(best_ce["strike"]),
                "option_type": "CE",
                "spot_price": spot_price,
                "ltp": ltp,
                "entry_price": ltp,
                "lot_size": lot_sz,
                "recommended_qty": lots,
                "total_shares": tot_qty,
                "capital_needed": capital,
                "max_risk": risk,
                "t1": t1,
                "t2": t2,
                "sl": sl,
                "powerful_sl": sl,
                "sl_risk": ltp - sl,
                "potential_profit_t1": (t1 - ltp) * tot_qty,
                "potential_profit_t2": (t2 - ltp) * tot_qty,
                "score": best_ce["quality_score"],
                "sentiment_catalyst": sent_str,
                "delta": 0.35,
                "theta": -25.0,
                "iv": 19.2,
                "oi": best_ce.get("oi", 0),
                "volume": best_ce.get("vol", 0),
            })

        # Pick best PE based on quality score, volume, OI, and premium target
        if qualified_pe:
            qualified_pe.sort(key=lambda x: (-x["quality_score"], -x["vol"], -x["oi"], abs(x["ltp"] - target_prem)))
            best_pe = qualified_pe[0]
            ltp = best_pe["ltp"]
            lot_sz = int(best_pe.get("lot_size", 65))
            lots = selected_lots
            tot_qty = lots * lot_sz
            capital = round(ltp * tot_qty, 2)

            t1 = round(ltp * 2.0, 2)
            t2 = round(ltp * 4.0, 2)
            sl = round(ltp * 0.50, 2)
            risk = round((ltp - sl) * tot_qty, 2)

            chg_sign = "+" if spot_change >= 0 else ""
            sent_str = f"BEARISH EXPIRY GAMMA FLUSH ({chg_sign}{spot_change:,.0f} pts) 📉" if spot_change < 0 else "BEARISH HIGH-LEVEL RESISTANCE REVERSAL 📉"

            candidates.append({
                "symbol": "NIFTY",
                "option_symbol": best_pe["tradingsymbol"],
                "strike": float(best_pe["strike"]),
                "option_type": "PE",
                "spot_price": spot_price,
                "ltp": ltp,
                "entry_price": ltp,
                "lot_size": lot_sz,
                "recommended_qty": lots,
                "total_shares": tot_qty,
                "capital_needed": capital,
                "max_risk": risk,
                "t1": t1,
                "t2": t2,
                "sl": sl,
                "powerful_sl": sl,
                "sl_risk": ltp - sl,
                "potential_profit_t1": (t1 - ltp) * tot_qty,
                "potential_profit_t2": (t2 - ltp) * tot_qty,
                "score": best_pe["quality_score"],
                "sentiment_catalyst": sent_str,
                "delta": -0.35,
                "theta": -25.0,
                "iv": 19.2,
                "oi": best_pe.get("oi", 0),
                "volume": best_pe.get("vol", 0),
            })

    # Offline / Test Fallback
    if not candidates:
        is_fallback = True
        atm_strike = round(spot_price / 50.0) * 50.0
        otm_ce_strike = atm_strike + 100.0
        otm_pe_strike = atm_strike - 100.0
        exp_code = today.strftime("%y%m%d")
        for sym_name, st, o_type, sent in [
            (f"NIFTY{exp_code}{int(otm_ce_strike)}CE", otm_ce_strike, "CE", "BULLISH BREAKOUT 🚀"),
            (f"NIFTY{exp_code}{int(otm_pe_strike)}PE", otm_pe_strike, "PE", "BEARISH REVERSAL 📉")
        ]:
            ltp = 18.0 if o_type == "CE" else 16.0
            lot_sz = 65
            lots = selected_lots
            tot_qty = lots * lot_sz
            t1 = round(ltp * 2.0, 2)
            t2 = round(ltp * 4.0, 2)
            sl = round(ltp * 0.50, 2)
            candidates.append({
                "symbol": "NIFTY",
                "option_symbol": sym_name,
                "strike": st,
                "option_type": o_type,
                "spot_price": spot_price,
                "ltp": ltp,
                "entry_price": ltp,
                "lot_size": lot_sz,
                "recommended_qty": lots,
                "total_shares": tot_qty,
                "capital_needed": ltp * tot_qty,
                "max_risk": (ltp - sl) * tot_qty,
                "t1": t1,
                "t2": t2,
                "sl": sl,
                "powerful_sl": sl,
                "sl_risk": ltp - sl,
                "potential_profit_t1": (t1 - ltp) * tot_qty,
                "potential_profit_t2": (t2 - ltp) * tot_qty,
                "score": 85 if o_type == "CE" else 80,
                "sentiment_catalyst": sent,
                "delta": 0.35 if o_type == "CE" else -0.35,
                "theta": -25.0,
                "iv": 19.2,
                "oi": 0,
                "volume": 0,
                "is_fallback": True,
                "is_tradable": False,
            })

    if single_best and len(candidates) >= 2:
        cand_ce = next((c for c in candidates if c["option_type"] == "CE"), None)
        cand_pe = next((c for c in candidates if c["option_type"] == "PE"), None)
        if cand_ce and cand_pe:
            ce_score = cand_ce["score"] + (5 if spot_change > 0 else 0)
            pe_score = cand_pe["score"] + (5 if spot_change < 0 else 0)
            if ce_score > pe_score:
                candidates = [cand_ce]
            elif pe_score > ce_score:
                candidates = [cand_pe]
            else:
                if spot_change > 0:
                    candidates = [cand_ce]
                elif spot_change < 0:
                    candidates = [cand_pe]
                elif cand_ce.get("volume", 0) >= cand_pe.get("volume", 0):
                    candidates = [cand_ce]
                else:
                    candidates = [cand_pe]

    selected = candidates[:1] if single_best else candidates[:2]
    for candidate in selected:
        candidate["is_fallback"] = is_fallback
        candidate["is_tradable"] = not is_fallback
    if include_fallback_status:
        return selected, is_fallback
    return selected


def send_nifty_hero_zero_telegram_alert(candidates: List[Dict[str, Any]], time_label: str = "03:05 PM - 03:10 PM Peak Gamma Window"):
    """Format and dispatch NIFTY Hero-Zero alert card using V14.7 TelegramGUI format."""
    if not candidates:
        print("⚠️ No NIFTY Hero-Zero candidates qualified for dispatch.")
        return

    today_str = f"{datetime.now().strftime('%d-%b-%Y')}"
    is_synthetic = any(c.get("is_tradable") is False or c.get("is_fallback") is True for c in candidates)
    header_note = (
        "SYNTHETIC TEST DATA — NOT TRADABLE"
        if is_synthetic
        else "Candidate scan output; setup matches are not trade recommendations."
    )
    hdr = (
        f"🔥 <b>STAGE 10 — NIFTY HERO-ZERO EXPIRY</b> 🔥\n"
        f"{DIVIDER}\n"
        f"📅 <b>Expiry:</b>  {tg_code(today_str)}\n"
        f"🕒 <b>Session:</b> {tg_code(time_label + ' IST')}\n"
        f"⚡ <b>Payoff:</b>  {tg_code('Asymmetric 2x - 5x Payoff')}\n"
        f"🤖 <b>Bot:</b>     {tg_code('@Nifty_stage10_paper_bot')}\n"
        f"{DIVIDER}\n"
        f"<i>{html_escape(header_note)}</i>"
    )
    _send_hero_zero_tg(hdr)
    time.sleep(0.3)

    for i, c in enumerate(candidates, 1):
        opt_type = c["option_type"]
        icon = "🏛️ 🟢" if opt_type == "CE" else "🏛️ 🔴"
        strike = c["strike"]
        spot = c["spot_price"]
        entry = c["ltp"]
        t1 = c["t1"]
        t2 = c["t2"]
        sl = c["sl"]
        score = c["score"]
        lots = c["recommended_qty"]
        lot_sz = c["lot_size"]
        tot_qty = c["total_shares"]
        capital = c["capital_needed"]
        max_risk = c["max_risk"]
        sl_pts = entry - sl
        t1_pts = t1 - entry
        t2_pts = t2 - entry
        oi_str = f"{c.get('oi', 0):,}" if c.get('oi') else "N/A"
        vol_str = f"{c.get('volume', 0):,}" if c.get('volume') else "N/A"

        candidate_title = "SYNTHETIC TEST DATA — NOT TRADABLE" if c.get("is_tradable") is False else "SCAN MATCH — NOT A RECOMMENDATION"
        lines = [
            f"{icon} <b>#{i} NIFTY {int(strike)} {opt_type} ({candidate_title})</b>",
            f"{DIVIDER}",
            f"⭐ <b>Quality Score:</b> {tg_code(f'{score}/100')}",
            f"🚀 <b>Catalyst:</b>      {tg_code(c['sentiment_catalyst'])}",
            f"📈 <b>Volume:</b>        {tg_code(vol_str)}",
            f"📊 <b>Open Interest:</b> {tg_code(oi_str)}",
            "",
            "💰 <b>ILLUSTRATIVE LEVELS — NOT A TRADE INSTRUCTION</b>",
            f"├─ 📊 <b>Spot Price:</b>  {tg_code(tg_money(spot))} (ATM {int(strike)})",
            f"├─ 🟢 <b>Observed Premium:</b> {tg_code(tg_money(entry))}",
            f"├─ 🛑 <b>Illustrative SL:</b> {tg_code(tg_money(sl))}",
            f"├─ 🥇 <b>Illustrative T1:</b> {tg_code(tg_money(t1))}",
            f"└─ 🚀 <b>Illustrative T2:</b> {tg_code(tg_money(t2))}",
            "",
            "📦 <b>POSITION SIZING & RISK</b>",
            f"├─ 🏷️ <b>Lots:</b>        {tg_code(f'{lots} lots ({lot_sz}/lot = {tot_qty} qty)')}",
            f"├─ 💵 <b>Capital:</b>     {tg_code(tg_money(capital))}",
            f"└─ 🛡️ <b>Max Risk:</b>    {tg_code(tg_money(max_risk))}",
            f"{DIVIDER}",
            "⚠️ <i>Educational scan output only; verify the live contract, liquidity, and risk independently.</i>",
        ]

        _send_hero_zero_tg("\n".join(lines))
        time.sleep(0.3)


def deploy_automated_nifty_gtt(kite: Any, candidate: Dict[str, Any]) -> Optional[int]:
    """Automatically places an active GTT order on Zerodha Kite when a NIFTY Hero-Zero strike is selected."""
    if not kite:
        return None
    tradingsymbol = candidate.get("option_symbol")
    if not tradingsymbol or candidate.get("is_tradable") is False or candidate.get("is_fallback") is True:
        print("⚠️ Refusing NIFTY GTT: candidate is synthetic or marked non-tradable.")
        return None

    exchange = "NFO"
    # Kite GTT accepts CNC/NRML, not MIS. Options GTTs require NRML.
    product = "NRML"
    qty = int(candidate.get("total_shares", 75))
    ltp = float(candidate.get("ltp", 15.0))

    min_buffer = max(0.50, round(ltp * 0.05, 1))
    trigger_price = round(ltp + min_buffer, 1)
    # Marketable Limit Buffer: prevents 'Triggered but Unfilled' during fast gamma spikes
    slippage_buffer = max(1.50, round(trigger_price * 0.08, 1))
    limit_price = round(trigger_price + slippage_buffer, 1)

    print(f"🚀 Placing automated Zerodha GTT for {tradingsymbol} @ Trigger ₹{trigger_price:.1f} | Limit ₹{limit_price:.1f} (Qty: {qty})...")

    try:
        existing_gtts = kite.get_gtts()
    except Exception as e:
        print(f"⚠️ Refusing NIFTY GTT because existing triggers could not be checked: {e}")
        return None
    for g in existing_gtts:
        cond = g.get("condition", {}) or {}
        if cond.get("tradingsymbol") == tradingsymbol and g.get("status") in ["active", "triggered"]:
            print(f"⚠️ Refusing duplicate NIFTY GTT; an active trigger already exists for {tradingsymbol}.")
            return None

    buy_orders = [
        {
            "transaction_type": kite.TRANSACTION_TYPE_BUY,
            "quantity": qty,
            "order_type": kite.ORDER_TYPE_LIMIT,
            "product": product,
            "price": limit_price
        }
    ]

    try:
        resp = kite.place_gtt(
            trigger_type=kite.GTT_TYPE_SINGLE,
            tradingsymbol=tradingsymbol,
            exchange=exchange,
            trigger_values=[trigger_price],
            last_price=ltp,
            orders=buy_orders
        )
        gtt_id = resp.get("trigger_id")
        print(f"✅ AUTOMATED NIFTY GTT DEPLOYED SUCCESSFULLY! Trigger ID: #{gtt_id} for {tradingsymbol}")

        rec_lots = candidate.get("recommended_qty", 1)
        qty_label = f"{qty} shares ({rec_lots} Lots)"

        gtt_msg = (
            f"⚡ <b>AUTOMATED ZERODHA GTT DEPLOYED</b> ⚡\n"
            f"{DIVIDER}\n"
            f"🟢 <b>Status:</b>   {tg_code('ACTIVE ON ZERODHA')}\n"
            f"🆔 <b>GTT ID:</b>   {tg_code(gtt_id)}\n"
            f"🏛️ <b>Contract:</b> {tg_code(tradingsymbol)}\n"
            f"🎯 <b>Trigger:</b>  {tg_code(tg_money(trigger_price))} (Breakout entry)\n"
            f"💵 <b>Limit:</b>    {tg_code(tg_money(limit_price))}\n"
            f"📦 <b>Quantity:</b> {tg_code(qty_label)}\n"
            f"💰 <b>Max Risk:</b> {tg_code(tg_money(qty * limit_price))}\n"
            f"{DIVIDER}\n"
            f"<i>Order is live on Zerodha exchange servers; will trigger automatically!</i>"
        )
        _send_hero_zero_tg(gtt_msg)
        return gtt_id
    except Exception as e:
        print(f"❌ Automated NIFTY GTT Deployment Failed: {e}")
        _send_hero_zero_tg(f"⚠️ <b>Automated NIFTY GTT Failed:</b> {html_escape(str(e))}")
        return None


def should_deploy_gtt(args: argparse.Namespace) -> bool:
    """
    Automated Zerodha GTT runs ONLY at 14:30 (02:30 PM) and 14:55 (02:55 PM) IST.
    All other scan timings (14:00, 15:00, 15:10, etc.) are strictly Telegram alerts only.
    """
    if args.no_gtt:
        return False
    if args.auto_gtt:
        return True

    now = datetime.now()
    hour = now.hour
    minute = now.minute

    # Slot 1: 14:30 IST Window (14:25 - 14:35)
    if hour == 14 and 25 <= minute <= 35:
        return True

    # Slot 2: 14:55 IST Window (14:50 - 15:00)
    if hour == 14 and 50 <= minute <= 59:
        return True

    return False


def main():
    parser = argparse.ArgumentParser(description="Dedicated NIFTY Hero-Zero Expiry Scanner")
    parser.add_argument("--time-slot", nargs="*", default=None, help="Execution time label")
    parser.add_argument("--force", action="store_true", help="Bypass Tuesday expiry check for manual execution/test")
    parser.add_argument("--ignore-holiday", action="store_true", help="Bypass holiday check")
    parser.add_argument("--expiry-day", type=str, default="Tuesday", choices=["Tuesday", "Thursday"], help="NIFTY expiry day")
    parser.add_argument("--both", action="store_true", help="Send both CE and PE (strangle) instead of single best candidate")
    parser.add_argument("--dry-run", action="store_true", help="Print candidates locally without dispatching to Telegram")
    parser.add_argument("--auto-gtt", action="store_true", help="Force GTT placement regardless of time window (default: 14:30 and 14:55 only)")
    parser.add_argument("--no-gtt", action="store_true", help="Disable automatic Zerodha GTT placement")
    parser.add_argument("--lots", type=int, default=None, help="Number of lots (default: 2 lots at 14:30, 2 lots at 14:55; 4 lots after 15:00)")
    parser.add_argument("--verbose", action="store_true", help="Print verbose filter diagnostics")
    args = parser.parse_args()

    if args.time_slot:
        time_slot_label = " ".join(args.time_slot) if isinstance(args.time_slot, list) else str(args.time_slot)
    else:
        time_slot_label = get_default_time_slot_label()

    target_weekday = 1 if args.expiry_day.capitalize() == "Tuesday" else 3

    if not args.force and not args.ignore_holiday and not is_nifty_expiry_day(target_weekday=target_weekday):
        print(f"⚠️ HALT: NIFTY Hero-Zero Scanner only runs on {args.expiry_day}s (NIFTY Expiry Day).")
        print("   Use --force to run off-schedule.")
        return

    print("==================================================================================")
    print(f"🔥 STAGE 10 V14.7 — NIFTY HERO-ZERO EXPIRY SCANNER ({args.expiry_day.upper()} EXPIRY)")
    print("🤖 TELEGRAM BOT: @Nifty_stage10_paper_bot")
    print("==================================================================================")

    kite = get_kite_client()
    candidates, is_fallback = resolve_nifty_hero_zero_candidates(
        kite,
        single_best=not args.both,
        lots=args.lots,
        verbose=args.verbose,
        include_fallback_status=True,
    )

    if not candidates:
        print("⚠️ No qualified NIFTY Hero-Zero setups found.")
        return

    gtt_id = None
    gtt_deployed = False

    if args.dry_run:
        print("\n=== [DRY RUN PREVIEW - NIFTY HERO ZERO] ===")
        for i, c in enumerate(candidates, 1):
            marker = " [SYNTHETIC — NOT TRADABLE]" if c.get("is_tradable") is False else ""
            print(f"#{i} {c['symbol']} {int(c['strike'])} {c['option_type']}{marker} | Sym: {c['option_symbol']} | Entry: {c['entry_price']} | SL: {c['sl']} | T1: {c['t1']} | T2: {c['t2']} | Catalyst: {c['sentiment_catalyst']}")
    elif is_fallback:
        print("⚠️ Synthetic fallback data only: Telegram alert and GTT suppressed; no tradable contract was resolved.")
    else:
        print(f"\nDispatches Top {len(candidates)} NIFTY scan matches to @Nifty_stage10_paper_bot...")
        send_nifty_hero_zero_telegram_alert(candidates, time_label=time_slot_label)

        # AUTOMATED GTT DEPLOYMENT: Runs ONLY at configured expiry slots.
        if should_deploy_gtt(args) and candidates:
            primary_candidate = candidates[0]
            gtt_id = deploy_automated_nifty_gtt(kite, primary_candidate)
            gtt_deployed = gtt_id is not None
        else:
            print("ℹ️ Automated GTT: SKIPPED (not an enabled GTT time slot). Alert dispatched.")

    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    log_file = log_dir / f"nifty_hero_zero_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    log_payload = {
        "scan_time": datetime.now().isoformat(),
        "time_slot": time_slot_label,
        "gtt_deployed": gtt_deployed,
        "gtt_id": gtt_id,
        "is_fallback": is_fallback,
        "candidates": candidates,
    }
    with open(log_file, "w", encoding="utf-8") as f:
        json.dump(log_payload, f, indent=2, default=str)

    print(f"\n✅ Scan execution logged to: {log_file}")


if __name__ == "__main__":
    main()
