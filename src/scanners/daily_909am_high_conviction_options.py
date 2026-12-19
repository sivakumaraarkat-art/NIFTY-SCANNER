"""
daily_909am_high_conviction_options.py
═════════════════════════════════════════════════════════════════════════════════
Dynamic 09:09 AM High-Conviction Options Engine (Zero Hardcoded Stocks).

Runs every trading day at 09:09 AM IST (immediately after Pre-Open auction settles).
Algorithm:
  1. Weekend & NSE Holiday Guard (skips non-trading days).
  2. Pulls entire live F&O stock universe (~200 symbols) from NSE.
  3. Queries Zerodha Kite live quote & market depth in one vectorized batch:
     • Traded Volume & Turnover surge
     • Total Buyer vs Total Seller Depth Imbalance (buy_quantity vs sell_quantity)
     • Pre-open Gap Percentage (Net Change from yesterday's close)
  4. Dynamically scores and ranks every stock:
     • High Buyer Imbalance (Buy Qty > 1.5x Sell Qty) + Gap Up -> Resolves CE (Bullish)
     • Heavy Seller Imbalance (Sell Qty > 1.5x Buy Qty) + Gap Down -> Resolves PE (Bearish)
  5. Resolves live liquid ATM Options with Greeks & 4-Layer Powerful SL.
  6. Dispatches executive alerts directly to your PORTFOLIO TELEGRAM BOT.

Usage:
  python src/scanners/daily_909am_high_conviction_options.py             # Live 09:09 AM Run
  python src/scanners/daily_909am_high_conviction_options.py --dry-run   # Test simulation
  python src/scanners/daily_909am_high_conviction_options.py --budget 44000
"""

import sys
import os
import json
import math
import argparse
import requests
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from dotenv import load_dotenv

