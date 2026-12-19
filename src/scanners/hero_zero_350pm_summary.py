"""
hero_zero_350pm_summary.py
═════════════════════════════════════════════════════════════════
Dedicated 03:50 PM Hero-Zero Expiry Performance Summary & Audit
  • Target Days: Tuesday (NIFTY) & Thursday (SENSEX).
  • Execution Time: 03:50 PM IST (Post-settlement audit window).
  • Role: Reads the 03:05 PM - 03:10 PM Hero-Zero recommendation logs, fetches
    actual minute candles / settlement prices from Zerodha Kite, and verifies
    whether Target 1 (+100%), Target 2 (+300% Multibagger), or Stop Loss was hit.
  • Telegram Bot: @Nifty_stage10_paper_bot
"""

from __future__ import annotations

import re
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
import glob
import json
import time
import argparse
import requests
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional
from html import escape as html_escape
from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from telegram_alerts import tg_ui as ui  # noqa: E402
from telegram_alerts import hero_zero_cards as hz_cards  # noqa: E402
try:
    from src.scanners import strategy_rules as rules  # noqa: E402
except ImportError:
    import strategy_rules as rules  # type: ignore[no-redef]  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

DIVIDER = "──────────────────────"

HERO_ZERO_BOT_TOKEN = os.getenv("HERO_ZERO_TELEGRAM_BOT_TOKEN", "")
HERO_ZERO_CHAT_ID = os.getenv("HERO_ZERO_TELEGRAM_CHAT_ID", "")
MAIN_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
MAIN_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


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


def _send_telegram_payload(token: str, chat_id: str, text: str, bot_name: str = "Bot") -> bool:
    ok = ui.send(token, chat_id, text)
    if ok:
        print(f"✅ Summary alert delivered via {bot_name}")
    return ok


def _send_hero_zero_tg(text: str) -> bool:
    """Send summary alert strictly to Hero-Zero Telegram Bot (@Nifty_stage10_paper_bot)."""
    # 1. Primary: Hero-Zero dedicated bot (@Nifty_stage10_paper_bot)
    if HERO_ZERO_BOT_TOKEN and HERO_ZERO_CHAT_ID:
        return _send_telegram_payload(HERO_ZERO_BOT_TOKEN, HERO_ZERO_CHAT_ID, text, "@Nifty_stage10_paper_bot")

    # 2. Fallback to Main bot ONLY if Hero-Zero bot is not configured
    if MAIN_BOT_TOKEN and MAIN_CHAT_ID:
        return _send_telegram_payload(MAIN_BOT_TOKEN, MAIN_CHAT_ID, text, "Main Telegram Bot")

    print("⚠️ No Telegram credentials configured; printed locally.")
    return False


try:
    from src.scanners.options_data_provider import get_kite_client
except ImportError:
    def get_kite_client():
        return None


def find_today_hero_zero_log(symbol_filter: str = "AUTO", target_date: Optional[date] = None) -> Optional[Path]:
    """Locate today's latest Hero-Zero scan log."""
    if target_date is None:
        target_date = datetime.now().date()

    date_str = target_date.strftime("%Y%m%d")
    search_dirs = [
        ROOT / "logs",
        Path("logs"),
        Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/logs"),
    ]

    patterns = []
    if symbol_filter.upper() in ["SENSEX", "AUTO"]:
        patterns.append(f"sensex_hero_zero_{date_str}_*.json")
    if symbol_filter.upper() in ["NIFTY", "AUTO"]:
        patterns.append(f"nifty_hero_zero_{date_str}_*.json")

    matched_files = []
    for d in search_dirs:
        if d.exists():
            for pat in patterns:
                matched_files.extend(list(d.glob(pat)))

    if not matched_files:
        return None

    # De-duplicate by resolved path and sort by newest
    unique_files = list({f.resolve(): f for f in matched_files}.values())
    unique_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return unique_files[0]


# ──────────────────────────────────────────────────────────────
# Zerodha minute candles, saved the same day
# ──────────────────────────────────────────────────────────────
# Kite's historical API answers "invalid token" once an option has expired, so expiry-day candles
# can only be fetched that afternoon. Every contract graded at 15:50 is saved here (whole session,
# 09:15-15:30) and any later re-run reads the saved Zerodha candles instead of calling Kite.
def _candle_file(day: date) -> Path:
    return ROOT / "logs" / f"hero_zero_candles_{day.strftime('%Y%m%d')}.json"


