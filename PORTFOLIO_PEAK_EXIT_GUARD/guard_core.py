"""
guard_core.py — decision logic for the Portfolio Peak Exit Guard (rewritten 20-Dec-2026).

What changed and why (review of 20-Dec-2026):
  * No instruction to average down. Deep-loss cards show, for information only, how many shares would fit
    under a per-stock cap of the portfolio (MAX_POSITION_PCT) and what that would do to the average.
  * "Peak" labels only near the 52-week high. A stock 80% below its cost is not at a peak.
  * Stops come from each stock's volatility (2.5 x ATR below the 60-day closing high), are kept in a ledger,
    only ever move up while the stock is above them, and re-arm after a break. No fixed +/-8% levels.
  * News never produces a buy or sell. Stale headlines (an old quarter, a past date) and quote/prediction
    pages are dropped. The query uses the company name only.
"""
from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

ATR_MULT = 2.5
STOP_LOOKBACK_DAYS = 60
NEAR_HIGH_PCT = 10.0          # "near peak" = within 10% of the 52-week high
EXTENDED_ABOVE_EMA50 = 1.20   # 20% above the 50-day average = stretched
DEEP_LOSS_PCT = -30.0
MAX_POSITION_PCT = 5.0        # info-only cap for any "what if I add" maths

# decision_type -> (icon, label). Order of the summary follows this dict.
STATUS = {
    "STOP_HIT":     ("🔴", "STOP HIT — review exit"),
    "DEEP_LOSS":    ("🟠", "DEEP LOSS, DOWNTREND — review thesis"),
    "DOWNTREND":    ("🟠", "DOWNTREND — below 50 & 200-day avg"),
    "NEAR_PEAK":    ("🟡", "NEAR 52W HIGH, STRETCHED — consider booking part"),
    "WEAK":         ("⚪", "WEAK — below 50-day avg, watch"),
    "HOLD":         ("🟢", "HOLD — trend up"),
    "NO_DATA":      ("❔", "NO PRICE HISTORY"),
}


# ──────────────────────────────────────────────────────────────
# Indicators
# ──────────────────────────────────────────────────────────────
def compute_indicators(records: List[Dict[str, Any]]) -> Optional[Dict[str, float]]:
    """Daily candles -> indicator snapshot. Needs >= 30 bars; EMA200 only reported with >= 200 bars."""
    if not records or len(records) < 30:
        return None
    df = pd.DataFrame(records)
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    ema50 = close.ewm(span=50, adjust=False).mean()
    ema200 = close.ewm(span=200, adjust=False).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    tr = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    last = len(df) - 1
    return {
        "close": float(close.iloc[-1]),
        "prev_close": float(close.iloc[-2]),
        "ema20": float(close.ewm(span=20, adjust=False).mean().iloc[-1]),
        "ema50": float(ema50.iloc[-1]),
        "ema200": float(ema200.iloc[-1]) if len(df) >= 200 else float("nan"),
        "rsi": float(rsi.iloc[-1]) if not np.isnan(rsi.iloc[-1]) else 50.0,
        "atr": float(atr.iloc[-1]) if not np.isnan(atr.iloc[-1]) else float(close.iloc[-1]) * 0.03,
        "high_close_60d": float(close.tail(STOP_LOOKBACK_DAYS).max()),
        "high_52w": float(high.tail(250).max()),
        "low_52w": float(low.tail(250).min()),
        "bars": float(last + 1),
    }