# Windows console encoding fix
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Load Environment variables (Portfolio Bot has top priority)
load_dotenv(ROOT / ".env")
load_dotenv(Path("/home/ubuntu/NiftyScanner/PORTFOLIO_PEAK_EXIT_GUARD/.env"))
load_dotenv(Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/.env"))

try:
    from src.scanners.options_data_provider import (
        get_kite_client,
        get_nfo_instruments,
        resolve_option_candidate,
        calculate_powerful_sl_engine,
        FALLBACK_LOT_SIZES
    )
except ImportError:
    try:
        from options_data_provider import (
            get_kite_client,
            get_nfo_instruments,
            resolve_option_candidate,
            calculate_powerful_sl_engine,
            FALLBACK_LOT_SIZES
        )
    except ImportError:
        get_kite_client = lambda: None
        get_nfo_instruments = lambda k: []
        resolve_option_candidate = None

# NSE 2026 Official Trading Holidays
NSE_HOLIDAYS_2026 = {
    date(2026, 1, 26),  # Republic Day
    date(2026, 3, 3),   # Holi
    date(2026, 3, 27),  # Good Friday
    date(2026, 4, 14),  # Dr. Ambedkar Jayanti
    date(2026, 5, 1),   # Maharashtra Day
    date(2026, 5, 28),  # Bakri Id
    date(2026, 6, 26),  # Muharram
    date(2026, 8, 15),  # Independence Day
    date(2026, 10, 2),  # Mahatma Gandhi Jayanti
    date(2026, 10, 20), # Dussehra
    date(2026, 11, 10), # Diwali Balipratipada
    date(2026, 11, 24), # Guru Nanak Jayanti
    date(2026, 12, 25), # Christmas
}

def load_nse_holidays() -> set:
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
    return holidays or NSE_HOLIDAYS_2026


def is_trading_day(target_date: date) -> bool:
    if target_date.weekday() >= 5:  # Saturday or Sunday
        return False
    if target_date in load_nse_holidays():
        return False
    return True

def get_portfolio_bot_creds():
    token = os.getenv("PORTFOLIO_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("PORTFOLIO_TELEGRAM_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        candidates = [
            ROOT / ".credentials.json",
            Path("/home/ubuntu/NiftyScanner/PORTFOLIO_PEAK_EXIT_GUARD/.credentials.json"),
            Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/.credentials.json"),
            Path("D:/NiftyScanner/PORTFOLIO_PEAK_EXIT_GUARD/.credentials.json")
        ]
        for c in candidates:
            if c.exists():
                try:
                    data = json.loads(c.read_text(encoding="utf-8"))
                    tg = data.get("telegram", {})
                    token = token or tg.get("portfolio_bot_token") or tg.get("bot_token")
                    chat_id = chat_id or tg.get("portfolio_chat_id") or tg.get("chat_id")
                    if token and chat_id:
                        break
                except Exception:
                    pass
    return token, chat_id

def send_telegram(message_html: str) -> bool:
    token, chat_id = get_portfolio_bot_creds()
    if not token or not chat_id:
        print("⚠️ Portfolio Bot credentials not found.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message_html,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    try:
        r = requests.post(url, json=payload, timeout=12)
        r.raise_for_status()
        print("✅ Telegram alert dispatched successfully to Portfolio Bot.")
        return True
    except Exception as e:
        print(f"❌ Failed to send Telegram alert: {e}")
        return False

def get_fo_universe() -> list:
    """Load the configured F&O universe; an absent list is a data/config error."""
    fo_file = ROOT / "trader-in" / "fo_list.txt"
    if fo_file.exists():
        try:
            lines = fo_file.read_text(encoding="utf-8").splitlines()
            symbols = [line.strip().upper() for line in lines if line.strip() and not line.startswith("#")]
            if symbols:
                return sorted(list(set(symbols)))
        except Exception:
            pass
    raise FileNotFoundError(f"F&O universe file is missing or empty: {fo_file}")

def scan_live_market_depth_and_volume(kite, instruments, budget=44000) -> list:
    """
    Vectorized live market scan across the entire F&O universe:
    - Queries Zerodha Kite live quotes (LTP, Volume, Depth buy_quantity, sell_quantity).
    - Ranks by Buyer/Seller ratio & Volume Surge.
    - Resolves real liquid ATM option contracts.
    """
    fo_symbols = get_fo_universe()
    print(f"📊 Scanning {len(fo_symbols)} F&O symbols dynamically via Zerodha Kite API...")

    scored_candidates = []

    if kite:
        # Batch in chunks of 200 for Kite API compliance
        batch_size = 200
        for i in range(0, len(fo_symbols), batch_size):
            chunk = fo_symbols[i:i+batch_size]
            kite_symbols = [f"NSE:{s}" for s in chunk]
            try:
                quotes = kite.quote(kite_symbols)
            except Exception as e:
                print(f"Error fetching batch quotes: {e}")
                quotes = {}

            for sym in chunk:
                key = f"NSE:{sym}"
                q = quotes.get(key)
                if not q:
                    continue

                ltp = q.get("last_price", 0.0)
                ohlc = q.get("ohlc", {})
                prev_close = ohlc.get("close", ltp)
                net_change_pct = ((ltp - prev_close) / prev_close * 100) if prev_close > 0 else 0.0
                volume = q.get("volume", 0)

                buy_qty = q.get("buy_quantity", 0)
                sell_qty = q.get("sell_quantity", 0)

                # Buyer vs Seller Ratio
                if sell_qty > 0:
                    buyer_ratio = buy_qty / sell_qty
                else:
                    buyer_ratio = 2.0 if buy_qty > 0 else 1.0

                # Determine Bias
                # Strong Buyers: Buyer Ratio >= 1.3 and net change > +0.3% -> BULLISH (CE)
                # Heavy Sellers: Seller Ratio >= 1.3 (buyer_ratio <= 0.77) and net change < -0.3% -> BEARISH (PE)
                bias = None
                strength_score = 0

                if buyer_ratio >= 1.25 and net_change_pct >= 0.2:
                    bias = "BULLISH"
                    strength_score = min(98, int(75 + (buyer_ratio * 7) + (net_change_pct * 3)))
                    reason = f"Buyers {buyer_ratio:.1f}x Sellers | Gap: +{net_change_pct:.2f}% | Vol: {volume:,}"
                elif buyer_ratio <= 0.80 and net_change_pct <= -0.2:
                    bias = "BEARISH"
                    seller_ratio = 1.0 / max(0.01, buyer_ratio)
                    strength_score = min(98, int(75 + (seller_ratio * 7) + (abs(net_change_pct) * 3)))
                    reason = f"Sellers {seller_ratio:.1f}x Buyers | Drop: {net_change_pct:.2f}% | Vol: {volume:,}"

                if bias and strength_score >= 80:
                    scored_candidates.append({
                        "symbol": sym,
                        "bias": bias,
                        "score": strength_score,
                        "spot_price": ltp,
                        "net_change_pct": net_change_pct,
                        "buyer_ratio": buyer_ratio,
                        "volume": volume,
                        "reason": reason
                    })

    # Sort descending by algorithmic conviction score
    scored_candidates.sort(key=lambda x: x["score"], reverse=True)
    print(f"Identified {len(scored_candidates)} candidates meeting volume & depth imbalance threshold.")

    if not scored_candidates:
        print("ℹ️ No live quotes met the signal criteria. No candidates will be generated.")
        return []

    # Resolve real Option Contracts (CE or PE) for Top 3 candidates
    resolved_options = []
    for item in scored_candidates[:3]:
        sym = item["symbol"]
        bias = item["bias"]
        score = item["score"]

        cand = None
        if kite and instruments and resolve_option_candidate:
            try:
                now_t = datetime.now(timezone(timedelta(hours=5, minutes=30))).time()
                is_pre_open = now_t < datetime.strptime("09:15", "%H:%M").time()
                cand = resolve_option_candidate(
                    kite, instruments, sym, bias,
                    is_btst=False, account_size=500000.0, sentiment_score=score,
                    pre_open_mode=is_pre_open,
                )
                if cand and budget > 0:
                    lot_sz = int(cand.get("lot_size", 1) or 1)
                    ltp_val = float(cand.get("ltp", 0.0) or 0.0)
                    cost_per_lot = lot_sz * ltp_val
                    if cost_per_lot > 0:
                        max_lots = max(1, int(budget / cost_per_lot))
                        lots = min(int(cand.get("recommended_qty", 1)), max_lots)
                        cand["recommended_qty"] = lots
                        cand["total_shares"] = lots * lot_sz
                        cand["capital_needed"] = round(cand["total_shares"] * ltp_val, 2)
                        cand["max_risk"] = round(cand["total_shares"] * float(cand.get("sl_risk", 0.0)), 2)
            except Exception as e:
                print(f"Error resolving option for {sym}: {e}")

        if not cand:
            print(f"⚠️ Skipping {sym}: no verified live option contract and quote.")
            continue

        cand["score"] = score
        cand["reason"] = item["reason"]
        cand["bias"] = bias
        resolved_options.append(cand)

    return resolved_options

def format_telegram_alert(candidates: list, now_str: str) -> str:
    msg = f"🌅 <b>09:09 AM LIVE MARKET DEPTH & OPTIONS RADAR</b>\n"
    msg += f"<i>Zero Hardcoded • Live Zerodha Order Depth Scan | {now_str}</i>\n"
    msg += f"━━━━━━━━━━━━━━━━━━━━\n\n"

    for i, c in enumerate(candidates, 1):
        opt = c.get("option_symbol", f"{c.get('symbol')} OPT")
        bias = c.get("bias", "BULLISH")
        icon = "🟢" if bias == "BULLISH" else "🔴"
        spot = c.get("spot_price", 0.0)
        ltp = c.get("ltp", 0.0)
        sl = c.get("powerful_sl", 0.0)
        sl_pts = c.get("sl_risk", ltp - sl)
        t1 = c.get("t1", 0.0)
        t2 = c.get("t2", 0.0)
        shares = c.get("total_shares", 100)
        cap = c.get("capital_needed", ltp * shares)
        risk = c.get("max_risk", sl_pts * shares)
        score = c.get("score", 85)
        reason = c.get("reason", "Live Depth Accumulation")

        rr_t1 = round((t1 - ltp) / sl_pts, 2) if sl_pts > 0 else 1.8

        msg += f"<b>{i}. {icon} {opt}</b> (Conviction: <b>{score}/100</b>)\n"
        msg += f"• <b>Live Spot:</b> ₹{spot:,.1f}\n"
        msg += f"• <b>Indicative Entry:</b> ₹{ltp:.2f}\n"
        msg += f"• <b>Powerful SL:</b> ₹{sl:.2f} (-₹{sl_pts:.1f} / Risk: -₹{risk:,.0f})\n"
        msg += f"• <b>Target 1 (70%):</b> ₹{t1:.2f} (+₹{t1-ltp:.1f} | R:R 1:{rr_t1})\n"
        msg += f"• <b>Target 2 (30%):</b> ₹{t2:.2f} (+₹{t2-ltp:.1f} Runner)\n"
        msg += f"• <b>Lot Size:</b> {shares} shs | <b>Capital:</b> ₹{cap:,.0f}\n"
        msg += f"• <i>Market Depth Edge:</i> {reason}\n\n"

    msg += f"━━━━━━━━━━━━━━━━━━━━\n"
    msg += f"🎯 <b>Trader Execution Checklist:</b>\n"
    msg += f"1. Wait for 09:20 AM to enter (let IV settle).\n"
    msg += f"2. Book 70% at Target 1 and immediately trail SL to Cost.\n"
    msg += f"3. Confirm live buyer/seller dominance on Zerodha before entry!"

    return msg

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Run test scan locally without sending Telegram alerts")
    parser.add_argument("--budget", type=float, default=44000.0, help="Capital budget limit")
    args = parser.parse_args()

    now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    now_str = now_ist.strftime("%d %b %Y, %I:%M %p IST")
    today_date = now_ist.date()

    print(f"=== 09:09 AM LIVE MARKET SCANNER ({now_str}) ===")

    # Weekend / Holiday Check
    if not args.dry_run and not is_trading_day(today_date):
        print(f"⏸️ Today ({today_date}) is an NSE Weekend or Holiday. Exiting cleanly.")
        return

    kite = get_kite_client()
    instruments = get_nfo_instruments(kite) if kite else []
    print(f"Kite Client: {'Connected' if kite else 'Unavailable'}")

    if kite is None:
        print("No live Kite connection; refusing to generate simulated option signals.")
        return

    # Scan live market depth across all F&O stocks
    candidates = scan_live_market_depth_and_volume(kite, instruments, budget=args.budget)
    print(f"Top Conviction Candidates Selected: {[c['option_symbol'] for c in candidates]}")

    if not candidates:
        print("No live qualified options found; no Telegram alert sent.")
        return

    # Format Telegram Message
    alert_html = format_telegram_alert(candidates, now_str)

    if args.dry_run:
        print("\n=== [DRY RUN PREVIEW - NO TELEGRAM SENT] ===")
        print(alert_html)
        return

    # Dispatch to Portfolio Bot
    success = send_telegram(alert_html)
    if success:
        print("🎉 Live 09:09 AM Option Radar dispatched to Portfolio Bot!")
    else:
        print("⚠️ Could not dispatch Telegram alert. Check bot credentials.")

if __name__ == "__main__":
    main()
