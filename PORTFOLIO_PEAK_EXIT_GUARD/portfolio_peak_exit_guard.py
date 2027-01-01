"""
PORTFOLIO PEAK EXIT GUARD (reworked 20-Dec-2026)
════════════════════════════════════════════════
Daily check of every Zerodha Demat holding (NSE and BSE):
  * Status per stock: STOP HIT / DEEP LOSS, DOWNTREND / DOWNTREND / NEAR 52W HIGH, STRETCHED / WEAK / HOLD.
  * Trailing stop = 2.5 x ATR below the 60-day closing high, kept in .portfolio_stops.json, only raised,
    re-armed after a break.
  * No instruction to buy or average down; deep-loss cards show what would fit under a 5%-of-portfolio cap,
    for information only.
  * Company-name news for the last 72h with stale and quote/prediction pages removed; news never makes a trade.
  * Telegram: one combined pre-market summary, one news briefing, alerts only when a status changes.
Rules live in guard_core.py (tested in tests/test_guard_core.py).

Usage:
    python portfolio_peak_exit_guard.py --use-demat --pre-market-summary --send-telegram
    python portfolio_peak_exit_guard.py --use-demat --pre-market-news --send-telegram
    python portfolio_peak_exit_guard.py --use-demat --dry-run --pre-market-summary --pre-market-news
"""

from __future__ import annotations

import sys, io
if sys.platform == "win32":
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')
    except Exception:
        pass

import argparse
import email.utils
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
import xml.etree.ElementTree as ET

import pandas as pd
import numpy as np
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard_core as gc

try:
    from dotenv import load_dotenv
    load_dotenv()
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

DIVIDER = "──────────────────────"
STATE_FILE = Path(__file__).resolve().parent / ".portfolio_state.json"
STOP_LEDGER_FILE = Path(__file__).resolve().parent / ".portfolio_stops.json"
SENT_NEWS_FILE = STOP_LEDGER_FILE.with_name(".portfolio_news_sent.json")

# ─── ALERT MANAGEMENT CONFIGURATION ───
# Alert cooldown and rate limiting configuration
MIN_ALERT_INTERVAL_MINUTES = 60  # Minimum minutes between same symbol alerts
MAX_REQUESTS_PER_MINUTE = 180  # Kite API rate limit (leave buffer under 200)
RATE_LIMIT_DELAY = 0.33  # seconds between API calls

# Alert cooldown tracking (persisted across restarts)
ALERT_COOLDOWN_FILE = Path(__file__).resolve().parent / ".alert_cooldown.json"

# Hysteresis thresholds for RSI (prevents flip-flop)
RSI_SELL_THRESHOLD = 70      # Trigger SELL when RSI crosses UP through 70
RSI_BUYBACK_THRESHOLD = 65   # Trigger BUYBACK when RSI crosses DOWN through 65
RSI_OVERSOLD_THRESHOLD = 36  # Trigger AVERAGE when RSI crosses DOWN through 36
RSI_RECOVERY_THRESHOLD = 42  # Exit AVERAGE when RSI crosses UP through 42

# Minimum alert intervals per decision type (minutes)
MIN_ALERT_INTERVALS = {
    "SELL_100_PEAK": 240,      # 4 hours
    "SELL_50_DIP_BUYBACK": 120, # 2 hours
    "AVERAGE_BOTTOM": 240,      # 4 hours
    "PRE_RESULTS_1DAY_WARNING": 360, # 6 hours
    "SAFE_HOLD": 360,          # 6 hours
    "EXPLOSIVE_MOVE": 60,      # 1 hour
    "PRE_RESULTS_1DAY_WARNING": 360, # 6 hours
    "CONSOLIDATION": 240,      # 4 hours
}

# Session alert tracking (in-memory, reset daily)
SESSION_ALERTS = {}  # {(symbol, decision_type): last_alert_timestamp}

# API Rate limiting
API_CALL_TIMESTAMPS = []  # Track API call timestamps for rate limiting

# Pre-market news configuration
PRE_MARKET_NEWS_TIME = "09:00"  # Send pre-market news at 09:00 IST
PRE_MARKET_NEWS_SENT_TODAY = False

# Pre-market portfolio summary configuration
PRE_MARKET_SUMMARY_TIME = "09:10"  # Send concise portfolio summary at 09:10 IST (before market open)
PRE_MARKET_SUMMARY_SENT_TODAY = False

# ─── PRE-MARKET PORTFOLIO SUMMARY (CLEAN & CONCISE) ───
def _send_text(targets: list[dict], text: str) -> int:
    """Send to every target; returns how many Telegram accepted."""
    ok = 0
    for target in targets or []:
        tok, cid = target.get("bot_token"), target.get("chat_id")
        if tok and cid:
            try:
                resp = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                                     json={"chat_id": cid, "text": text, "parse_mode": "HTML",
                                           "disable_web_page_preview": True}, timeout=10)
                if resp.status_code == 200:
                    ok += 1
                else:
                    print(f"[TELEGRAM] rejected: HTTP {resp.status_code} {resp.text[:200]}")
            except Exception as e:
                print(f"[TELEGRAM] send error: {type(e).__name__}")   # the full text would contain the bot token
    return ok