# ──────────────────────────────────────────────────────────────
# Trailing-stop ledger
# ──────────────────────────────────────────────────────────────
def update_stop(ind: Dict[str, float], prev: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the new ledger entry and whether the stop was freshly broken.

    candidate = highest close of the last 60 days - 2.5 x ATR.
    * no ledger yet          -> stop = candidate, no break reported
    * close >= previous stop -> stop = max(previous stop, candidate)   (only moves up)
    * close <  previous stop and the last recorded close was above it -> FRESH BREAK; re-arm
    * close <  previous stop and it was already below                 -> re-arm, no new break
    Arming (first time / re-arm) uses the candidate when it is below the close, else close - 2.5 x ATR.
    """
    candidate = round(ind["high_close_60d"] - ATR_MULT * ind["atr"], 2)
    close = ind["close"]
    # a stop must sit below the price it protects: if the 60-day level is at/above the close, arm it
    # 2.5 x ATR below the close instead (stock already fallen; otherwise it would "break" every day)
    armed = candidate if candidate < close else round(close - ATR_MULT * ind["atr"], 2)
    if not prev or "stop" not in prev:
        return {"stop": armed, "last_close": close, "fresh_break": False, "broken_stop": None}
    p_stop = float(prev["stop"])
    p_close = float(prev.get("last_close", close))
    if close >= p_stop:
        return {"stop": max(p_stop, candidate), "last_close": close, "fresh_break": False, "broken_stop": None}
    fresh = p_close >= p_stop
    return {"stop": armed, "last_close": close, "fresh_break": fresh, "broken_stop": p_stop if fresh else None}


# ──────────────────────────────────────────────────────────────
# Classification
# ──────────────────────────────────────────────────────────────
def classify(ind: Dict[str, float], stop_info: Dict[str, Any], pnl_pct: float) -> str:
    close, ema50, ema200 = ind["close"], ind["ema50"], ind["ema200"]
    has200 = not np.isnan(ema200)
    if stop_info.get("fresh_break"):
        return "STOP_HIT"
    below_both = close < ema50 and (close < ema200 if has200 else True)
    if below_both and (ema50 < ema200 if has200 else True):
        return "DEEP_LOSS" if pnl_pct <= DEEP_LOSS_PCT else "DOWNTREND"
    off_high = (ind["high_52w"] - close) / ind["high_52w"] * 100 if ind["high_52w"] > 0 else 100.0
    if off_high <= NEAR_HIGH_PCT and (ind["rsi"] >= 70 or close >= ema50 * EXTENDED_ABOVE_EMA50):
        return "NEAR_PEAK"
    if close >= ema50:
        return "HOLD"
    return "WEAK"


def what_if_add(held_qty: float, avg_price: float, ltp: float, portfolio_value: float,
                cap_pct: float = MAX_POSITION_PCT) -> Dict[str, Any]:
    """Information only: room under the per-stock cap and the average that buying it would give."""
    pos_value = held_qty * ltp
    pos_pct = pos_value / portfolio_value * 100 if portfolio_value > 0 else 0.0
    room_value = max(0.0, portfolio_value * cap_pct / 100 - pos_value)
    room_qty = int(room_value // ltp) if ltp > 0 else 0
    new_avg = ((held_qty * avg_price) + room_qty * ltp) / (held_qty + room_qty) if (held_qty + room_qty) > 0 else avg_price
    return {"position_pct": round(pos_pct, 1), "cap_pct": cap_pct, "room_qty": room_qty,
            "room_value": round(room_qty * ltp, 2), "new_avg": round(new_avg, 2)}


# ──────────────────────────────────────────────────────────────
# News filtering
# ──────────────────────────────────────────────────────────────
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
JUNK_TITLE = re.compile(
    r"share price today|stock price today|price prediction|option chain|trader analysis|investor analysis|"
    r"seasonal returns|live quote|stock price & chart|stock price and chart|share price live|earnings date, reports|"
    r"dividend history|technical analysis today|stock price, news|quote, chart|price forecast|should you buy|"
    r"share price news and|penny stocks under|best .{0,20}stocks (?:under|for)|\)\s*-\s*stock analysis|"
    # quote pages, tip lists and Q&A columns (seen in the 21-Dec-2026 briefing)
    r"share price\s*$|stocks? to (?:buy|sell|trade)|buy, sell or hold|top stocks|price targets?\b|investingpro|^tech query|"
    r"corporate actions: latest|"
    # year-end recaps and quote pages (seen in the 28 to 30-Dec-2026 briefings)
    r"\brewind\b|year in review|year[- ]ender|\brecap\b|market cap\s*[–-]|interactive stock chart|"
    r"insider ownership and holdings|^live .*technical analysis", re.I)

# Publishers seen re-dating months-old filings as new (20-Dec-2026 check: a Nov-2023 order, June toll data,
# Q1 results and a 2-Dec CCI approval all came back as "last 24h").
UNRELIABLE_DATE_SOURCES = {"scanx.trade", "youtube.com", "m.youtube.com"}   # YouTube: tip videos, not news


def quarter_end(q: int, fy2: int) -> date:
    """Indian FY: Q1 = Apr-Jun of FY start year. FY27 = Apr-2026..Mar-2027."""
    start_year = 2000 + fy2 - 1
    return {1: date(start_year, 6, 30), 2: date(start_year, 9, 30),
            3: date(start_year, 12, 31), 4: date(start_year + 1, 3, 31)}[q]


def is_stale_headline(title: str, today: date) -> bool:
    """True when the headline itself names an old quarter or a date well in the past."""
    t = title or ""
    for q, fy in re.findall(r"\bQ([1-4])\s*-?\s*FY\s*'?(\d{2})\b", t, re.I):
        if today > quarter_end(int(q), int(fy)) + timedelta(days=75):
            return True
    # "Q2 results" with no year: old unless that quarter ended in the last 75 days or ends within 45 days
    for q in re.findall(r"\bQ([1-4])\b(?!\s*-?\s*FY)", t, re.I):
        month, day = {1: (6, 30), 2: (9, 30), 3: (12, 31), 4: (3, 31)}[int(q)]
        if not any(-45 <= (today - date(today.year + dy, month, day)).days <= 75 for dy in (-1, 0, 1)):
            return True
    for d, mon in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b", t, re.I) + \
            [(d, m) for m, d in re.findall(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\b", t, re.I)]:
        try:
            dt = date(today.year, _MONTHS[mon[:3].lower()], int(d))
        except ValueError:
            continue
        age = (today - dt).days
        if 20 <= age <= 300:
            return True
    return False


def keep_headline(title: str, today: date) -> bool:
    return bool(title) and not JUNK_TITLE.search(title) and not is_stale_headline(title, today)


RESULTS_SOON = re.compile(r"board meeting (?:on|tomorrow|scheduled)|to consider (?:quarterly |financial |unaudited )?results|"
                          r"results (?:tomorrow|on|date)|board to (?:meet|consider)|intimation of board meeting", re.I)
NEG_WORDS = re.compile(r"\b(?:disaster|tragedy|fatal|accident|fraud|probe|raid|penalty|default|insolvency|nclt|downgrade|resigns?|breach|loss widens|"
                       r"profit falls|plunges?|slumps?|tumbles?|sebi order|show cause)\b", re.I)


GENERIC_NAME_WORDS = {"india", "indian", "the", "ltd", "limited", "energy", "services", "infra", "infrastructure",
                      "industries", "corporation", "corp", "company", "projects", "capital", "markets", "foods",
                      "green", "power", "bank", "finance", "housing", "coal", "gail", "oil", "ashok", "standard",
                      "maharashtra", "gujarat", "tamil", "bharat", "national", "global", "new"}


def company_key(name: str) -> str:
    """The part of a company name a headline must contain: its first distinctive word, or the first two
    words when the first is short/generic ("Coal India", "Ashok Leyland", "Indian Oil")."""
    words = [w for w in re.split(r"\s+", name.strip()) if w]
    if not words:
        return ""
    if len(words) >= 2 and (len(words[0]) < 6 or words[0].lower() in GENERIC_NAME_WORDS):
        return f"{words[0]} {words[1]}"
    return words[0]


def mentions_company(title: str, name: str, symbol: str = "") -> bool:
    key = company_key(name)
    # prefix match allowed ("IRB Infra" -> "IRB Infrastructure"), except a short single word ("ECOS" != "ecosystem")
    tail = r"(?!\w)" if (" " not in key and len(key) < 6) else ""
    if key and re.search(r"(?<!\w)" + re.escape(key) + tail, title, re.I):
        return True
    return bool(symbol) and len(symbol) >= 4 and re.search(r"(?<![\w+])" + re.escape(symbol) + r"(?!\w)", title) is not None


def news_tags(title: str) -> List[str]:
    tags = []
    if RESULTS_SOON.search(title):
        tags.append("results/board meeting")
    if NEG_WORDS.search(title):
        tags.append("risk")
    if re.search(r"\b(?:dividend|bonus|split|buyback|record date)\b", title, re.I):
        tags.append("corporate action")
    return tags


def company_query_name(symbol: str, name_map: Dict[str, str], kite_name: str = "") -> str:
    if symbol in name_map:
        return name_map[symbol]
    n = re.sub(r"\b(?:LTD|LIMITED|LT|L)\.?$", "", (kite_name or "").strip(), flags=re.I).strip()
    return n.title() if n else symbol


# ──────────────────────────────────────────────────────────────
# Telegram text
# ──────────────────────────────────────────────────────────────
RULE = "━" * 18
IST = timezone(timedelta(hours=5, minutes=30))

# tag that decides the section -> (icon, heading); most important first
NEWS_SECTIONS = [
    ("risk", "⚠️", "RISK — CHECK FIRST"),
    ("results/board meeting", "📅", "RESULTS / BOARD MEETING"),
    ("corporate action", "💰", "DIVIDEND / BONUS / SPLIT"),
    (None, "📰", "OTHER COMPANY NEWS"),
]
MAX_NEWS_PER_STOCK = 2
_SAME_STORY_SKIP = {"the", "and", "for", "with", "from", "this", "that", "its", "key", "details", "check", "new",
                    "limited", "ltd", "nse", "bse", "2026", "2027", "dec", "december"}


def clip(text: str, limit: int = 120) -> str:
    """Shorten at a word boundary, never in the middle of a word."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-–—|") + "…"