def _naive(dt: Any) -> datetime:
    dt = dt if isinstance(dt, datetime) else datetime.fromisoformat(str(dt))
    return dt.replace(tzinfo=None)


def kite_minute_candles(kite: Optional[Any], symbol: str, token: Optional[int], day: date,
                        start: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Minute candles for one contract on one day from Zerodha Kite, cached on disk; sliced from ``start``."""
    path = _candle_file(day)
    store: Dict[str, Any] = {}
    if path.exists():
        try:
            store = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            store = {}
    rows = store.get(symbol)
    if rows is None and kite is not None and token:
        session_open = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15)
        try:
            fetched = kite.historical_data(token, session_open, session_open.replace(hour=15, minute=30), "minute") or []
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ [Kite historical] {symbol}: {type(exc).__name__}: {str(exc)[:80]}")
            fetched = []
        if fetched:
            rows = [{"date": _naive(c["date"]).isoformat(), "open": c["open"], "high": c["high"],
                     "low": c["low"], "close": c["close"], "volume": c.get("volume", 0)} for c in fetched]
            store[symbol] = {"token": token, "source": "zerodha_kite_historical", "candles": rows}
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(store), encoding="utf-8")
            rows = store[symbol]
    if not rows:
        return []
    candles = [dict(c, date=_naive(c["date"])) for c in rows["candles"]]
    if start is not None:
        start = _naive(start)
        candles = [c for c in candles if c["date"] >= start]
    return candles


def evaluate_candidate_performance(
    c: Dict[str, Any],
    kite: Optional[Any],
    scan_time: datetime,
    exchange_instruments: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Evaluate performance of a single Hero-Zero recommendation against actual minute candles.

    Uses chronological candle-by-candle simulation:
      - Once Stop Loss is hit (-50%), trade exits immediately.
      - If Target 1 is hit (+100%), 50% is booked, and runner SL is trailed to Breakeven (entry).
      - If runner hits Target 2 (+300%), second half is booked (Multibagger!).
      - If runner hits Breakeven, it exits at cost (preserving 100% of T1 profit).
    """
    sym = c.get("symbol", "SENSEX")
    opt_sym = c.get("option_symbol", "")
    strike = float(c.get("strike", 0.0))
    opt_type = c.get("option_type", "CE")
    entry_price = float(c.get("entry_price") or c.get("ltp") or 25.0)
    t1 = float(c.get("t1") or round(entry_price * 2.0, 2))
    t2 = float(c.get("t2") or round(entry_price * 4.0, 2))
    sl = float(c.get("sl") or round(entry_price * 0.50, 2))
    lot_size = int(c.get("lot_size", 20 if sym == "SENSEX" else 65))
    lots = int(c.get("recommended_qty", 2))
    tot_qty = lot_size * lots
    half_qty = tot_qty / 2.0

    peak_high = entry_price
    min_low = entry_price
    settlement_price = entry_price
    candles_count = 0
    t1_hit = False
    t2_hit = False
    sl_hit = False
    runner_be_hit = False
    t1_time = None
    t2_time = None
    sl_time = None
    runner_be_time = None

    # Try resolving instrument token
    inst_token = None
    if exchange_instruments:
        match = next((i for i in exchange_instruments if i.get("tradingsymbol") == opt_sym), None)
        if match:
            inst_token = match.get("instrument_token")
        else:
            # Fallback by strike and type for today's expiry
            today = scan_time.date()
            m = next((i for i in exchange_instruments if i.get("strike") == strike and i.get("instrument_type") == opt_type and i.get("expiry") == today), None)
            if m:
                inst_token = m.get("instrument_token")
                opt_sym = m.get("tradingsymbol", opt_sym)

    # Candles from 5 minutes before the alert (session times only) to 15:30, from Zerodha Kite / the same-day cache
    from_dt = _naive(scan_time) - timedelta(minutes=5)
    if from_dt.time() >= datetime.strptime("15:29", "%H:%M").time():
        from_dt = from_dt.replace(hour=14, minute=0)
    candles = kite_minute_candles(kite, opt_sym, inst_token, scan_time.date(), from_dt)
    candles_count = len(candles)

    have_quote = False
    # Fallback to quote if no historical candles available
    if not candles and kite is not None:
        try:
            exch = "BFO" if sym == "SENSEX" else "NFO"
            q_res = kite.quote([f"{exch}:{opt_sym}"])
            q_data = q_res.get(f"{exch}:{opt_sym}", {})
            if q_data:
                ltp = float(q_data.get("last_price", 0.0))
                ohlc = q_data.get("ohlc", {})
                q_high = float(ohlc.get("high", ltp) or ltp)
                q_low = float(ohlc.get("low", ltp) or ltp)
                if q_high > 0:
                    have_quote = True
                    peak_high = max(peak_high, q_high)
                    min_low = min(min_low, q_low)
                    settlement_price = ltp
        except Exception:
            pass

    # Chronological minute-by-minute simulation
    state = "OPEN"
    pnl = 0.0

    if candles:
        settlement_price = float(candles[-1].get("close", 0.05))
        for cd in candles:
            cd_dt = cd["date"] if isinstance(cd["date"], datetime) else datetime.fromisoformat(str(cd["date"]))
            c_time = cd_dt.strftime("%H:%M")
            h = float(cd["high"])
            l = float(cd["low"])
            peak_high = max(peak_high, h)
            min_low = min(min_low, l)

            if state == "OPEN":
                # Handle single-candle extreme volatility (both SL and T1 touched)
                if l <= sl and h >= t1:
                    op = float(cd.get("open", entry_price))
                    cl = float(cd.get("close", entry_price))
                    if cl < op:
                        sl_hit = True
                        sl_time = c_time
                        state = "CLOSED_SL"
                        pnl = -(entry_price - sl) * tot_qty
                        break
                    else:
                        t1_hit = True
                        t1_time = c_time
                        pnl += (t1 - entry_price) * half_qty
                        state = "HALF_BOOKED"
                        if h >= t2:
                            t2_hit = True
                            t2_time = c_time
                            pnl += (t2 - entry_price) * half_qty
                            state = "CLOSED_ALL_TARGETS"
                            break
                elif l <= sl:
                    sl_hit = True
                    sl_time = c_time
                    state = "CLOSED_SL"
                    pnl = -(entry_price - sl) * tot_qty
                    break
                elif h >= t2:
                    t1_hit = True
                    t2_hit = True
                    t1_time = c_time
                    t2_time = c_time
                    pnl = (t1 - entry_price) * half_qty + (t2 - entry_price) * half_qty
                    state = "CLOSED_ALL_TARGETS"
                    break
                elif h >= t1:
                    t1_hit = True
                    t1_time = c_time
                    pnl += (t1 - entry_price) * half_qty
                    state = "HALF_BOOKED"

            elif state == "HALF_BOOKED":
                if h >= t2:
                    t2_hit = True
                    t2_time = c_time
                    pnl += (t2 - entry_price) * half_qty
                    state = "CLOSED_ALL_TARGETS"
                    break
                elif l <= entry_price:
                    runner_be_hit = True
                    runner_be_time = c_time
                    # Runner stopped at cost, preserving T1 profit
                    state = "CLOSED_RUNNER_BE"
                    break

        if state == "OPEN":
            pnl = (settlement_price - entry_price) * tot_qty
            outcome = "⏱️ EXPIRED AT 3:30 PM SETTLEMENT"
            status_icon = "📉 ⏳"
        elif state == "HALF_BOOKED":
            runner_pnl = (settlement_price - entry_price) * half_qty
            pnl += runner_pnl
            outcome = "🎯 TARGET 1 HIT (+100% 2X) — RUNNER SETTLED"
            status_icon = "🥇 ✅"
        elif state == "CLOSED_ALL_TARGETS":
            outcome = "🚀 TARGET 2 HIT (MULTIBAGGER 4X+)"
            status_icon = "🌟 🚀"
        elif state == "CLOSED_RUNNER_BE":
            outcome = "🎯 TARGET 1 HIT (+100% 2X) — RUNNER TRAILED AT COST"
            status_icon = "🥇 🛡️"
        elif state == "CLOSED_SL":
            outcome = "🛑 STOP LOSS HIT (-50% RISK CAP)"
            status_icon = "🛑 ⚠️"
        else:
            outcome = "⏱️ EXPIRED AT 3:30 PM SETTLEMENT"
            status_icon = "📉 ⏳"
    elif not have_quote:
        outcome = "NO PRICE DATA"
        status_icon = "❔"
    else:
        # Fallback simulation if no candle data available
        if peak_high >= t2:
            t1_hit = True
            t2_hit = True
            outcome = "🚀 TARGET 2 HIT (MULTIBAGGER 4X+)"
            status_icon = "🌟 🚀"
            pnl = (t1 - entry_price) * half_qty + (t2 - entry_price) * half_qty
        elif peak_high >= t1:
            t1_hit = True
            outcome = "🎯 TARGET 1 HIT (+100% 2X)"
            status_icon = "🥇 ✅"
            pnl = (t1 - entry_price) * half_qty
        elif min_low <= sl:
            sl_hit = True
            outcome = "🛑 STOP LOSS HIT (-50% RISK CAP)"
            status_icon = "🛑 ⚠️"
            pnl = -(entry_price - sl) * tot_qty
        else:
            outcome = "⏱️ EXPIRED AT 3:30 PM SETTLEMENT"
            status_icon = "📉 ⏳"
            pnl = (settlement_price - entry_price) * tot_qty

    max_gain_pct = round(((peak_high - entry_price) / entry_price) * 100.0, 1) if entry_price > 0 else 0.0
    pnl_pct = round((pnl / (entry_price * tot_qty)) * 100.0, 1) if (entry_price * tot_qty) > 0 else 0.0

    return {
        "symbol": sym,
        "option_symbol": opt_sym,
        "strike": strike,
        "option_type": opt_type,
        "entry_price": entry_price,
        "t1": t1,
        "t2": t2,
        "sl": sl,
        "lot_size": lot_size,
        "recommended_qty": lots,
        "total_shares": tot_qty,
        "capital": entry_price * tot_qty,
        "peak_high": peak_high,
        "min_low": min_low,
        "settlement_price": settlement_price,
        "t1_hit": t1_hit,
        "t2_hit": t2_hit,
        "sl_hit": sl_hit,
        "runner_be_hit": runner_be_hit,
        "t1_time": t1_time,
        "t2_time": t2_time,
        "sl_time": sl_time,
        "runner_be_time": runner_be_time,
        "max_gain_pct": max_gain_pct,
        "outcome": outcome,
        "status_icon": status_icon,
        "pnl": round(pnl, 2),
        "pnl_pct": pnl_pct,
        "no_data": not candles and not have_quote,
    }


# ──────────────────────────────────────────────────────────────
# Real fills: grade what Zerodha actually executed, not the alert
# ──────────────────────────────────────────────────────────────
def _hz_option(sym: str, index: str) -> bool:
    return bool(re.match(rf"^{index}\d{{2}}[0-9A-Z]{{1,3}}\d+(\.\d+)?(CE|PE)$", str(sym).upper()))


def _order_time(o: Dict[str, Any]) -> Optional[datetime]:
    for k in ("exchange_timestamp", "order_timestamp"):
        v = o.get(k)
        if v:
            try:
                return v if isinstance(v, datetime) else datetime.fromisoformat(str(v))
            except ValueError:
                continue
    return None


def collect_real_fills(orders: List[Dict[str, Any]], index: str) -> Dict[str, Dict[str, Any]]:
    """Group today's executed index-option orders by contract: bought qty/avg/time and sold qty/avg/time."""
    out: Dict[str, Dict[str, Any]] = {}
    for o in orders or []:
        sym = o.get("tradingsymbol", "")
        if o.get("status") != "COMPLETE" or not _hz_option(sym, index):
            continue
        qty = int(o.get("filled_quantity") or o.get("quantity") or 0)
        px = float(o.get("average_price") or 0)
        if qty <= 0 or px <= 0:
            continue
        side = "buy" if o.get("transaction_type") == "BUY" else "sell"
        f = out.setdefault(sym, {"option_symbol": sym, "exchange": o.get("exchange", ""),
                                 "buy_qty": 0, "buy_value": 0.0, "buy_time": None,
                                 "sell_qty": 0, "sell_value": 0.0, "sell_time": None})
        f[f"{side}_qty"] += qty
        f[f"{side}_value"] += qty * px
        t = _order_time(o)
        if t and (f[f"{side}_time"] is None or (side == "buy" and t < f["buy_time"]) or (side == "sell" and t > f["sell_time"])):
            f[f"{side}_time"] = t
    return {k: v for k, v in out.items() if v["buy_qty"] > 0}


def evaluate_real_fill(fill: Dict[str, Any], kite: Optional[Any], instruments: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Actual result of a filled Hero-Zero trade: realised on the shares sold, the rest at the last price."""
    sym = fill["option_symbol"]
    buy_qty, sell_qty = fill["buy_qty"], min(fill["sell_qty"], fill["buy_qty"])
    entry = fill["buy_value"] / buy_qty
    sell_avg = fill["sell_value"] / fill["sell_qty"] if fill["sell_qty"] else None
    inst = next((i for i in instruments if i.get("tradingsymbol") == sym), {})
    lot = int(inst.get("lot_size") or 1)
    peak, low, last = entry, entry, entry
    if fill.get("buy_time"):
        start = _naive(fill["buy_time"]).replace(second=0, microsecond=0)
        candles = kite_minute_candles(kite, sym, inst.get("instrument_token"), start.date(), start)
        if candles:
            peak = max(float(c["high"]) for c in candles)
            low = min(float(c["low"]) for c in candles)
            last = float(candles[-1]["close"])
    open_qty = buy_qty - sell_qty
    realised = (sell_avg - entry) * sell_qty if sell_avg is not None else 0.0
    unrealised = (last - entry) * open_qty
    pnl = realised + unrealised
    if sell_qty >= buy_qty:
        outcome = f"SOLD {sell_avg:.2f}" + (f" {fill['sell_time'].strftime('%H:%M')}" if fill.get("sell_time") else "")
    elif sell_qty:
        outcome = f"PART SOLD {sell_qty}/{buy_qty}, rest at {last:.2f}"
    else:
        outcome = f"HELD TO CLOSE {last:.2f}"
    exch = fill.get("exchange") or ("BFO" if sym.startswith("SENSEX") else "NFO")
    charges = rules.option_round_trip_charges(entry, sell_avg if sell_qty else last, buy_qty, exch)
    return {
        "source": "LIVE", "symbol": "SENSEX" if sym.startswith("SENSEX") else "NIFTY",
        "option_symbol": sym, "entry_price": round(entry, 2), "fill_time": fill["buy_time"].strftime("%H:%M") if fill.get("buy_time") else None,
        "exit_price": round(sell_avg, 2) if sell_avg is not None else None, "lot_size": lot,
        "recommended_qty": buy_qty // lot if lot else buy_qty, "total_shares": buy_qty, "capital": entry * buy_qty,
        "peak_high": peak, "min_low": low, "settlement_price": last,
        "max_gain_pct": round((peak - entry) / entry * 100, 1) if entry else 0.0,
        "t1_hit": False, "t2_hit": False, "sl_hit": False, "runner_be_hit": False,
        "outcome": outcome, "pnl": round(pnl, 2), "charges": charges, "net_pnl": round(pnl - charges, 2),
        "pnl_pct": round(pnl / (entry * buy_qty) * 100, 1) if entry else 0.0,
    }


def load_day_alerts(index: str, target_date: date) -> List[Dict[str, Any]]:
    """Every distinct contract alerted for this index today, each with its own alert time (first alert wins)."""
    seen: Dict[str, Dict[str, Any]] = {}
    files = []
    for d in {ROOT / "logs", Path("logs").resolve()}:
        if d.exists():
            files.extend(d.glob(f"{index.lower()}_hero_zero_{target_date.strftime('%Y%m%d')}_*.json"))
    for f in sorted(set(files)):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("is_fallback"):
            continue
        try:
            at = datetime.fromisoformat(str(data.get("scan_time")))
        except ValueError:
            at = datetime.fromtimestamp(f.stat().st_mtime)
        for c in data.get("candidates", []):
            sym = c.get("option_symbol")
            if sym and sym not in seen:
                seen[sym] = dict(c, _alert_time=at, _gtt=bool(data.get("gtt_deployed")))
    return sorted(seen.values(), key=lambda c: c["_alert_time"])


def send_hero_zero_summary_telegram(
    evaluations: List[Dict[str, Any]],
    symbol_name: str = "SENSEX",
    scan_dt: Optional[datetime] = None,
) -> bool:
    """Format and dispatch the 03:50 PM Hero-Zero Audit Report card."""
    if not evaluations:
        print("⚠️ No evaluations to send.")
        return False

    if scan_dt is None:
        scan_dt = datetime.now()

    ok = _send_hero_zero_tg(hz_cards.render_summary(symbol_name, evaluations, scan_dt.strftime("%a %d %b %Y")))
    return ok


def main():
    parser = argparse.ArgumentParser(description="Hero-Zero Expiry 3:50 PM Performance Summary")
    parser.add_argument("--symbol", type=str, default="AUTO", choices=["AUTO", "SENSEX", "NIFTY"], help="Filter by symbol")
    parser.add_argument("--force", action="store_true", help="Bypass weekday checks")
    parser.add_argument("--dry-run", action="store_true", help="Print report locally without sending Telegram")
    parser.add_argument("--date", type=str, default=None, help="Target date YYYY-MM-DD (defaults to today)")
    args = parser.parse_args()

    target_dt = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now().date()
    weekday = target_dt.weekday()

    # Weekday check: Tuesday (1) is Nifty, Thursday (3) is Sensex
    if not args.force and weekday not in (1, 3):
        print(f"⚠️ HALT: Hero-Zero Summary only runs on Tuesdays (Nifty) or Thursdays (Sensex).")
        print("   Use --force to run on demand.")
        return

    print("==================================================================================")
    print("🏁 STAGE 10 V14.7 — HERO-ZERO 3:50 PM EXPIRY PERFORMANCE SUMMARY & AUDIT")
    print(f"📅 Target Date: {target_dt.strftime('%d-%b-%Y (%A)')}")
    print("==================================================================================")

    indices = ["NIFTY", "SENSEX"] if args.symbol == "AUTO" else [args.symbol]
    kite = get_kite_client()
    orders: List[Dict[str, Any]] = []
    if kite is not None and target_dt == datetime.now().date():
        try:
            orders = kite.orders() or []
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ Could not read today's Zerodha orders ({type(exc).__name__}); grading alerts only.")
    elif target_dt != datetime.now().date():
        print("ℹ️ Past date: Zerodha only returns today's orders, so only alerts are graded.")

    sent_any = False
    for index in indices:
        alerts = load_day_alerts(index, target_dt)
        fills = collect_real_fills(orders, index)
        if not alerts and not fills:
            print(f"ℹ️ {index}: no alerts or fills on {target_dt}.")
            continue
        instruments: List[Dict[str, Any]] = []
        if kite is not None:
            try:
                instruments = kite.instruments("BFO" if index == "SENSEX" else "NFO")
            except Exception as exc:  # noqa: BLE001
                print(f"⚠️ Could not load instruments: {type(exc).__name__}")
        evaluations = [evaluate_real_fill(f, kite, instruments) for f in fills.values()]
        if not fills and target_dt != datetime.now().date():
            # Zerodha only lists today's orders: reuse the real fills saved by that day's 15:50 run.
            saved = ROOT / "logs" / f"hero_zero_summary_{index.lower()}_{target_dt.strftime('%Y%m%d')}.json"
            if saved.exists():
                try:
                    old = json.loads(saved.read_text(encoding="utf-8")).get("evaluations", [])
                    evaluations = [e for e in old if e.get("source") == "LIVE"]
                    fills = {e["option_symbol"]: e for e in evaluations}
                except (OSError, json.JSONDecodeError, KeyError):
                    pass
        for c in alerts:
            if c["option_symbol"] in fills:
                continue  # graded on the real fill above
            ev = evaluate_candidate_performance(c, kite, c["_alert_time"], instruments)
            ev["source"] = "PAPER"
            ev["alert_time"] = c["_alert_time"].strftime("%H:%M")
            evaluations.append(ev)
        print(f"📂 {index}: {len(fills)} real fill(s), {len(evaluations) - len(fills)} alert(s) graded on paper.")

        if args.dry_run:
            for ev in evaluations:
                print(f"  [{ev['source']}] {ev['option_symbol']:<22} entry {ev['entry_price']} | pnl {ev['pnl']:+} | {ev['outcome']}")
            continue
        sent_any = send_hero_zero_summary_telegram(evaluations, symbol_name=index,
                                                   scan_dt=datetime.combine(target_dt, datetime.min.time())) or sent_any
        sum_dir = ROOT / "logs"
        sum_dir.mkdir(exist_ok=True)
        out_file = sum_dir / f"hero_zero_summary_{index.lower()}_{target_dt.strftime('%Y%m%d')}.json"
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump({"summary_date": str(target_dt), "symbol": index, "evaluations": evaluations}, f, indent=2, default=str)
        print(f"✅ Audit log saved to: {out_file}")


if __name__ == "__main__":
    main()