def build_pre_market_summary(results: list[dict], skipped: list[str] | None = None) -> list[str]:
    total_val = sum(r.get("held_qty", 0) * r.get("ltp", 0) for r in results)
    total_cost = sum(r.get("held_qty", 0) * r.get("avg_price", 0) for r in results)
    pnl = (total_val / total_cost - 1) * 100 if total_cost > 0 else 0.0
    header = (f"📊 <b>PORTFOLIO GUARD</b>\n"
              f"📅 {datetime.now().strftime('%a %d %b · %H:%M')} · {len(results)} holdings\n"
              f"{gc.RULE}\n"
              f"▫️ Value  <b>₹{total_val:,.0f}</b>\n"
              f"▫️ P&L  <b>{pnl:+.1f}%</b>  {'🟢' if pnl >= 0 else '🔴'}")
    return gc.chunk_message(header, gc.summary_lines(results, skipped or []))


def send_pre_market_portfolio_summary(kite, results: list[dict], targets: list[dict] = None,
                                      skipped: list[str] | None = None) -> int:
    """One combined pre-market summary (split only if Telegram's length limit needs it)."""
    if not results:
        return 0
    if targets is None:
        _, _, _, _, targets = find_credentials()
    msgs = build_pre_market_summary(results, skipped)
    for m in msgs:
        _send_text(targets, m)
        time.sleep(0.3)
    return len(msgs)


def load_sent_news() -> dict:
    try:
        return json.loads(SENT_NEWS_FILE.read_text(encoding="utf-8")) if SENT_NEWS_FILE.exists() else {}
    except Exception as e:
        print(f"⚠️ Could not read the sent-news record: {e}")
        return {}