def clean_source(name: str) -> str:
    """Some feeds give a web address as the publisher name."""
    return re.sub(r"^(?:https?://)?(?:www\.)?", "", (name or "").strip()).rstrip("/")


def repair_title(title: str, source: str) -> str:
    """Economic Times titles reach Google News already cut at about 105 characters, often mid-word."""
    if "economic times" in (source or "").lower() and len(title) >= 100 and title[-1] not in ".?!…":
        return title.rsplit(" ", 1)[0].rstrip(" ,;:-–—|") + "…"
    return title


def _news_rank(tags: List[str]) -> int:
    order = [key for key, _, _ in NEWS_SECTIONS]
    return min([order.index(t) for t in tags if t in order] or [len(order)])


def news_time(published: Optional[datetime], now: datetime) -> str:
    """'Today, 21 Dec · 07:10' in IST; the date is always shown."""
    if published is None:
        return "date not given"
    p, n = published.astimezone(IST), now.astimezone(IST)
    days = (n.date() - p.date()).days
    day = {0: "Today", 1: "Yesterday"}.get(days, p.strftime("%a"))
    return f"{day}, {p.strftime('%d %b · %H:%M')}"


def _story_words(title: str, name: str) -> set:
    skip = _SAME_STORY_SKIP | set(re.findall(r"[a-z0-9]+", name.lower()))
    return {w[:6] for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 2 and w not in skip}


