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

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from telegram_alerts import tg_ui as ui  # noqa: E402
from telegram_alerts import hero_zero_cards as hz_cards  # noqa: E402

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
    """Send via @Nifty_stage10_paper_bot (retries, splitting and plain-text fallback live in tg_ui.send)."""
    ok = ui.send(HERO_ZERO_BOT_TOKEN, HERO_ZERO_CHAT_ID, text)
    if ok:
        print("✅ Alert delivered via @Nifty_stage10_paper_bot")
    return ok


try:
    from src.scanners.options_data_provider import get_kite_client, get_nfo_instruments
except ImportError as _import_error:
    print(f"⚠️ Kite client could not be loaded: {_import_error}")

    def get_kite_client():
        return None

    def get_nfo_instruments(kite):
        return []


def load_nse_holidays() -> set[date]:
    """Load official trading holidays from trader-in/holidays.json with 2026 fallback."""
    try:
        from src.scanners import nse_holidays
    except ImportError:  # run from src/scanners
        import nse_holidays  # type: ignore[no-redef]
    return nse_holidays.load_nse_holidays()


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


KITE_CONNECT_TRIES = 3
KITE_RETRY_SECONDS = 5.0


def connect_kite() -> Optional[Any]:
    """Kite client with a few tries: on 17-Dec-2026 three runs lost the connection and had no real prices."""
    for attempt in range(1, KITE_CONNECT_TRIES + 1):
        kite = get_kite_client()
        if kite is not None:
            return kite
        print(f"⚠️ Kite not connected (try {attempt} of {KITE_CONNECT_TRIES}).")
        if attempt < KITE_CONNECT_TRIES:
            time.sleep(KITE_RETRY_SECONDS)
    return None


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


ATM_QUOTE_STRIKES = 5   # strikes each side of the money, CE and PE


def atm_quote_rows(options: List[Dict[str, Any]], quotes: Dict[str, Any], spot: float,
                   n_each_side: int = ATM_QUOTE_STRIKES) -> List[Dict[str, Any]]:
    """Quotes for the strikes nearest the money (CE and PE), for calibrating the Hero-Zero backtest.

    Kite keeps no candles for expired weekly options, so these snapshots are the only record of what
    SENSEX near-the-money premiums really were on expiry afternoons."""
    strikes = sorted({float(o.get("strike", 0)) for o in options if o.get("strike")})
    if not strikes or spot <= 0:
        return []
    near = sorted(strikes, key=lambda k: abs(k - spot))[: 2 * n_each_side + 1]
    rows = []
    for o in options:
        k = float(o.get("strike", 0))
        if k not in near:
            continue
        q = quotes.get(f"BFO:{o['tradingsymbol']}", {}) or {}
        depth = q.get("depth", {}) or {}
        bid = float(depth["buy"][0].get("price", 0.0)) if depth.get("buy") else 0.0
        ask = float(depth["sell"][0].get("price", 0.0)) if depth.get("sell") else 0.0
        rows.append({
            "tradingsymbol": o["tradingsymbol"], "strike": k, "option_type": o.get("instrument_type"),
            "expiry": str(o.get("expiry")), "ltp": float(q.get("last_price", 0.0) or 0.0),
            "bid": bid, "ask": ask, "volume": int(q.get("volume", 0) or 0), "oi": int(q.get("oi", 0) or 0),
            "quote_time": str(q.get("timestamp") or q.get("last_trade_time") or ""),
            "spot_at_quote": spot,
        })
    return sorted(rows, key=lambda r: (r["option_type"], r["strike"]))