def record_sent_news(results: list[dict]) -> None:
    """Remember what was sent so the same story is not sent again (60 days)."""
    today = datetime.now(gc.IST).date()
    sent = gc.prune_sent(load_sent_news(), today)
    for r in results:
        for it in (r.get("news") or {}).get("items") or []:
            sent.setdefault(r["symbol"], []).append({"date": today.isoformat(), "title": it["title"]})
    try:
        tmp = SENT_NEWS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(sent, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(SENT_NEWS_FILE)
    except Exception as e:
        print(f"⚠️ Could not save the sent-news record: {e}")


def search_news_history(query: str) -> Optional[list]:
    """[(published, headline)] for the last 60 days, or None when Google did not answer."""
    url = ("https://news.google.com/rss/search?q=" + requests.utils.quote(f"{query} when:60d")
           + "&hl=en-IN&gl=IN&ceid=IN:en")
    for wait in (1.5, 15, 30):          # Google allows about one search a second; back off when it refuses
        time.sleep(wait)
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
            if r.status_code != 200:
                continue
            found = []
            for it in ET.fromstring(r.content).findall(".//item"):
                try:
                    found.append((email.utils.parsedate_to_datetime(it.findtext("pubDate") or ""),
                                  html.unescape((it.findtext("title") or "").rsplit(" - ", 1)[0].strip())))
                except Exception:
                    continue
            return found
        except Exception:
            continue
    return None


def send_pre_market_news_briefing(results: list[dict], targets: list[dict] = None, dry_run: bool = False) -> int:
    """Sends only stories that are really new; sends nothing when there are none.
    Returns the number of messages Telegram accepted."""
    if not results:
        return 0
    failed = [r["symbol"] for r in results if (r.get("news") or {}).get("failed")]
    if failed:
        print(f"⚠️ News search failed for {len(failed)} of {len(results)}: {', '.join(failed)}")
    count = gc.keep_new_stories(results, load_sent_news(), search_news_history,
                                log=lambda text: print(f"   skipped · {text}"))
    if count:
        messages = gc.news_messages(results)
    elif len(failed) == len(results):
        messages = ["⚠️ <b>PORTFOLIO NEWS</b>\nThe news search did not work this morning, so news was not checked."]
    else:
        print("No new stories today: nothing sent.")
        return 0
    print("\n--- next message ---\n".join(messages))
    if dry_run:
        return 0
    if targets is None:
        _, _, _, _, targets = find_credentials()
    sent = 0
    for m in messages:
        sent += _send_text(targets, m)
        time.sleep(0.3)
    if sent and count:
        record_sent_news(results)
    print(f"{'✅' if sent else '❌'} Pre-market news: {sent} message(s) accepted by Telegram.")
    return sent


def load_alert_cooldown() -> dict:
    """Load alert cooldown timestamps from file."""
    if ALERT_COOLDOWN_FILE.exists():
        try:
            with ALERT_COOLDOWN_FILE.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    return {}

def save_alert_cooldown(cooldown_data: dict):
    """Save alert cooldown timestamps to file."""
    try:
        with ALERT_COOLDOWN_FILE.open("w", encoding="utf-8") as fh:
            json.dump(cooldown_data, fh, indent=2)
    except Exception as e:
        print(f"⚠️ Could not persist alert cooldown: {e}")

def check_alert_cooldown(symbol: str, decision_type: str) -> bool:
    """Check if enough time has passed since last alert for this symbol+decision."""
    cooldown_data = load_alert_cooldown()
    key = f"{symbol}:{decision_type}"
    now = datetime.now().timestamp()

    min_interval = MIN_ALERT_INTERVALS.get(decision_type, MIN_ALERT_INTERVAL_MINUTES)
    min_interval_seconds = min_interval * 60

    last_alert = cooldown_data.get(key, 0)
    if now - last_alert >= min_interval_seconds:
        return True
    return False

def update_alert_cooldown(symbol: str, decision_type: str):
    """Update the last alert timestamp for symbol+decision."""
    cooldown_data = load_alert_cooldown()
    key = f"{symbol}:{decision_type}"
    cooldown_data[key] = datetime.now().timestamp()
    save_alert_cooldown(cooldown_data)

def check_session_alert(symbol: str, decision_type: str) -> bool:
    """Check if we've already alerted for this symbol+decision in current session."""
    key = (symbol, decision_type)
    if key in SESSION_ALERTS:
        return False
    return True

def mark_session_alert(symbol: str, decision_type: str):
    """Mark that we've alerted for this symbol+decision in current session."""
    SESSION_ALERTS[(symbol, decision_type)] = datetime.now().timestamp()

def reset_session_alerts():
    """Clear session alerts (call at start of new trading day)."""
    global SESSION_ALERTS
    SESSION_ALERTS = {}

def rate_limit_api_call():
    """Enforce API rate limiting (max 180 requests/minute)."""
    global API_CALL_TIMESTAMPS
    now = datetime.now().timestamp()
    # Remove timestamps older than 1 minute
    cutoff = now - 60
    while API_CALL_TIMESTAMPS and API_CALL_TIMESTAMPS[0] < cutoff:
        API_CALL_TIMESTAMPS.pop(0)

    if len(API_CALL_TIMESTAMPS) >= MAX_REQUESTS_PER_MINUTE:
        # Wait until we can make another request
        wait_time = (API_CALL_TIMESTAMPS[0] + 60) - datetime.now().timestamp()
        if wait_time > 0:
            time.sleep(wait_time + 0.1)

    API_CALL_TIMESTAMPS.append(datetime.now().timestamp())


# ──────────────────────────────────────────────────────────────
# 1. CREDENTIALS & KITE CLIENT
# ──────────────────────────────────────────────────────────────
def find_credentials() -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str], List[dict]]:
    """Locate Zerodha credentials and Telegram bot configurations."""
    api_key = os.getenv("KITE_API_KEY")
    access_token = os.getenv("KITE_ACCESS_TOKEN")
    bot_token = os.getenv("PORTFOLIO_TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("PORTFOLIO_TELEGRAM_CHAT_ID")
    recipients = []

    script_dir = Path(__file__).resolve().parent
    search_paths = [
        script_dir / ".credentials.json",
        Path(".credentials.json"),
        Path("../.credentials.json"),
        Path("D:/NiftyScanner/PORTFOLIO_PEAK_EXIT_GUARD/.credentials.json"),
        Path("/home/ubuntu/NiftyScanner/PORTFOLIO_PEAK_EXIT_GUARD/.credentials.json"),
        Path("/home/ubuntu/NiftyScanner/.credentials.json"),
        Path("D:/NiftyScanner/STOCK_SWING_V1_updated/.credentials.json"),
        Path("D:/NiftyScanner/.credentials.json"),
    ]

    # Dedicated Portfolio Telegram configuration from environment
    dedicated_portfolio_token = os.getenv("PORTFOLIO_TELEGRAM_BOT_TOKEN")
    dedicated_portfolio_chat_id = os.getenv("PORTFOLIO_TELEGRAM_CHAT_ID")
    if dedicated_portfolio_token and dedicated_portfolio_chat_id:
        bot_token = dedicated_portfolio_token
        chat_id = dedicated_portfolio_chat_id
        recipients = [{"name": "Portfolio Dedicated Bot", "bot_token": bot_token, "chat_id": chat_id}]

    for p in search_paths:
        if p.exists():
            try:
                with p.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
                z = data.get("zerodha", {})
                tg = data.get("telegram", {})
                if not api_key:
                    api_key = z.get("api_key")

                # If dedicated env already configured, keep it authoritative
                if not dedicated_portfolio_token:
                    # If this is the dedicated PORTFOLIO_PEAK_EXIT_GUARD .credentials.json, prioritize it
                    if "PORTFOLIO_PEAK_EXIT_GUARD" in str(p).replace("\\", "/"):
                        if tg.get("bot_token"):
                            bot_token = tg.get("bot_token")
                        if tg.get("chat_id"):
                            chat_id = tg.get("chat_id")
                        if tg.get("recipients"):
                            recipients = tg.get("recipients", [])
                    else:
                        if not bot_token:
                            bot_token = tg.get("bot_token")
                        if not chat_id:
                            chat_id = tg.get("chat_id")
                        if not recipients and "recipients" in tg:
                            recipients = tg.get("recipients", [])

                if api_key and bot_token:
                    break
            except Exception:
                pass

    if not bot_token:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not chat_id:
        chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not recipients and bot_token and chat_id:
        recipients = [{"name": "Portfolio Owner", "bot_token": bot_token, "chat_id": chat_id}]

    token_paths = [
        Path("/home/ubuntu/NiftyScanner/.kite_access_token"),
        Path("D:/NiftyScanner/.kite_access_token"),
        script_dir / ".kite_access_token",
        Path(".kite_access_token"),
        Path("../.kite_access_token"),
        Path("/home/ubuntu/NiftyScanner/PORTFOLIO_PEAK_EXIT_GUARD/.kite_access_token"),
        Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/.kite_access_token"),
        Path("D:/NiftyScanner/STOCK_SWING_V1_updated/.kite_access_token"),
        Path("D:/NiftyScanner/PORTFOLIO_PEAK_EXIT_GUARD/.kite_access_token"),
        Path("/home/ubuntu/.kite_access_token"),
    ]
    existing_tokens = [tp for tp in token_paths if tp.exists()]
    # Always prioritize the freshest generated token across all folders
    existing_tokens.sort(key=lambda tp: tp.stat().st_mtime, reverse=True)
    for tp in existing_tokens:
        try:
            with tp.open("r", encoding="utf-8") as fh:
                tok = fh.read().strip()
                if tok and not access_token:
                    access_token = tok
                    break
        except Exception:
            pass

    if not recipients and bot_token and chat_id:
        recipients = [{"name": "Portfolio Owner", "bot_token": bot_token, "chat_id": chat_id}]

    return api_key, access_token, bot_token, chat_id, recipients


def get_kite_client():
    """Create authenticated KiteConnect instance."""
    try:
        from kiteconnect import KiteConnect
    except ImportError:
        print("❌ kiteconnect package not installed. Run: pip install kiteconnect")
        return None

    api_key, access_token, _, _, _ = find_credentials()
    if not api_key or not access_token:
        print("❌ Kite API Key or Access Token not found.")
        return None

    try:
        kite = KiteConnect(api_key=api_key)
        kite.set_access_token(access_token)
        kite.profile()
        return kite
    except Exception as e:
        print(f"❌ Kite authentication failed: {e}")
        return None


# ──────────────────────────────────────────────────────────────
# 2. INSTITUTIONAL FII / DII PROFILE & SHAREHOLDING PATTERN
# ──────────────────────────────────────────────────────────────

COMPANY_NAME_MAP = {
    "COCHINSHIP": "Cochin Shipyard",
    "ELECTCAST": "Electrosteel Castings",
    "TCS": "Tata Consultancy Services",
    "RELIANCE": "Reliance Industries",
    "HDFCBANK": "HDFC Bank",
    "INFY": "Infosys",
    "COALINDIA": "Coal India",
    "ASHOKLEY": "Ashok Leyland",
    "SUZLON": "Suzlon Energy",
    "PCBL": "PCBL",
    "LODHA": "Lodha Developers",
    "IOC": "Indian Oil",
    "IRB": "IRB Infra",
    "IEX": "Indian Energy Exchange",
    "DREAMFOLKS": "Dreamfolks Services",
    "HAPPSTMNDS": "Happiest Minds",
    "BAJAJHFL": "Bajaj Housing Finance",
    "ALOKINDS": "Alok Industries",
    "EPACK": "EPACK Durable",
    "ECOSMOBLTY": "ECOS (India)",
    "IMAGICAA": "Imagicaaworld Entertainment",
    "AKSHAR": "Akshar Spintex",
    "SALASAR": "Salasar Techno Engineering",
    "GTLINFRA": "GTL Infrastructure",
    "MADHAVIPL": "Madhav Infra Projects",
    "NTPCGREEN": "NTPC Green Energy",
    "MAHACORP": "Maharashtra Corporation",
    "MISHTANN": "Mishtann Foods",
    "SAMPRE": "Sampre Nutritions",
    "STANCAP": "Standard Capital Markets",
}

# ──────────────────────────────────────────────────────────────
# 2B. ANALYST CONSENSUS, KEY TRIGGERS & EARNINGS CALENDAR
# ──────────────────────────────────────────────────────────────

BULLISH_KEYWORDS = ["order win", "profit rises", "profit jumps", "pat up", "revenue surges", "record high", "dividend", "contract", "expansion", "upgrade", "defense", "growth", "revenue up", "acquisition", "tender", "bullish", "beat estimates", "q2 profit up", "q3 profit up", "q4 profit up", "q1 profit up"]
BEARISH_KEYWORDS = ["slumps", "tumbles", "falls", "loss", "pat down", "profit declines", "downgrade", "penalty", "investigation", "probe", "delay", "debt", "sell-off", "decline", "warning", "drop", "misses estimates", "margin pressure"]

EARNINGS_BEAT_KEYWORDS = ["profit jumps", "profit rises", "pat up", "pat surges", "q2 profit up", "q3 profit up", "q4 profit up", "q1 profit up", "net profit rises", "revenue jumps", "beats estimates", "dividend declared", "strong q2", "strong q3", "strong q4"]
EARNINGS_MISS_KEYWORDS = ["profit falls", "profit drops", "loss widens", "pat falls", "margin shrinks", "misses estimates", "q2 loss", "q3 loss", "q4 loss", "net profit declines"]
EARNINGS_1DAY_ADVANCE_KEYWORDS = [
    "board meeting tomorrow", "results tomorrow", "earnings tomorrow", "board to meet tomorrow",
    "board to consider results", "board meeting on", "results date", "q2 results preview",
    "q3 results preview", "q4 results preview", "q1 results preview", "to declare results on",
    "to consider quarterly results", "financial results on", "intimation of board meeting",
    "board meeting scheduled", "ahead of q2 results", "ahead of q3 results", "ahead of q4 results",
    "ahead of q1 results", "q2 expectations", "q3 expectations", "q4 expectations", "q1 expectations",
    "results preview", "earnings preview", "q2 preview", "q3 preview", "q4 preview", "q1 preview",
    "quarterly results", "financial results", "unaudited financial results"
]

REGULATION_30_KEYWORDS = [
    "binding mou", "mou", "slump sale", "acquisition", "order win", "contract", "deal", "secures order",
    "warrant conversion", "allotment", "bonus", "dividend", "joint venture", "jv", "amalgamation", "merger"
]

def fetch_stock_news_and_earnings(symbol: str, query_name: str = "") -> dict:
    """Company-name Google News search, last 5 days (covers a long weekend; the briefing itself only shows
    stories since the last market close). Drops stale and quote/prediction pages.
    Returns headlines with tags; never a buy/sell signal."""
    query_name = query_name or COMPANY_NAME_MAP.get(symbol, symbol)
    url = ("https://news.google.com/rss/search?q=" + requests.utils.quote(f'"{query_name}" when:5d')
           + "&hl=en-IN&gl=IN&ceid=IN:en")
    items, today, failed = [], datetime.now().date(), True
    now_utc = datetime.now(timezone.utc)
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
        if r.status_code == 200:
            failed = False
            for it in ET.fromstring(r.content).findall(".//item")[:40]:
                title = html.unescape(html.unescape((it.findtext("title") or "").rsplit(" - ", 1)[0].strip()))
                src = it.find("source")
                src_host = (src.get("url", "") if src is not None else "").split("//")[-1].split("/")[0].removeprefix("www.")
                if src_host in gc.UNRELIABLE_DATE_SOURCES:
                    continue
                src_name = gc.clean_source(src.text or "") if src is not None else ""
                title = gc.repair_title(title, src_name)
                pub = it.findtext("pubDate") or ""
                try:
                    published = email.utils.parsedate_to_datetime(pub)
                    age_h = (now_utc - published).total_seconds() / 3600
                except Exception:
                    continue
                if age_h > 120 or not gc.keep_headline(title, today) or not gc.mentions_company(title, query_name, symbol):
                    continue
                if any(gc_key == title.lower() for gc_key in (x["title"].lower() for x in items)):
                    continue
                items.append({"title": title, "age_h": round(age_h, 1), "tags": gc.news_tags(title),
                              "published": published, "source": src_name})
    except Exception as e:
        print(f"⚠️ News fetch failed for {symbol}: {e}")
    results_soon = next((x["title"] for x in items if "results/board meeting" in x["tags"] and x["age_h"] <= 72), "")
    return {
        "headline": items[0]["title"] if items else "",
        "items": items,
        "results_soon": results_soon,
        "has_news": bool(items),
        "query": query_name,
        "failed": failed,
    }


# ──────────────────────────────────────────────────────────────
# 3. CORE MULTI-FACTOR PORTFOLIO & PREDICTIVE RESULTS ENGINE
# ──────────────────────────────────────────────────────────────
def analyze_stock_full_decision(kite, symbol: str, token: int, holding_info: Optional[dict] = None,
                                portfolio_value: float = 0.0, ledger: Optional[dict] = None,
                                query_name: str = "") -> dict:
    """Trend + volatility-stop check for one holding. See guard_core for the rules."""
    to_date = datetime.now()
    records = kite.historical_data(token, (to_date - timedelta(days=420)).strftime("%Y-%m-%d"),
                                   to_date.strftime("%Y-%m-%d"), "day")
    ind = gc.compute_indicators(records)
    if not ind:
        return {}
    held_qty = (holding_info.get("quantity", 0) + holding_info.get("t1_quantity", 0)) if holding_info else 0
    avg_price = float(holding_info.get("average_price", ind["close"])) if holding_info else ind["close"]
    ltp = float(holding_info.get("last_price", 0.0) or 0.0) if holding_info else 0.0
    if ltp > 0:
        ind = {**ind, "close": ltp}
    ltp = ind["close"]
    pnl_pct = (ltp / avg_price - 1) * 100 if avg_price > 0 else 0.0

    ledger = ledger if ledger is not None else {}
    stop_info = gc.update_stop(ind, ledger.get(symbol))
    ledger[symbol] = {"stop": stop_info["stop"], "last_close": ltp, "updated": to_date.strftime("%Y-%m-%d %H:%M")}
    decision = gc.classify(ind, stop_info, pnl_pct)
    icon, label = gc.STATUS[decision]

    news = fetch_stock_news_and_earnings(symbol, query_name)
    notes = []
    if decision == "STOP_HIT":
        notes.append(f"Closed below its trailing stop ₹{stop_info['broken_stop']:,.2f}. Decide whether to exit; "
                     f"the stop is re-armed at ₹{stop_info['stop']:,.2f}.")
    if decision in ("DEEP_LOSS", "DOWNTREND"):
        avg200 = f"200-day (₹{ind['ema200']:,.2f})" if ind["ema200"] == ind["ema200"] else "200-day (under 200 days of history)"
        notes.append(f"Below the 50-day (₹{ind['ema50']:,.2f}) and {avg200} averages. "
                     f"Re-check why you hold it; a cheaper price alone is not a reason to add.")
    if decision == "NEAR_PEAK":
        notes.append(f"Within {gc.NEAR_HIGH_PCT:.0f}% of its 52-week high ₹{ind['high_52w']:,.2f} and stretched "
                     f"(RSI {ind['rsi']:.0f}, {(ltp / ind['ema50'] - 1) * 100:+.0f}% vs 50-day avg).")
    if news.get("results_soon"):
        notes.append(f"Results/board meeting in the news: \"{news['results_soon'][:100]}\". Expect a gap.")
    wi = gc.what_if_add(held_qty, avg_price, ltp, portfolio_value) if decision == "DEEP_LOSS" else {}

    return {
        "symbol": symbol, "ltp": ltp, "ema20": ind["ema20"], "ema50": ind["ema50"], "ema200": ind["ema200"],
        "rsi": ind["rsi"], "atr": ind["atr"], "high_52w": ind["high_52w"], "low_52w": ind["low_52w"],
        "recent_peak": ind["high_close_60d"], "stop": stop_info["stop"], "trailing_peak_sl": stop_info["stop"],
        "held_qty": held_qty, "avg_price": avg_price, "pnl_pct": pnl_pct,
        "pnl": (ltp - avg_price) * held_qty,
        "position_pct": round(held_qty * ltp / portfolio_value * 100, 1) if portfolio_value > 0 else 0.0,
        "decision_type": decision, "action_status": f"{icon} {label}", "recommendation": " ".join(notes),
        "what_if": wi, "news": news, "is_tomorrow_results": bool(news.get("results_soon")),
        "last_session": max((d for d in (x["date"].date() for x in records) if d < to_date.date()), default=None),
        "drawdown_from_52w_high_pct": round((ind["high_52w"] - ltp) / ind["high_52w"] * 100, 1),
    }


# ──────────────────────────────────────────────────────────────
# 4. SMART STATE TRACKING & ANTI-DUPLICATE LEDGER
# ──────────────────────────────────────────────────────────────
def load_previous_state() -> dict:
    if STATE_FILE.exists():
        try:
            with STATE_FILE.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {}
    return {}

def save_current_state(state_dict: dict):
    try:
        with STATE_FILE.open("w", encoding="utf-8") as fh:
            json.dump(state_dict, fh, indent=2)
    except Exception as e:
        print(f"⚠️ Could not persist state ledger: {e}")


# ──────────────────────────────────────────────────────────────
# 5. TELEGRAM ALERT DISPATCHER (WITH ANTI-DUPLICATE SHIELD)
# ──────────────────────────────────────────────────────────────
def send_telegram_portfolio_alerts(alerts: list[dict], force_all: bool = False, is_summary_only: bool = False) -> int:
    """One combined Telegram message listing only holdings whose status changed since the last run."""
    if not alerts:
        return 0
    _, _, bot_token, chat_id, recipients = find_credentials()
    targets = recipients if recipients else ([{"bot_token": bot_token, "chat_id": chat_id}] if bot_token and chat_id else [])
    prev_state = load_previous_state()
    new_state = {a["symbol"]: {"decision_type": a["decision_type"], "action_status": a["action_status"], "ltp": a["ltp"],
                               "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")} for a in alerts}
    changed = [(a, prev_state.get(a["symbol"], {}).get("decision_type", "")) for a in alerts
               if force_all or a["decision_type"] != prev_state.get(a["symbol"], {}).get("decision_type", "")]
    save_current_state(new_state)
    if not targets:
        print("⚠️ Telegram credentials not found. Skipping alert dispatch.")
        return 0
    if is_summary_only:
        for m in build_pre_market_summary(alerts):
            _send_text(targets, m)
        return 1
    if not changed:
        print("🔕 No status changes since last scan. Nothing sent.")
        return 0
    lines = []
    for a, prev in changed:
        prev_lbl = gc.STATUS.get(prev, ("", prev or "new"))[1] if prev else "first check"
        lines.append(f"\n<b>{a['symbol']}</b>: {a['action_status']}\n<i>was: {html.escape(prev_lbl)}</i>")
        lines.append(f"₹{a['ltp']:,.2f} | P&L {a['pnl_pct']:+.1f}% | stop ₹{a['stop']:,.2f}")
        if a.get("recommendation"):
            lines.append(html.escape(a["recommendation"]))
    header = f"🛡️ <b>PORTFOLIO GUARD — {len(changed)} status change(s)</b> | {datetime.now().strftime('%I:%M %p')}"
    for m in gc.chunk_message(header, lines):
        _send_text(targets, m)
    return len(changed)