def pick_news(items: List[Dict[str, Any]], name: str = "", limit: int = MAX_NEWS_PER_STOCK) -> List[Dict[str, Any]]:
    """Risk, then board meetings, then corporate actions, then the newest; the same story from several publishers is kept once."""
    kept, seen = [], []
    for it in sorted(items, key=lambda x: (_news_rank(x.get("tags", [])), x.get("age_h", 999))):
        words = _story_words(it["title"], name)
        if any(words and w and len(words & w) / min(len(words), len(w)) >= 0.5 for w in seen):
            continue
        seen.append(words)
        kept.append(it)
    return kept[:limit]


def last_market_close(results: List[Dict[str, Any]], now: datetime) -> datetime:
    """15:30 IST on the last completed trading day: from the holdings' daily candles (so holidays are
    handled), else the previous weekday."""
    today = now.astimezone(IST).date()
    days = [r["last_session"] for r in results if r.get("last_session") and r["last_session"] < today]
    if days:
        day = max(days)
    else:
        day = today - timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    return datetime(day.year, day.month, day.day, 15, 30, tzinfo=IST)


# ── old stories that come back with a new date (30-Dec-2026: an 11-Nov Cochin Shipyard contract was sent as new) ──
SENT_KEEP_DAYS = 60
PRICE_STORY = re.compile(r"52[- ]?week|(?:shares?|stock) (?:price )?(?:climb|jump|fall|fell|rise|rose|slip|slid|surge|drop|gain|rall|hit|soar|sink|down|up\b)|"
                         r"(?:upper|lower) circuit|material price movement", re.I)