def save_atm_quotes(rows: List[Dict[str, Any]], spot: float, vix: Optional[float], when: datetime,
                    log_dir: Path) -> Optional[Path]:
    """Append one snapshot (one JSON line) to logs/sensex_atm_quotes_YYYYMMDD.jsonl."""
    if not rows:
        return None
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"sensex_atm_quotes_{when.strftime('%Y%m%d')}.jsonl"
    close = when.replace(hour=15, minute=30, second=0, microsecond=0)
    snap = {"time": when.isoformat(timespec="seconds"), "spot": spot, "india_vix": vix,
            "minutes_to_close": round(max((close - when).total_seconds(), 0) / 60.0, 1), "quotes": rows}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(snap, default=str) + "\n")
    return path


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
    atm_quote_log: Optional[List[Dict[str, Any]]] = None,
    quote_errors: Optional[List[str]] = None,
) -> Union[List[Dict[str, Any]], tuple[List[Dict[str, Any]], bool]]:
    """Resolve BSE SENSEX Hero-Zero options, returning candidates by default.

    Pass a list as ``atm_quote_log`` to receive the near-the-money quotes seen by this scan
    (see ``atm_quote_rows``); ``main`` saves them for the backtest IV calibration.
    Pass a list as ``quote_errors`` to learn which option quote requests failed.

    Set ``include_fallback_status`` for the internal ``(candidates, is_fallback)``
    result. Synthetic fallback candidates are marked non-tradable and are not
    intended as live option recommendations.
    """
    spot_price = 84500.0
    day_open = spot_price
    day_high = spot_price
    day_low = spot_price

    spot_ok = kite is None                      # offline mode keeps the placeholder price
    if kite is not None:
        try:
            quote = kite.quote(["BSE:SENSEX"])
            if "BSE:SENSEX" in quote:
                q = quote["BSE:SENSEX"]
                live_spot = float(q.get("last_price") or 0.0)
                spot_ok = live_spot > 0
                spot_price = live_spot if spot_ok else spot_price
                ohlc = q.get("ohlc", {}) or {}
                day_open = float(ohlc.get("open", spot_price) or spot_price)
                day_high = float(ohlc.get("high", spot_price) or spot_price)
                day_low = float(ohlc.get("low", spot_price) or spot_price)
        except Exception as e:
            print(f"⚠️ [KiteConnect] Could not fetch BSE:SENSEX spot price: {e}")

    if not spot_ok:                             # never rank strikes around a made-up index level
        print("⚠️ No live SENSEX price: scan stopped.")
        if quote_errors is not None:
            quote_errors.append("NoSensexPrice")
        return ([], False) if include_fallback_status else []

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
            except Exception as exc:  # noqa: BLE001 - scan the contracts that did load
                print(f"⚠️ Quote request failed for {len(chunk)} contracts: {type(exc).__name__}")
                if quote_errors is not None:
                    quote_errors.append(type(exc).__name__)

        if atm_quote_log is not None:
            try:
                atm_quote_log.extend(atm_quote_rows(today_opts, quotes, spot_price))
            except Exception as exc:  # noqa: BLE001 - logging must never stop the scan
                print(f"⚠️ ATM quote log skipped: {type(exc).__name__}: {exc}")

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
            # Nearest strike in the premium band, as backtested. Scores cap at 99, so sorting by score and
            # then volume used to pick far strikes (300-480 points away) on expiry afternoons.
            side_list.sort(key=lambda x: (abs(float(x["strike"]) - spot_price), -x["vol"]))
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
            # Side = where the index sits in the day's range, then its move from the open (as backtested).
            if recent_direction > 0:
                candidates = [cand_ce]
            elif recent_direction < 0:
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
    alert_only: bool = False,
) -> None:
    """Format and dispatch SENSEX Hero-Zero alert card using V14.7 TelegramGUI format."""
    if not candidates:
        print("⚠️ No Hero-Zero candidates qualified for dispatch.")
        return

    _send_hero_zero_tg(hz_cards.render_scan("SENSEX", candidates, time_label, budget=capital_budget,
                                          alert_only=alert_only))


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

        gtt_msg = hz_cards.render_gtt_placed("SENSEX", gtt_id, tradingsymbol, trigger_price, limit_price, qty,
                                             rec_lots, float(candidate["max_risk"]) if candidate.get("max_risk") is not None else None)
        _send_hero_zero_tg(gtt_msg)
        return gtt_id
    except Exception as e:
        print(f"❌ Automated GTT Deployment Failed: {e}")
        _send_hero_zero_tg(hz_cards.render_gtt_failed("SENSEX", e))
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

    kite = connect_kite()
    atm_rows: List[Dict[str, Any]] = []
    quote_errors: List[str] = []
    candidates, is_fallback = resolve_sensex_hero_zero_candidates(
        kite,
        single_best=not args.both,
        min_prem=args.min_prem,
        max_prem=args.max_prem,
        default_lots=args.lots,
        capital_budget=args.capital,
        verbose=args.verbose,
        include_fallback_status=True,
        atm_quote_log=atm_rows,
        quote_errors=quote_errors,
    )
    if atm_rows:
        vix = None
        try:
            vix = float(kite.quote(["NSE:INDIA VIX"]).get("NSE:INDIA VIX", {}).get("last_price") or 0.0) or None
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ ATM quote log: VIX quote failed ({type(exc).__name__}); saving without VIX.")
        path = save_atm_quotes(atm_rows, atm_rows[0]["spot_at_quote"], vix, datetime.now(), ROOT / "logs")
        if path:
            print(f"📒 Saved {len(atm_rows)} SENSEX near-the-money quotes to {path}")

    if not candidates:
        print("⚠️ No qualified Hero-Zero setups found.")
        if not args.dry_run:
            if quote_errors or not any(r["ltp"] > 0 for r in atm_rows):
                _send_hero_zero_tg(hz_cards.render_scan_failed(
                    "SENSEX", time_slot_label, "Kite did not return all the SENSEX option prices, so the scan is incomplete."))
            else:
                _send_hero_zero_tg(hz_cards.render_no_setup("SENSEX", time_slot_label, args.min_prem, args.max_prem))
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
        _send_hero_zero_tg(hz_cards.render_scan_failed(
            "SENSEX", time_slot_label, "Could not connect to Zerodha Kite, so no prices were checked."))
    else:
        deploy_gtt = should_deploy_gtt(args)
        print(f"\nDispatches Top {len(candidates)} SENSEX scan matches to @Nifty_stage10_paper_bot...")
        send_sensex_hero_zero_telegram_alert(
            candidates,
            time_label=time_slot_label,
            min_prem=args.min_prem,
            max_prem=args.max_prem,
            capital_budget=args.capital,
            alert_only=not deploy_gtt,
        )

        if deploy_gtt:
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