# ──────────────────────────────────────────────────────────────
# 5B. PRE-QUARTERLY RESULTS INTELLIGENCE DISPATCH
# ──────────────────────────────────────────────────────────────
def send_telegram_pre_earnings_report(alerts: list[dict], targets: list[dict] = None) -> int:
    """Holdings whose fresh news mentions results or a board meeting. Facts only, no trade instruction."""
    if targets is None:
        _, _, _, _, targets = find_credentials()
    flagged = [a for a in alerts if a.get("news", {}).get("results_soon")]
    lines = []
    for a in flagged:
        lines.append(f"\n<b>{a['symbol']}</b> — {a['action_status']}")
        lines.append(f"<i>{html.escape(a['news']['results_soon'][:150])}</i>")
        lines.append(f"₹{a['ltp']:,.2f} | P&L {a['pnl_pct']:+.1f}% | stop ₹{a['stop']:,.2f}. Results can gap the price either way.")
    if not lines:
        lines.append("No results or board meetings in your holdings' fresh news.")
    header = f"🔔 <b>RESULTS / BOARD MEETINGS AHEAD</b> | {datetime.now().strftime('%d-%b-%Y')}"
    for m in gc.chunk_message(header, lines):
        _send_text(targets, m)
    return len(flagged)


# ──────────────────────────────────────────────────────────────
# 6. SCAN CYCLE EXECUTION
# ──────────────────────────────────────────────────────────────
def load_stop_ledger() -> dict:
    try:
        return json.loads(STOP_LEDGER_FILE.read_text(encoding="utf-8")) if STOP_LEDGER_FILE.exists() else {}
    except Exception:
        return {}