_LAST_DAY = re.compile(r"last (?:day|date|chance)|ex-(?:dividend|date|bonus|split)|record date", re.I)
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# words too common in company headlines to show that two stories are the same one
_COMMON_WORDS = {"crore", "crores", "lakh", "shares", "share", "stock", "stocks", "price", "order", "orders", "wins",
                 "bags", "secures", "signs", "company", "india", "indian", "worth", "after", "has", "have", "will",
                 "are", "was", "per", "over", "across", "more", "than", "rs", "inr", "today", "news"}


def _title_dates(title: str, today: date) -> List[date]:
    found = [(d, m) for d, m in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + _MON + r"\b", title, re.I)] + \
            [(d, m) for m, d in re.findall(r"\b" + _MON + r"\.?\s+(\d{1,2})\b", title, re.I)]
    out = []
    for d, m in found:
        options = []
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                options.append(date(year, _MONTHS[m[:3].lower()], int(d)))
            except ValueError:
                pass
        if options:
            out.append(min(options, key=lambda x: abs((x - today).days)))
    return out


def deadline_passed(title: str, today: date) -> bool:
    """"Dec. 29 is the last day to buy", read on 30 Dec. Any date still ahead keeps the headline."""
    dates = _title_dates(title, today) if _LAST_DAY.search(title) else []
    return bool(dates) and max(dates) < today


def _numbers(title: str) -> set:
    """Amounts in a headline, without years, dates and quarter names."""
    t = re.sub(r"\b\d{1,2}(?:st|nd|rd|th)?\s+" + _MON + r"\b|\b" + _MON + r"\.?\s+\d{1,2}\b|\b(?:FY|Q)\s*'?\d+|\b20\d\d\b",
               " ", title.replace(",", ""), flags=re.I)
    return {float(n) for n in re.findall(r"(?<![\w.])\d+(?:\.\d+)?", t)}


def same_story(a: str, b: str, name: str = "") -> bool:
    """True when headline a (the new one) reports the same event as b in different words. Different amounts, quarters or
    months mean different events ("Rs 320 crore order" is not "Rs 500 crore order")."""
    if " ".join(a.lower().split()) == " ".join(b.lower().split()):
        return True
    for pattern in (r"\bQ([1-4])\b", r"\b" + _MON + r"\b"):
        x, y = ({v.lower() for v in re.findall(pattern, t, re.I)} for t in (a, b))
        if x and y and not x & y:
            return False
    na, nb = _numbers(a), _numbers(b)
    if na and nb and not any(abs(x - y) <= 0.02 * max(x, y) for x in na for y in nb):
        return False
    common = {w[:6] for w in _COMMON_WORDS}
    wa, wb = _story_words(a, name) - common, _story_words(b, name) - common
    shared = len(wa & wb)
    # an amount the older headline did not have may be a real update: then most of the new headline must match
    size = len(wa) if na and not nb else min(len(wa), len(wb))
    return shared >= 3 and shared / size >= 0.5


