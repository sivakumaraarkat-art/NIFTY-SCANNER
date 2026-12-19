"""
sensex_hero_zero_expiry_scanner.py
═════════════════════════════════════════════════════════════════
Dedicated BSE SENSEX Expiry Hero-Zero Options Scanner (Stage 10 V14.7 Alert Format)
  • Target Days: Thursday (SENSEX Weekly F&O Expiry Day), or Wednesday on holiday shift.
  • Execution Window: Afternoon / Peak Gamma Surge Window (02:00 PM - 03:25 PM IST).
  • Dedicated Telegram Bot: @Nifty_stage10_paper_bot
"""

from __future__ import annotations

import sys

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

import argparse
import json
import os
import time
from datetime import date, datetime, timedelta
from html import escape as html_escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import requests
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
    """Send alert specifically via @Nifty_stage10_paper_bot with retry logic."""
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
                print("✅ Alert delivered via @Nifty_stage10_paper_bot")
                return True
        except Exception as e:
            if attempt < 3:
                time.sleep(1.0)
                continue
            print(f"❌ [Telegram @Nifty_stage10_paper_bot] Error: {e}")
            return False
    return False


try:
    from src.scanners.options_data_provider import get_kite_client, get_nfo_instruments
except ImportError:
    def get_kite_client():
        return None

    def get_nfo_instruments(kite):
        return []


def load_nse_holidays() -> set[date]:
    """Load official trading holidays from trader-in/holidays.json with 2026 fallback."""
    holidays: set[date] = set()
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

    if not holidays:
        holidays = {
            date(2026, 1, 15), date(2026, 1, 26), date(2026, 3, 3),
            date(2026, 3, 26), date(2026, 3, 31), date(2026, 4, 14),
            date(2026, 5, 1), date(2026, 5, 28), date(2026, 10, 20),
            date(2026, 11, 10), date(2026, 11, 24), date(2026, 12, 25),
        }
    return holidays


def is_sensex_expiry_day(check_dt: Optional[datetime] = None, target_weekday: int = 3) -> bool:
    """Check if today is SENSEX Expiry Day (Thursday standard, Wednesday if Thursday is holiday)."""
    if check_dt is None:
        check_dt = datetime.now()
    today_d = check_dt.date()
    weekday = check_dt.weekday()
    holidays = load_nse_holidays()

    if today_d in holidays:
        return False

    if weekday == target_weekday:
        return True

    if target_weekday == 3 and weekday == 2:
        tomorrow_d = today_d + timedelta(days=1)
        if tomorrow_d in holidays:
            print(f"🔔 SENSEX EXPIRY SHIFT DETECTED: Tomorrow ({tomorrow_d.strftime('%d-%b-%Y')}) is a Holiday!")
            print(f"   -> Weekly SENSEX Expiry has shifted to TODAY ({today_d.strftime('%A, %d-%b-%Y')})!")
            return True

    return False


def _normalize_expiry(exp_val: Any) -> Optional[date]:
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
    """Dynamically determine session label based on execution time."""
    now = datetime.now()
    curr_hour = now.hour
    curr_minute = now.minute
    if curr_hour == 14 and curr_minute < 30:
        return "02:00 PM Early Afternoon Gamma Setup"
    if curr_hour == 14:
        return "02:30 PM Mid Afternoon Acceleration"
    if curr_hour == 15 and curr_minute < 10:
        return "03:00 PM - 03:05 PM Peak Volatility Window"
    if curr_hour == 15 and curr_minute <= 25:
        return "03:10 PM Peak Gamma Expiry Surge"
    return f"{now.strftime('%I:%M %p')} Gamma Expiry Window"


def _compute_sl_price(ltp: float, min_sl_pts: float = 8.0) -> float:
    """Compute stop-loss: 50% of entry premium, floored safely above ₹0.05."""
    sl_half = round(ltp * 0.50, 2)
    if ltp >= min_sl_pts * 2.0:
        return max(0.05, min(sl_half, round(ltp - min_sl_pts, 2)))
    return max(0.05, sl_half)