def save_stop_ledger(ledger: dict) -> None:
    try:
        tmp = STOP_LEDGER_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
        tmp.replace(STOP_LEDGER_FILE)
    except Exception as e:
        print(f"⚠️ Could not save stop ledger: {e}")


def resolve_token(sym: str, exchange: str, token_map: dict) -> Optional[int]:
    """token_map: {"NSE": {sym: (token, name)}, "BSE": {...}}. Holding's own exchange first, then the other."""
    for ex in ([exchange] if exchange else []) + ["NSE", "BSE"]:
        hit = token_map.get(ex, {}).get(sym)
        if hit:
            return hit[0]
    return None


def execute_scan_cycle(kite, token_map: dict, args) -> list[dict]:
    """Runs a single pass across Demat equity holdings (NSE and BSE)."""
    holdings_dict = {}
    if args.use_demat:
        try:
            for h in kite.holdings():
                if h.get("tradingsymbol") and (h.get("quantity", 0) + h.get("t1_quantity", 0)) > 0:
                    holdings_dict[h["tradingsymbol"]] = h
        except Exception as e:
            print(f"⚠️ Could not fetch Demat holdings: {e}. Falling back to --symbols.")
    symbols = list(holdings_dict) or [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    portfolio_value = sum((h.get("quantity", 0) + h.get("t1_quantity", 0)) * float(h.get("last_price", 0) or 0)
                          for h in holdings_dict.values())
    ledger = load_stop_ledger()
    results, skipped = [], []
    for sym in symbols:
        h = holdings_dict.get(sym)
        token = resolve_token(sym, (h or {}).get("exchange", ""), token_map)
        if not token:
            skipped.append(sym)
            continue
        name = next((token_map[ex][sym][1] for ex in ("NSE", "BSE") if sym in token_map.get(ex, {})), "")
        try:
            data = analyze_stock_full_decision(kite, sym, token, h, portfolio_value, ledger,
                                               gc.company_query_name(sym, COMPANY_NAME_MAP, name))
            if data:
                results.append(data)
            else:
                skipped.append(sym)
        except Exception as e:
            print(f"⚠️ Error analyzing {sym}: {e}")
            skipped.append(sym)
    if not getattr(args, "dry_run", False):
        save_stop_ledger(ledger)
    args._skipped = skipped
    return results


# ──────────────────────────────────────────────────────────────
# 7. CONTINUOUS SENTINEL LOOP (09:15 AM - 03:30 PM IST)
# ──────────────────────────────────────────────────────────────
def run_continuous_sentinel(kite, token_map: dict, args):
    """
    Continuous real-time sentinel running during market hours (09:15 AM - 03:30 PM IST).
    Checks Demat holdings every `interval` minutes.
    - 100% silent unless a stock state changes, explosive move coiled, or 1-day earnings announced!
    - Sends 1 summary at 03:15 PM pre-closing.
    """
    interval_sec = max(60, int(args.interval * 60))
    print("\n" + "=" * 100)
    print(f"🔄 CONTINUOUS PORTFOLIO SENTINEL ACTIVATED (Polling every {args.interval} minutes)".center(100))
    print("=" * 100)
    print("• Monitoring Hours: 09:15 AM to 03:30 PM IST")
    print("• Zero-Spam Shield: Active (Silent unless an action state changes)")
    print("• 1-Day Pre-Earnings Warning: Active")
    print("• Institutional Flow & Move Detector: Active")
    print("• Pre-Closing Summary: Scheduled at 03:15 PM IST")
    print("• Press Ctrl+C at any time to exit gracefully.\n")

    summary_sent_today = False

    while True:
        now = datetime.now()
        current_time_str = now.strftime("%H:%M")
        now_dt_time = now.time()

        market_open_time = datetime.strptime("09:15", "%H:%M").time()
        market_close_time = datetime.strptime("15:30", "%H:%M").time()
        pre_closing_time = datetime.strptime("15:15", "%H:%M").time()

        is_weekday = now.weekday() < 5

        if is_weekday:
            if now_dt_time < market_open_time:
                wait_min = (datetime.combine(now.date(), market_open_time) - now).total_seconds() / 60
                print(f"[{now.strftime('%I:%M %p')}] ⏳ Market opens at 09:15 AM IST. Sleeping for {wait_min:.0f} mins...")
                time.sleep(min(300, max(60, int(wait_min * 60))))
                continue

            if now_dt_time > market_close_time:
                print(f"[{now.strftime('%I:%M %p')}] 🏁 Market session closed for today (03:30 PM IST reached).")
                print("✅ Sentinel exiting cleanly. Crontab will restart fresh at 09:15 AM tomorrow.\n")
                break
        else:
            print(f"[{now.strftime('%I:%M %p')}] 🏖️ Weekend detected. Sentinel exiting cleanly.\n")
            break

        # Run Scan Cycle
        print(f"[{now.strftime('%I:%M %p IST')}] 🔍 Scanning Demat portfolio for state shifts, institutional flow & earnings triggers...")
        try:
            results = execute_scan_cycle(kite, token_map, args)
            if results:
                if now_dt_time >= pre_closing_time and not summary_sent_today:
                    print(f"[{now.strftime('%I:%M %p')}] 🕒 3:15 PM Pre-Closing Window reached. Sending daily audit summary...")
                    send_telegram_portfolio_alerts(results, is_summary_only=True)
                    summary_sent_today = True
                else:
                    cards_sent = send_telegram_portfolio_alerts(results, force_all=False)
                    if cards_sent > 0:
                        print(f"[{now.strftime('%I:%M %p')}] 🚨 Dispatched {cards_sent} action alert cards to Telegram.")
                    else:
                        print(f"[{now.strftime('%I:%M %p')}] 🔕 All {len(results)} holdings stable. No state change.")
        except Exception as e:
            print(f"[{now.strftime('%I:%M %p')}] ⚠️ Scan cycle error: {e}")

        print(f"💤 Sleeping for {args.interval} minutes until next cycle...\n")
        time.sleep(interval_sec)


# ──────────────────────────────────────────────────────────────
# 8. MAIN CLI INTERFACE
# ──────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Portfolio Peak Exhaustion & Profit Protection Guard")
    parser.add_argument(
        "--symbols",
        type=str,
        default="COCHINSHIP,ELECTCAST,TCS,RELIANCE,HDFCBANK",
        help="Comma-separated symbols to scan",
    )
    parser.add_argument(
        "--use-demat",
        action="store_true",
        help="Scan all active equity holdings from your Zerodha Demat account automatically",
    )
    parser.add_argument(
        "--send-telegram",
        action="store_true",
        help="Dispatch peak exit, averaging, and news alert cards to Telegram",
    )
    parser.add_argument(
        "--force-all",
        action="store_true",
        help="Force send cards for all stocks regardless of state changes",
    )
    parser.add_argument(
        "--tomorrow-results",
        action="store_true",
        help="Send Tomorrow Results & Analyst Analysis card to Telegram",
    )
    parser.add_argument(
        "--pre-earnings",
        action="store_true",
        help="Send Pre-Quarterly Results Report to Telegram",
    )
    parser.add_argument(
        "--pre-market-summary",
        action="store_true",
        help="Dispatch concise pre-market live SL/Target/Avg/Action summary to Telegram (09:10 AM IST)",
    )
    parser.add_argument(
        "--pre-market-news",
        action="store_true",
        help="Dispatch pre-market corporate news & regulatory filings briefing to Telegram (08:45 AM IST)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print scan results and levels to console without dispatching to Telegram",
    )
    parser.add_argument(
        "--continuous",
        action="store_true",
        help="Run continuously from 09:15 AM to 03:30 PM IST during market hours",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=15.0,
        help="Scan interval in minutes for continuous mode (default: 15 minutes)",
    )
    args = parser.parse_args()

    print("\n" + "=" * 100)
    print("🛡️  PORTFOLIO PEAK EXIT GUARD — trend, volatility stops & fresh news".center(100))
    print("=" * 100)
    print(f"📅 Timestamp: {datetime.now().strftime('%d-%b-%Y %I:%M %p IST')}")

    kite = get_kite_client()
    if not kite:
        print("❌ Could not connect to Zerodha Kite Connect.")
        return

    print("✅ Connected to Zerodha Kite Connect successfully.")

    token_map = {}
    for ex in ("NSE", "BSE"):
        try:
            token_map[ex] = {i["tradingsymbol"]: (i["instrument_token"], i.get("name") or "")
                             for i in kite.instruments(ex) if i.get("segment") == ex}
        except Exception as e:
            print(f"⚠️ Could not load {ex} instruments: {e}")

    if args.continuous:
        try:
            run_continuous_sentinel(kite, token_map, args)
        except KeyboardInterrupt:
            print("\n🛑 Continuous Sentinel stopped by user.")
        return

    # Single Scan Mode
    results = execute_scan_cycle(kite, token_map, args)
    if not results:
        print("No stock data returned.")
        return

    skipped = getattr(args, "_skipped", [])
    print(f"\n{'SYMBOL':<12} | {'LTP':>9} | {'P&L':>7} | {'STOP':>9} | {'50-DMA':>9} | {'RSI':>4} | STATUS")
    print("-" * 110)
    for r in results:
        print(f"{r['symbol']:<12} | {r['ltp']:>9.2f} | {r['pnl_pct']:>+6.1f}% | {r['stop']:>9.2f} | {r['ema50']:>9.2f} | {r['rsi']:>4.0f} | {r['action_status']}")
        if r.get("recommendation"):
            print(f"{'':<14}{r['recommendation']}")
        if r.get("what_if"):
            w = r["what_if"]
            print(f"{'':<14}(info) position {w['position_pct']}% of portfolio; room under {w['cap_pct']:.0f}% cap: "
                  f"{w['room_qty']} sh (₹{w['room_value']:,.0f}) -> avg ₹{w['new_avg']:,.2f}")
    if skipped:
        print(f"\n❔ Not analysed (no token / history): {', '.join(skipped)}")

    if args.pre_market_news:
        print("\n=== NEWS BRIEFING (Telegram text) ===")
        send_pre_market_news_briefing(results, dry_run=args.dry_run or not args.send_telegram)

    if args.pre_market_summary:
        print("\n=== PRE-MARKET SUMMARY (Telegram text) ===")
        for m in build_pre_market_summary(results, skipped):
            print(m)
        if args.send_telegram and not args.dry_run:
            sent = send_pre_market_portfolio_summary(kite, results, skipped=skipped)
            print(f"✅ Sent pre-market summary to Telegram ({sent} message(s)).")

    if args.send_telegram and not args.dry_run and not args.pre_market_summary and not args.pre_market_news:
        print("\n[*] Evaluating state changes and dispatching to Telegram (@Zerodhaportfoliopro_bot)...")
        send_telegram_portfolio_alerts(results, force_all=args.force_all)
        print("✅ Telegram notification handled successfully!")

    if (args.tomorrow_results or args.pre_earnings) and not args.dry_run:
        print("\n[*] Dispatching Tomorrow Results & Analyst Analysis to Telegram (@Zerodhaportfoliopro_bot)...")
        sent = send_telegram_pre_earnings_report(results)
        print(f"✅ Dispatched {sent} Tomorrow Results & Analyst Analysis cards to Telegram!")

    print("\n" + "=" * 100 + "\n")


if __name__ == "__main__":
    main()