def history_query(title: str, name: str) -> str:
    """Search text for one story: the company name and the headline's most telling words, names and numbers first."""
    skip = _SAME_STORY_SKIP | _COMMON_WORDS | set(re.findall(r"[a-z0-9]+", name.lower()))
    words = [w for w in re.findall(r"[^\W_][\w.]*", title.replace(",", "")) if len(w) > 2 and w.lower().strip(".") not in skip]
    ranked = sorted(range(len(words)), key=lambda i: (not (words[i].isupper() or words[i][0].isdigit()),
                                                      not words[i][0].isupper(), -len(words[i])))[:4]
    return " ".join([f'"{name}"'] + [words[i].strip(".") for i in sorted(ranked)])


def prune_sent(sent: Dict[str, List[Dict[str, str]]], today: date) -> Dict[str, List[Dict[str, str]]]:
    oldest = (today - timedelta(days=SENT_KEEP_DAYS)).isoformat()
    kept = {sym: [x for x in rows if x.get("date", "") >= oldest] for sym, rows in sent.items()}
    return {sym: rows for sym, rows in kept.items() if rows}


def keep_new_stories(results: List[Dict[str, Any]], sent: Dict[str, List[Dict[str, str]]], search_history,
                     now: Optional[datetime] = None, log=lambda text: None) -> int:
    """Leaves only genuinely new stories in each holding's news; returns how many are left.
    A story is old if it was sent before, or if search_history(query) shows it was already out before the
    previous morning's briefing (08:45 on the last trading day). search_history returns [(published, title)],
    or None when the search failed: the story is then kept and marked "age not checked"."""
    now = (now or datetime.now(IST)).astimezone(IST)
    today, since = now.date(), last_market_close(results, now)
    cutoff = since.replace(hour=8, minute=45)
    total = 0
    for r in results:
        news, sym = r.get("news") or {}, r["symbol"]
        name = news.get("query", "") or sym
        fresh = [it for it in news.get("items") or [] if it.get("published") and it["published"] >= since]
        kept, price_seen = [], False
        for it in pick_news(fresh, f"{name} {sym}", limit=6):
            if len(kept) == MAX_NEWS_PER_STOCK:
                break
            title, is_price = it["title"], bool(PRICE_STORY.search(it["title"]))
            if deadline_passed(title, today):
                log(f"{sym}: date already passed: {title}")
                continue
            if is_price and price_seen:
                log(f"{sym}: second price headline: {title}")
                continue
            # a new low or a new jump is new each time, so price headlines are only dropped when word for word the same
            old = next((x for x in sent.get(sym, []) if x["title"].lower() == title.lower()
                        or (not is_price and same_story(title, x["title"], f"{name} {sym}"))), None)
            if old:
                log(f"{sym}: already sent {old['date']}: {title}")
                continue
            if not is_price:
                found = search_history(history_query(title, name))
                if found is None:
                    it = {**it, "unchecked": True}
                else:
                    first = min((d for d, t in found if d < cutoff and mentions_company(t, name, sym)
                                 and same_story(title, t, f"{name} {sym}")), default=None)
                    if first:
                        log(f"{sym}: first published {first.astimezone(IST):%d %b}: {title}")
                        continue
            price_seen = price_seen or is_price
            kept.append(it)
        if news:
            news["items"] = kept
        total += len(kept)
    return total