def resolve_sensex_hero_zero_candidates(
    kite: Optional[Any],
    account_size: float = 500000.0,
    single_best: bool = True,
    min_prem: float = 8.0,
    max_prem: float = 15.0,
    default_lots: int = 4,
    capital_budget: float = 1500.0,
    verbose: bool = False,
    include_fallback_status: bool = False,
) -> Union[List[Dict[str, Any]], tuple[List[Dict[str, Any]], bool]]:
    """Resolve BSE SENSEX Hero-Zero options, returning candidates by default.

    Set ``include_fallback_status`` for the internal ``(candidates, is_fallback)``
    result. Synthetic fallback candidates are marked non-tradable and are not
    intended as live option recommendations.
    """
    spot_price = 84500.0
    day_open = spot_price
    day_high = spot_price
    day_low = spot_price

    if kite is not None:
        try:
            quote = kite.quote(["BSE:SENSEX"])
            if "BSE:SENSEX" in quote:
                q = quote["BSE:SENSEX"]
                spot_price = float(q.get("last_price", spot_price))
                ohlc = q.get("ohlc", {}) or {}
                day_open = float(ohlc.get("open", spot_price) or spot_price)
                day_high = float(ohlc.get("high", spot_price) or spot_price)
                day_low = float(ohlc.get("low", spot_price) or spot_price)
        except Exception as e:
            print(f"⚠️ [KiteConnect] Could not fetch BSE:SENSEX spot price: {e}")

    spot_change = spot_price - day_open
    atm_strike = round(spot_price / 100.0) * 100.0
    today = datetime.now().date()
    target_prem = round((min_prem + max_prem) / 2.0, 2)

    recent_direction = 0
    range_pos = 0.5
    if day_high > day_low:
        range_pos = (spot_price - day_low) / (day_high - day_low)
        if range_pos > 0.6:
            recent_direction = 1
        elif range_pos < 0.4:
            recent_direction = -1

    instruments = get_nfo_instruments(kite)
    sensex_opts: List[Dict[str, Any]] = []
    for inst in instruments:
        if inst.get("name") == "SENSEX" and inst.get("instrument_type") in {"CE", "PE"}:
            exp = _normalize_expiry(inst.get("expiry"))
            if exp and exp >= today:
                inst_copy = dict(inst)
                inst_copy["expiry"] = exp
                sensex_opts.append(inst_copy)

    if not sensex_opts and kite is not None:
        try:
            raw_bfo = kite.instruments("BFO")
            for inst in raw_bfo:
                if inst.get("name") == "SENSEX" and inst.get("instrument_type") in {"CE", "PE"}:
                    exp = _normalize_expiry(inst.get("expiry"))
                    if exp and exp >= today:
                        inst_copy = dict(inst)
                        inst_copy["expiry"] = exp
                        sensex_opts.append(inst_copy)
        except Exception as e:
            print(f"⚠️ [KiteConnect] Could not fetch BFO instruments: {e}")

    today_opts = [i for i in sensex_opts if i["expiry"] == today]
    if not today_opts and sensex_opts:
        earliest_exp = min(o["expiry"] for o in sensex_opts)
        today_opts = [o for o in sensex_opts if o["expiry"] == earliest_exp]

    candidates: List[Dict[str, Any]] = []

    if kite is not None and today_opts:
        tokens = [f"BFO:{o['tradingsymbol']}" for o in today_opts]
        quotes: Dict[str, Any] = {}
        for i in range(0, len(tokens), 50):
            chunk = tokens[i:i + 50]
            try:
                q_res = kite.quote(chunk)
                if q_res:
                    quotes.update(q_res)
            except Exception:
                pass

        qualified_ce: List[Dict[str, Any]] = []
        qualified_pe: List[Dict[str, Any]] = []

        for opt in today_opts:
            t_sym = f"BFO:{opt['tradingsymbol']}"
            q_data = quotes.get(t_sym, {})
            ltp = float(q_data.get("last_price", 0.0) or 0.0)
            oi = int(q_data.get("oi", 0) or 0)
            vol = int(q_data.get("volume", 0) or 0)
            depth = q_data.get("depth", {}) or {}
            bid = float(depth["buy"][0].get("price", 0.0)) if depth.get("buy") else 0.0
            ask = float(depth["sell"][0].get("price", 0.0)) if depth.get("sell") else 0.0

            # ── LIQUIDITY GUARD: Reject illiquid SENSEX contracts ──
            MIN_OI = 50_000
            MIN_VOL = 100_000
            if not (min_prem <= ltp <= max_prem):
                continue
            if vol <= 0 or oi <= 0:
                continue
            if vol < MIN_VOL or oi < MIN_OI:
                if verbose:
                    print(f"   ⚠️ Reject {opt['tradingsymbol']}: vol={vol:,} oi={oi:,} below min (vol>={MIN_VOL:,}, oi>={MIN_OI:,})")
                continue

            strike = float(opt.get("strike", 0.0))
            approx_delta = min(0.60, max(0.10, ltp / max(1.0, spot_price * 0.02)))
            if strike > 0 and spot_price > 0:
                if approx_delta < 0.08:
                    if verbose:
                        print(f"   ⚠️ Reject {opt['tradingsymbol']}: delta ~{approx_delta:.2f} too low")
                    continue
                if approx_delta > 0.55:
                    if verbose:
                        print(f"   ⚠️ Reject {opt['tradingsymbol']}: delta ~{approx_delta:.2f} too high (ITM)")
                    continue

            score = 80
            prem_dist = abs(ltp - target_prem)
            if prem_dist <= 3.0:
                score += 6
            elif prem_dist <= 6.0:
                score += 3

            if vol >= 5_000_000:
                score += 10
            elif vol >= 1_000_000:
                score += 7
            elif vol >= 100_000:
                score += 4
            elif vol >= 10_000:
                score += 2

            if oi >= 1_000_000:
                score += 8
            elif oi >= 300_000:
                score += 5
            elif oi >= 50_000:
                score += 2

            if ask > 0 and bid > 0:
                spread = ask - bid
                if spread <= 0.50:
                    score += 3
                elif spread > 2.50:
                    score -= 5

            opt_info = dict(opt)
            opt_info["ltp"] = ltp
            opt_info["oi"] = oi
            opt_info["vol"] = vol
            opt_info["bid"] = bid
            opt_info["ask"] = ask
            opt_info["spot_price"] = spot_price
            opt_info["approx_delta"] = round(approx_delta, 2)

            if opt["instrument_type"] == "CE":
                if recent_direction > 0:
                    score += 5
                elif recent_direction < 0:
                    score -= 5
                opt_info["quality_score"] = max(50, min(99, score))
                qualified_ce.append(opt_info)
            else:
                if recent_direction < 0:
                    score += 5
                elif recent_direction > 0:
                    score -= 5
                opt_info["quality_score"] = max(50, min(99, score))
                qualified_pe.append(opt_info)

        for side_list, side_type in [(qualified_ce, "CE"), (qualified_pe, "PE")]:
            if not side_list:
                continue
            side_list.sort(
                key=lambda x: (
                    -x["quality_score"],
                    -x["vol"],
                    -x["oi"],
                    abs(x["ltp"] - target_prem),
                )
            )
            best = side_list[0]
            ltp = best["ltp"]
            lot_sz = int(best.get("lot_size", 20) or 20)
            cost_per_lot = ltp * lot_sz
            max_lots_budget = max(1, int(capital_budget / cost_per_lot)) if cost_per_lot > 0 else default_lots
            lots = min(default_lots, max_lots_budget)
            tot_qty = lots * lot_sz
            capital = round(ltp * tot_qty, 2)
            t1 = round(ltp * 2.0, 2)
            t2 = round(ltp * 4.0, 2)
            sl = _compute_sl_price(ltp)
            risk = round((ltp - sl) * tot_qty, 2)

            if side_type == "CE":
                if recent_direction > 0:
                    sent_str = f"BULLISH GAMMA SQUEEZE (Range {range_pos:.0%}, {spot_change:+.0f} pts) 🚀"
                elif recent_direction < 0:
                    sent_str = f"BULLISH COUNTER-TREND PULLBACK ({spot_change:+.0f} pts) 🚀"
                else:
                    sent_str = f"BULLISH NEUTRAL RANGE ({spot_change:+.0f} pts) 🚀"
                signed_delta = best["approx_delta"]
            else:
                if recent_direction < 0:
                    sent_str = f"BEARISH BREAKDOWN FLUSH (Range {range_pos:.0%}, {spot_change:+.0f} pts) 📉"
                elif recent_direction > 0:
                    sent_str = f"BEARISH HIGH-LEVEL RESISTANCE REVERSAL ({spot_change:+.0f} pts) 📉"
                else:
                    sent_str = f"BEARISH NEUTRAL RANGE ({spot_change:+.0f} pts) 📉"
                signed_delta = -best["approx_delta"]

            candidates.append({
                "symbol": "SENSEX",
                "option_symbol": best["tradingsymbol"],
                "strike": float(best["strike"]),
                "option_type": side_type,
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
                "sl_risk": round(ltp - sl, 2),
                "potential_profit_t1": round((t1 - ltp) * tot_qty, 2),
                "potential_profit_t2": round((t2 - ltp) * tot_qty, 2),
                "score": best["quality_score"],
                "sentiment_catalyst": sent_str,
                "delta": signed_delta,
                "theta": -45.0,
                "iv": 24.5,
                "oi": best.get("oi", 0),
                "volume": best.get("vol", 0),
            })

    # Synthetic contracts are useful only when there is no broker client at all
    # (offline/test mode). A live Kite session with no qualifying contracts means
    # no setup matched; never fabricate tradable-looking candidates from it.
    is_fallback = False
    if not candidates and kite is None:
        is_fallback = True
        otm_ce_strike = atm_strike + 200.0
        otm_pe_strike = atm_strike - 200.0
        exp_code = today.strftime("%y%m%d")
        for sym_name, st, o_type, sent in [
            (f"SENSEX{exp_code}{int(otm_ce_strike)}CE", otm_ce_strike, "CE", "BULLISH BREAKOUT 🚀"),
            (f"SENSEX{exp_code}{int(otm_pe_strike)}PE", otm_pe_strike, "PE", "BEARISH REVERSAL 📉"),
        ]:
            ltp = 12.0 if o_type == "CE" else 11.0
            lot_sz = 20
            lots = min(default_lots, max(1, int(capital_budget / (ltp * lot_sz))))
            tot_qty = lots * lot_sz
            t1 = round(ltp * 2.0, 2)
            t2 = round(ltp * 4.0, 2)
            sl = _compute_sl_price(ltp)
            candidates.append({
                "symbol": "SENSEX",
                "option_symbol": sym_name,
                "strike": st,
                "option_type": o_type,
                "spot_price": spot_price,
                "ltp": ltp,
                "entry_price": ltp,
                "lot_size": lot_sz,
                "recommended_qty": lots,
                "total_shares": tot_qty,
                "capital_needed": round(ltp * tot_qty, 2),
                "max_risk": round((ltp - sl) * tot_qty, 2),
                "t1": t1,
                "t2": t2,
                "sl": sl,
                "powerful_sl": sl,
                "sl_risk": round(ltp - sl, 2),
                "potential_profit_t1": round((t1 - ltp) * tot_qty, 2),
                "potential_profit_t2": round((t2 - ltp) * tot_qty, 2),
                "score": 85 if o_type == "CE" else 80,
                "sentiment_catalyst": sent,
                "delta": 0.25 if o_type == "CE" else -0.25,
                "theta": -45.0,
                "iv": 24.5,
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
            elif spot_change > 0:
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


def send_sensex_hero_zero_telegram_alert(
    candidates: List[Dict[str, Any]],
    time_label: str = "03:05 PM - 03:10 PM Peak Gamma Window",
    min_prem: float = 8.0,
    max_prem: float = 15.0,
    capital_budget: float = 1500.0,
) -> None:
    """Format and dispatch SENSEX Hero-Zero alert card using V14.7 TelegramGUI format."""
    if not candidates:
        print("⚠️ No Hero-Zero candidates qualified for dispatch.")
        return

    today_str = datetime.now().strftime("%d-%b-%Y (%A)")
    is_synthetic = any(c.get("is_tradable") is False or c.get("is_fallback") is True for c in candidates)
    header_note = "SYNTHETIC TEST DATA — NOT TRADABLE" if is_synthetic else "Candidate scan output; setup matches are not trade recommendations."
    hdr = (
        f"🔥 <b>STAGE 10 — SENSEX HERO-ZERO EXPIRY</b> 🔥\n"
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
        sl_pts = round(entry - sl, 2)
        t1_pts = round(t1 - entry, 2)
        t2_pts = round(t2 - entry, 2)
        oi_str = f"{c.get('oi', 0):,}" if c.get("oi") else "N/A"
        vol_str = f"{c.get('volume', 0):,}" if c.get("volume") else "N/A"

        sl_pct = round((sl_pts / entry * 100), 1) if entry > 0 else 0.0
        t1_pct = round((t1_pts / entry * 100), 1) if entry > 0 else 0.0
        t2_pct = round((t2_pts / entry * 100), 1) if entry > 0 else 0.0
        r_r_t1 = round(t1_pts / sl_pts, 2) if sl_pts > 0 else 0.0
        r_r_t2 = round(t2_pts / sl_pts, 2) if sl_pts > 0 else 0.0
        max_risk_pct = round((max_risk / capital * 100), 1) if capital > 0 else 0.0

        is_synthetic = c.get("is_tradable") is False or c.get("is_fallback") is True
        candidate_title = "SYNTHETIC TEST DATA — NOT TRADABLE" if is_synthetic else "SCAN MATCH — NOT A RECOMMENDATION"
        lines = [
            f"{icon} <b>#{i} SENSEX {int(strike)} {opt_type} ({candidate_title})</b>",
            f"{DIVIDER}",
            f"⭐ <b>Quality Score:</b> {tg_code(f'{score}/100')}",
            f"🚀 <b>Catalyst:</b>      {tg_code(c['sentiment_catalyst'])}",
            f"📊 <b>Open Interest:</b> {tg_code(oi_str)}",
            f"📈 <b>Volume:</b>        {tg_code(vol_str)}",
            "",
            "💰 <b>ILLUSTRATIVE LEVELS — NOT A TRADE INSTRUCTION</b>",
            f"├─ 📊 <b>Spot Price:</b>  {tg_code(tg_money(spot))} (Strike {int(strike)})",
            f"├─ 🟢 <b>Observed Premium:</b> {tg_code(tg_money(entry))}",
            f"├─ 🛑 <b>Illustrative SL:</b>     {tg_code(tg_money(sl))} ({sl_pct}%)",
            f"├─ 🥇 <b>Illustrative T1:</b>    {tg_code(tg_money(t1))} ({t1_pct}%)",
            f"└─ 🚀 <b>Illustrative T2:</b>    {tg_code(tg_money(t2))} ({t2_pct}%)",
            "",
            "📦 <b>POSITION SIZING & RISK</b>",
            f"├─ 🏷️ <b>Lots:</b>        {tg_code(f'{lots} lots ({lot_sz}/lot = {tot_qty} qty)')}",
            f"├─ 💵 <b>Capital:</b>     {tg_code(tg_money(capital))} (Budget ₹{capital_budget:,.0f})",
            f"└─ 🛡️ <b>Max Risk:</b>    {tg_code(tg_money(max_risk))} ({max_risk_pct}% of capital)",
            "",
            "🎯 <b>ZERODHA ORDER EXECUTION TICKET</b>",
            f"├─ 🟢 <b>Action:</b>      BUY {tg_code(c['option_symbol'])}",
            f"├─ 📦 <b>Quantity:</b>    {tg_code(f'{tot_qty} shares ({lots} Lots)')}",
            f"├─ 💵 <b>Observed Premium:</b> {tg_code(tg_money(entry))} (₹{min_prem:.0f} - ₹{max_prem:.0f} scan range)",
            f"├─ 🛑 <b>Illustrative SL:</b> {tg_code(tg_money(sl))}",
            f"├─ 🥇 <b>Illustrative T1:</b>  {tg_code(tg_money(t1))}",
            f"└─ 🚀 <b>Illustrative T2:</b>  {tg_code(tg_money(t2))}",
            f"{DIVIDER}",
            f"🔬 <b>DEEP ANALYSIS:</b> SL {sl_pct}% ({sl_pts} pts) | T1 {t1_pct}% ({r_r_t1}R) | T2 {t2_pct}% ({r_r_t2}R) | MaxRisk {max_risk_pct}% cap",
            "⚠️ <i>Educational scan output only; verify the live contract, liquidity, and risk independently.</i>",
        ]

        _send_hero_zero_tg("\n".join(lines))
        time.sleep(0.3)


def deploy_automated_sensex_gtt(kite: Any, candidate: Dict[str, Any]) -> Optional[int]:
    """Automatically places an active GTT order on Zerodha Kite when a SENSEX Hero-Zero strike is selected."""
    if not kite:
        return None
    tradingsymbol = candidate.get("option_symbol")
    if not tradingsymbol or candidate.get("is_tradable") is False or candidate.get("is_fallback") is True:
        print("⚠️ Refusing SENSEX GTT: candidate is synthetic or marked non-tradable.")
        return None

    exchange = "BFO"
    product = "NRML"
    qty = int(candidate.get("total_shares", 80))
    ltp = float(candidate.get("ltp", 10.0))

    min_buffer = max(0.50, round(ltp * 0.05, 1))
    trigger_price = round(ltp + min_buffer, 1)
    limit_price = round(trigger_price + 0.40, 1)

    print(f"🚀 Placing automated Zerodha GTT for {tradingsymbol} @ Trigger ₹{trigger_price:.1f} | Limit ₹{limit_price:.1f} (Qty: {qty})...")

    try:
        existing_gtts = kite.get_gtts()
    except Exception as e:
        print(f"⚠️ Refusing SENSEX GTT because existing triggers could not be checked: {e}")
        return None
    for g in existing_gtts:
        cond = g.get("condition", {}) or {}
        if cond.get("tradingsymbol") == tradingsymbol and g.get("status") in ["active", "triggered"]:
            print(f"⚠️ Refusing duplicate SENSEX GTT; an active trigger already exists for {tradingsymbol}.")
            return None

    buy_orders = [
        {
            "transaction_type": kite.TRANSACTION_TYPE_BUY,
            "quantity": qty,
            "order_type": kite.ORDER_TYPE_LIMIT,
            "product": product,
            "price": limit_price,
        }
    ]

    try:
        resp = kite.place_gtt(
            trigger_type=kite.GTT_TYPE_SINGLE,
            tradingsymbol=tradingsymbol,
            exchange=exchange,
            trigger_values=[trigger_price],
            last_price=ltp,
            orders=buy_orders,
        )
        gtt_id = resp.get("trigger_id")
        print(f"✅ AUTOMATED GTT DEPLOYED SUCCESSFULLY! Trigger ID: #{gtt_id} for {tradingsymbol}")

        rec_lots = candidate.get("recommended_qty", 4)
        qty_label = f"{qty} shares ({rec_lots} Lots)"
        order_notional = qty * limit_price
        sl_risk = float(candidate.get("max_risk", order_notional * 0.5))

        gtt_msg = (
            f"⚡ <b>AUTOMATED ZERODHA GTT DEPLOYED</b> ⚡\n"
            f"{DIVIDER}\n"
            f"🟢 <b>Status:</b>      {tg_code('ACTIVE ON ZERODHA')}\n"
            f"🆔 <b>GTT ID:</b>      {tg_code(gtt_id)}\n"
            f"🏛️ <b>Contract:</b>    {tg_code(tradingsymbol)}\n"
            f"🎯 <b>Trigger:</b>     {tg_code(tg_money(trigger_price))} (Breakout entry)\n"
            f"💵 <b>Limit:</b>       {tg_code(tg_money(limit_price))}\n"
            f"📦 <b>Quantity:</b>    {tg_code(qty_label)}\n"
            f"💰 <b>Order Value:</b> {tg_code(tg_money(order_notional))}\n"
            f"🛡️ <b>Planned SL Risk:</b> {tg_code(tg_money(sl_risk))}\n"
            f"{DIVIDER}\n"
            "<i>Order is live on Zerodha exchange servers; will trigger automatically!</i>"
        )
        _send_hero_zero_tg(gtt_msg)
        return gtt_id
    except Exception as e:
        print(f"❌ Automated GTT Deployment Failed: {e}")
        _send_hero_zero_tg(f"⚠️ <b>Automated GTT Failed:</b> {html_escape(str(e))}")
        return None


def should_deploy_gtt(args: argparse.Namespace) -> bool:
    """Automated Zerodha GTT runs only at the cron slots 14:30 (14:25-14:35) and 14:55 (14:50-14:59) IST."""
    if args.no_gtt:
        return False
    if args.auto_gtt:
        return True

    now = datetime.now()
    hour = now.hour
    minute = now.minute

    if hour == 14 and 25 <= minute <= 35:
        return True
    if hour == 14 and 50 <= minute <= 59:
        return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Dedicated BSE SENSEX Hero-Zero Expiry Scanner")
    parser.add_argument("--time-slot", nargs="*", default=None, help="Execution time label (auto-detected if omitted)")
    parser.add_argument("--force", action="store_true", help="Bypass Thursday expiry check for manual execution/test")
    parser.add_argument("--ignore-holiday", action="store_true", help="Bypass holiday check")
    parser.add_argument("--expiry-day", type=str, default="Thursday", choices=["Thursday", "Friday"], help="SENSEX expiry day")
    parser.add_argument("--both", action="store_true", help="Send both CE and PE instead of single best candidate")
    parser.add_argument("--dry-run", action="store_true", help="Print candidates locally without dispatching to Telegram")
    parser.add_argument("--auto-gtt", action="store_true", help="Force GTT placement regardless of time window")
    parser.add_argument("--no-gtt", action="store_true", help="Disable automatic Zerodha GTT placement")
    parser.add_argument("--min-prem", type=float, default=8.0, help="Minimum entry premium (default: 8.0)")
    parser.add_argument("--max-prem", type=float, default=15.0, help="Maximum entry premium (default: 15.0)")
    parser.add_argument("--lots", type=int, default=4, help="Target lots (default: 4)")
    parser.add_argument("--capital", type=float, default=1500.0, help="Capital budget in ₹ (default: 1500.0)")
    parser.add_argument("--verbose", action="store_true", help="Print verbose filter diagnostics")
    args = parser.parse_args()

    if args.time_slot:
        time_slot_label = " ".join(args.time_slot) if isinstance(args.time_slot, list) else str(args.time_slot)
    else:
        time_slot_label = get_default_time_slot_label()

    target_weekday = 3 if args.expiry_day.capitalize() == "Thursday" else 4

    if not args.force and not args.ignore_holiday and not is_sensex_expiry_day(target_weekday=target_weekday):
        print(f"⚠️ HALT: SENSEX Hero-Zero Scanner only runs on {args.expiry_day}s (or Wednesday on holiday shift).")
        print("   Use --force to run off-schedule.")
        return

    print("==================================================================================")
    print(f"🔥 STAGE 10 V14.7 — BSE SENSEX HERO-ZERO EXPIRY SCANNER ({args.expiry_day.upper()} EXPIRY)")
    print("🤖 TELEGRAM BOT: @Nifty_stage10_paper_bot")
    print("==================================================================================")

    kite = get_kite_client()
    candidates, is_fallback = resolve_sensex_hero_zero_candidates(
        kite,
        single_best=not args.both,
        min_prem=args.min_prem,
        max_prem=args.max_prem,
        default_lots=args.lots,
        capital_budget=args.capital,
        verbose=args.verbose,
        include_fallback_status=True,
    )

    if not candidates:
        print("⚠️ No qualified Hero-Zero setups found.")
        return

    gtt_id = None
    gtt_deployed = False

    if args.dry_run:
        print("\n=== [DRY RUN PREVIEW - SENSEX HERO ZERO] ===")
        for i, c in enumerate(candidates, 1):
            marker = " [SYNTHETIC — NOT TRADABLE]" if c.get("is_tradable") is False else ""
            print(
                f"#{i} {c['symbol']} {int(c['strike'])} {c['option_type']}{marker} | Sym: {c['option_symbol']} "
                f"| Entry: {c['entry_price']} | SL: {c['sl']} | T1: {c['t1']} | T2: {c['t2']} "
                f"| Catalyst: {c['sentiment_catalyst']}"
            )
    elif is_fallback:
        print("⚠️ Synthetic fallback data only: Telegram alert and GTT suppressed; no tradable contract was resolved.")
    else:
        print(f"\nDispatches Top {len(candidates)} SENSEX scan matches to @Nifty_stage10_paper_bot...")
        send_sensex_hero_zero_telegram_alert(
            candidates,
            time_label=time_slot_label,
            min_prem=args.min_prem,
            max_prem=args.max_prem,
            capital_budget=args.capital,
        )

        if should_deploy_gtt(args) and candidates:
            gtt_id = deploy_automated_sensex_gtt(kite, candidates[0])
            gtt_deployed = gtt_id is not None
        else:
            print("ℹ️ Automated GTT: SKIPPED (not an enabled GTT time slot). Alert dispatched.")

    now = datetime.now()
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    log_file = log_dir / f"sensex_hero_zero_{now.strftime('%Y%m%d_%H%M%S')}.json"
    payload = {
        "scan_time": now.isoformat(),
        "time_slot": time_slot_label,
        "gtt_deployed": gtt_deployed,
        "gtt_id": gtt_id,
        "is_fallback": is_fallback,
        "candidates": candidates,
    }
    with open(log_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)

    print(f"\n✅ Scan execution logged to: {log_file}")


if __name__ == "__main__":
    main()