def news_messages(results: List[Dict[str, Any]], now: Optional[datetime] = None, limit: int = 3800) -> List[str]:
    """Portfolio news published since the last market close, grouped by importance. Holdings without fresh
    news are skipped. Every headline carries its date, time (IST) and publisher."""
    now = (now or datetime.now(IST)).astimezone(IST)
    since = last_market_close(results, now)
    groups: Dict[Any, List[str]] = {key: [] for key, _, _ in NEWS_SECTIONS}
    total = 0
    for r in results:
        news = r.get("news") or {}
        fresh = [it for it in news.get("items") or [] if it.get("published") and it["published"] >= since]
        picked = pick_news(fresh, f"{news.get('query', '')} {r['symbol']}")
        if not picked:
            continue
        total += 1
        tags = {t for it in picked for t in it.get("tags", [])}
        section = next(key for key, _, _ in NEWS_SECTIONS if key is None or key in tags)
        # the story that put the stock in this section comes first
        picked.sort(key=lambda it: section is not None and section not in it.get("tags", []))
        block = [f"\n<b>{html.escape(r['symbol'], quote=False)}</b>"]
        for it in picked:
            src = f" · {html.escape(clip(it['source'], 30), quote=False)}" if it.get("source") else ""
            block.append(f"▫️ {html.escape(clip(it['title']), quote=False)}\n"
                         f"     🕒 <i>{news_time(it.get('published'), now)}{src}"
                         f"{' · age not checked' if it.get('unchecked') else ''}</i>")
        groups[section].append("\n".join(block))

    header = (f"📰 <b>PORTFOLIO NEWS</b>\n📅 {now.strftime('%a %d %b %Y · %H:%M')} IST\n"
              f"▫️ <b>{total}</b> of {len(results)} holdings have fresh news\n"
              f"▫️ Since market close, {since.strftime('%a %d %b · %H:%M')}\n{RULE}")
    lines: List[str] = []
    for key, icon, label in NEWS_SECTIONS:
        blocks = groups[key]
        if blocks:
            # heading travels with its first stock so a split never leaves it alone at the bottom
            lines.append(f"\n{icon} <b>{label}</b> · {len(blocks)}\n{blocks[0]}")
            lines += blocks[1:]
    if not total:
        lines.append("\nNo fresh company headlines for your holdings since the last close.")
    lines.append(f"\n{RULE}\n<i>🕒 = when the story was published (IST). Headlines are leads, not facts: "
                 f"check the exchange filing.</i>")
    return chunk_message(header, lines, limit)


def summary_lines(results: List[Dict[str, Any]], skipped: List[str]) -> List[str]:
    """Price-ladder style (shared with STOCK_SWING tg_ui): one group per status, one line per stock:
    ▫️ STANCAP ₹0.29 · -89% · 🛑 ₹0.23 (-21%)"""
    lines = []
    for dt in STATUS:
        group = [r for r in results if r["decision_type"] == dt]
        if not group:
            continue
        icon, label = STATUS[dt]
        short, _, hint = label.partition(" — ")
        lines.append(f"\n{icon} <b>{short.upper()}</b> · {len(group)}" + (f"\n<i>{hint}</i>" if hint else ""))
        for r in sorted(group, key=lambda r: r.get("pnl_pct", 0)):
            stop = r.get("stop")
            stop_txt = f" · 🛑 ₹{stop:,.2f} <i>({(stop / r['ltp'] - 1) * 100:+.0f}%)</i>" if stop and r["ltp"] else ""
            lines.append(f"▫️ <b>{r['symbol']}</b> ₹{r['ltp']:,.2f} · <i>{r['pnl_pct']:+.0f}%</i>{stop_txt}")
    if skipped:
        lines.append(f"\n❔ <b>NOT ANALYSED</b> (no price history): {', '.join(skipped)}")
    lines += ["", RULE, "<i>🛑 = trailing stop: 2.5×ATR below the 60-day closing high, only ever raised. "
                         "Information, not advice.</i>"]
    return lines


def chunk_message(header: str, lines: List[str], limit: int = 3800) -> List[str]:
    msgs, cur = [], header
    for ln in lines:
        if len(cur) + len(ln) + 1 > limit:
            msgs.append(cur)
            cur = header.split("\n")[0] + " (cont.)"
        cur += "\n" + ln
    msgs.append(cur)
    return msgs
