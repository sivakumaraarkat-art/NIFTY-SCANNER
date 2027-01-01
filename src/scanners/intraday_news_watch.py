"""Every hour (09:52 to 14:52): the best 2 F&O stocks on the latest news, chart strength and heavy volume. WATCH ONLY.

No orders, no paper trades: picks go to Telegram and to logs/watch_only_<date>.jsonl, which no trade report reads.
A stock gets in by one of two doors, both with a score of 85+:
  news    verified news at most 12 hours old, and a price moving the way the news points (0.3% or more from
          yesterday's close, and on the right side of the day's average price, VWAP);
  chart   the live movers' chart score, and at least 2 times the usual volume for this time of day.
Stocks with more reasons come first (news, chart, heavy volume), then the higher score, then the bigger move.
Both doors: share price Rs60+, and not more than 2% away from VWAP. Chart door also: NIFTY moving the same way, and not
at the very top (or bottom) 3% of the day's range.
5 years of prices, Dec-2021 to Dec-2026, chart picks, each stock once a day: 6,185 picks, 50.7% right by 15:25, +0.10% on
average, which a normal 0.10% cost takes away completely. 751 rule sets were tried and none stayed above 57%, so treat the
picks as ideas, not as trades.

    python src/scanners/intraday_news_watch.py              # scan and send
    python src/scanners/intraday_news_watch.py --dry-run    # print only: no message, no watch file (may refresh the news file)
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.scanners import options_data_provider as provider  # noqa: E402
from src.scanners import run_options_intraday_scan_powerful_sl as scan  # noqa: E402
from src.scanners import strategy_rules as rules  # noqa: E402
from telegram_alerts import tg_ui as ui  # noqa: E402

MIN_SCORE = 85
MAX_PICKS = 2
MAX_NEWS_AGE_HOURS = 12.0
MIN_MOVE_PCT = 0.3
MIN_VOLUME_X = 2.0             # today's volume so far / the average up to the same time on the last 10 days
MIN_PRICE = 60.0
MAX_FROM_VWAP_PCT = 2.0
DAY_EXTREME = 0.97             # chart door: skip a price in the last 3% of the day's range
MAX_VOLUME_CHECKS = 20
NEWS_REFRESH_MINUTES = 25      # the news job runs at :45, just before each scan; Google refuses too many requests
INDEXES = {"NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY", "BANKEX"}


def stretched(ltp: float, vwap: float) -> bool:
    return vwap > 0 and abs(ltp / vwap - 1) * 100 > MAX_FROM_VWAP_PCT


def chart_problem(mover: tuple, q: dict, nifty_pct: float) -> str:
    """Why a strong mover is not a good chart pick, or ''."""
    up = "BULLISH" in mover[1]
    ltp, day = float(q.get("last_price") or 0), q.get("ohlc") or {}
    high, low = float(day.get("high") or 0), float(day.get("low") or 0)
    if ltp < MIN_PRICE:
        return f"share price is under ₹{MIN_PRICE:.0f}"
    if (nifty_pct if up else -nifty_pct) < 0:
        return f"NIFTY is moving the other way ({nifty_pct:+.1f}%)"
    if stretched(ltp, float(q.get("average_price") or 0)):
        return "already too far from the day's average"
    if high > low:
        place = (ltp - low) / (high - low)
        if (place if up else 1 - place) >= DAY_EXTREME:
            return f"right at the day's {'high' if up else 'low'}: late entry"
    return ""


def pick(news: list, quotes: dict[str, dict], fo_names: set[str], min_score: int = MIN_SCORE,
         max_picks: int = MAX_PICKS, vwap_of=lambda q: 0.0) -> tuple[list[dict], list[tuple[str, str]]]:
    """(best stocks, [(stock, why it was left out)]). Order: news score, then fresher news, then bigger move."""
    good, out = [], []
    for sym, sentiment, score, meta in news:
        if score < min_score or sym in INDEXES or sym not in fo_names:
            continue
        age = float(meta.get("age_hours", 99))
        if age > MAX_NEWS_AGE_HOURS:
            out.append((sym, f"news is {age:.0f} hours old"))
            continue
        q = quotes.get(f"NSE:{sym}") or {}
        ltp, close = float(q.get("last_price") or 0), float((q.get("ohlc") or {}).get("close") or 0)
        if ltp <= 0 or close <= 0:
            out.append((sym, "no live price"))
            continue
        if ltp < MIN_PRICE:
            out.append((sym, f"share price is under ₹{MIN_PRICE:.0f}"))
            continue
        up = "BULLISH" in sentiment
        move = (ltp - close) / close * 100
        if (move if up else -move) < MIN_MOVE_PCT:
            out.append((sym, f"{'good' if up else 'bad'} news, but the price is {move:+.1f}%"))
            continue
        vwap = float(q.get("average_price") or 0) or float(vwap_of(q) or 0)
        if not rules.vwap_confirms(sentiment, ltp, vwap, enabled=True):
            out.append((sym, f"price is {'below' if up else 'above'} the day's average"))
            continue
        if stretched(ltp, vwap):
            out.append((sym, f"already {move:+.1f}%, too far from the day's average"))
            continue
        good.append({"symbol": sym, "side": "UP" if up else "DOWN", "score": int(score), "ltp": ltp, "move_pct": round(move, 2),
                     "vwap": round(vwap, 2), "news_age_hours": round(age, 1), "headline": meta.get("headline", ""),
                     "sources": meta.get("sources", "")})
    good.sort(key=lambda c: (-c["score"], c["news_age_hours"], -abs(c["move_pct"])))
    return good[:max_picks], out


def volume_x(candles: list[dict], today, days: int = 10) -> float:
    """Volume so far today against the average volume up to the same time on the last ``days`` days. 0 = unknown."""
    by_day: dict[Any, list[dict]] = {}
    for c in candles:
        by_day.setdefault(c["date"].date(), []).append(c)
    now = by_day.pop(today, None)
    if not now or len(by_day) < 5:
        return 0.0
    until = max(c["date"].time() for c in now)
    usual = [sum(c["volume"] for c in by_day[d] if c["date"].time() <= until) for d in sorted(by_day)[-days:]]
    average = sum(usual) / len(usual)
    return round(sum(c["volume"] for c in now) / average, 1) if average > 0 else 0.0


def combine(news_picks: list[dict], movers: list, quotes: dict[str, dict], volumes: dict[str, float], blocked: set[str],
            nifty_pct: float = 0.0, max_picks: int = MAX_PICKS) -> tuple[list[dict], list[tuple[str, str]]]:
    """Join news picks with chart movers. ``blocked``: stocks whose fresh news disagrees with the price."""
    chart = {m[0]: m for m in movers if m[2] >= MIN_SCORE}
    good, out = [], []
    for c in news_picks:
        m = chart.pop(c["symbol"], None)
        agrees = bool(m) and ("BULLISH" in m[1]) == (c["side"] == "UP")
        x = volumes.get(c["symbol"], 0.0)
        good.append(dict(c, score=min(98, max(c["score"], m[2]) + 5) if agrees else c["score"], volume_x=x,
                         reasons=["news"] + ["chart"] * agrees + ["volume"] * (x >= MIN_VOLUME_X)))
    for sym, m in chart.items():
        x = volumes.get(sym, 0.0)
        q = quotes.get(f"NSE:{sym}") or {}
        ltp, close = float(q.get("last_price") or 0), float((q.get("ohlc") or {}).get("close") or 0)
        if sym in blocked or ltp <= 0 or close <= 0:
            continue
        if problem := chart_problem(m, q, nifty_pct):
            out.append((sym, problem))
            continue
        if x < MIN_VOLUME_X:
            out.append((sym, f"strong chart, but volume is only {x:.1f}x normal" if x else "strong chart, volume not known"))
            continue
        good.append({"symbol": sym, "side": "UP" if "BULLISH" in m[1] else "DOWN", "score": int(m[2]), "ltp": ltp,
                     "move_pct": round((ltp - close) / close * 100, 2), "vwap": round(float(q.get("average_price") or 0), 2),
                     "headline": "", "volume_x": x, "reasons": ["chart", "volume"]})
    good.sort(key=lambda c: (-len(c["reasons"]), -c["score"], -abs(c["move_pct"])))
    return good[:max_picks], out


def volumes_now(kite: Any, quotes: dict[str, dict], symbols: list[str], now) -> dict[str, float]:
    found = {}
    for sym in symbols:
        token = (quotes.get(f"NSE:{sym}") or {}).get("instrument_token")
        if not token:
            continue
        for wait in (0.4, 1.5):        # Kite allows 3 candle requests a second
            time.sleep(wait)
            with contextlib.suppress(Exception):
                found[sym] = volume_x(kite.historical_data(token, now - timedelta(days=18), now, "5minute"), now.date())
                break
    return found


def option_idea(kite: Any, instruments: list, c: dict) -> dict:
    """The nearest option at its ask price, or the reason the usual option checks reject it."""
    said = io.StringIO()
    try:
        with contextlib.redirect_stdout(said):
            o = provider.resolve_option_candidate(kite, instruments, c["symbol"], "BULLISH" if c["side"] == "UP" else "BEARISH",
                                                  sentiment_score=c["score"])
    except Exception as e:
        return {"option_note": f"option not checked ({type(e).__name__})"}
    if o:
        return {"option": o["option_symbol"], "option_ask": o["entry_price"], "lot_size": o["lot_size"]}
    why = re.findall(r"SKIPPED: (.+)", said.getvalue())
    return {"option_note": f"no good option: {why[-1].split('. ')[0].removeprefix(c['symbol'] + ' ')}" if why else "no good option found"}


def age_text(hours: float) -> str:
    return f"{max(1, round(hours * 60))} min ago" if hours < 1 else f"{hours:.0f} h ago"


def short(text: str, n: int = 95) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def render(picks: list[dict], left_out: list[tuple[str, str]], when, problem: Optional[str] = None) -> str:
    blocks = [ui.header("👀", "Hourly stock watch · not a trade", when.strftime("%d %b %H:%M"))]
    if problem:
        return ui.join(*blocks, f"⚠️ {ui.esc(problem)}")
    for i, c in enumerate(picks, 1):
        up = c["side"] == "UP"
        blocks.append("")
        blocks.append(f"\n{ui.keycap(i)} {'🟢' if up else '🔴'} <b>{ui.esc(c['symbol'])}</b> {'▲' if up else '▼'} "
                      f"{ui.rupees(c['ltp'])} ({ui.pct(c['move_pct'])})" + (f" · also at {c['seen']}" if c.get("seen") else ""))
        blocks.append(ui.score_bar(c["score"]))
        words = {"news": "fresh news", "chart": "strong chart", "volume": f"volume {c.get('volume_x', 0):.1f}x normal"}
        if c.get("reasons"):
            blocks.append("✅ " + " + ".join(words[r] for r in c["reasons"]))
        if c.get("headline"):
            blocks.append(f"📰 {ui.esc(short(c['headline']))} <i>({age_text(c['news_age_hours'])})</i>")
        if c["vwap"]:
            blocks.append(f"⚠️ Idea is off {'below' if up else 'above'} {ui.rupees(c['vwap'])} (day's average)")
        blocks.append(f"🎫 {ui.esc(ui.short_contract(c['option']))} ask {ui.rupees(c['option_ask'])} · lot {c['lot_size']}" if c.get("option")
                      else f"🎫 {ui.esc(c.get('option_note', ''))}")
    if not picks:
        blocks.append(f"\nNo stock passed: score {MIN_SCORE}+ on fresh news, or a strong chart with {MIN_VOLUME_X:g}x volume and NIFTY agreeing.")
    if len(picks) < MAX_PICKS and left_out:
        blocks.append("\n<b>Left out</b>\n" + "\n".join(f"▫️ {ui.esc(s)}: {ui.esc(w)}" for s, w in left_out[:4]))
    blocks.append("\n" + ui.note("Watch only. In a 5-year test 51 of 100 such picks went the right way, with no profit after costs."))
    return ui.join(*blocks)


def find(kite: Any, instruments: list, news: list, now) -> tuple[list[dict], list[tuple[str, str]]]:
    """The whole search at one moment: (picks, left out)."""
    fo = {i["name"] for i in instruments if i.get("segment") == "NFO-FUT"}
    movers = [m for m in scan.get_live_market_movers(kite, instruments, top_n=30) if m[2] >= MIN_SCORE and m[0] in fo]
    names = sorted({n[0] for n in news if n[2] >= MIN_SCORE and n[0] in fo} | {m[0] for m in movers})
    quotes = kite.quote(["NSE:NIFTY 50"] + [f"NSE:{n}" for n in names])
    nifty = quotes.get("NSE:NIFTY 50") or {}
    close = float((nifty.get("ohlc") or {}).get("close") or 0)
    if close <= 0:
        raise ValueError("no NIFTY price")
    nifty_pct = (float(nifty["last_price"]) / close - 1) * 100
    on_news, left_out = pick(news, quotes, fo, max_picks=99,
                             vwap_of=lambda q: scan.session_vwap_from_candles(kite, q.get("instrument_token")))
    news_stocks, dropped = {c["symbol"] for c in on_news}, {s for s, _ in left_out}
    movers = [m for m in movers if m[0] not in dropped]        # already refused at the news door: one reason is enough
    fit = [m[0] for m in movers if m[0] not in news_stocks and not chart_problem(m, quotes.get(f"NSE:{m[0]}") or {}, nifty_pct)]
    volumes = volumes_now(kite, quotes, (sorted(news_stocks) + fit)[:MAX_VOLUME_CHECKS], now)
    picks, quiet = combine(on_news, movers, quotes, volumes, set(), nifty_pct)
    return picks, left_out + quiet


def seen_today(path: Path) -> dict[str, str]:
    """Stock -> the last time it was picked today."""
    seen: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError, KeyError):
                row = json.loads(line)
                seen.update({c["symbol"]: row["time"][11:16] for c in row["picks"]})
    return seen


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the message; send and save nothing")
    args = ap.parse_args()
    now = scan.now_ist()
    if not args.dry_run and not (scan.is_trading_day() and scan.is_market_hours()):
        print("Market is closed: no news watch.")
        return 0

    log_dir = ROOT / "logs"
    log = log_dir / f"watch_only_{now:%Y%m%d}.jsonl"
    picks, left_out, problem = [], [], None
    try:
        if not args.dry_run:
            scan.ensure_fresh_news_scanner(log_dir, max_age_minutes=NEWS_REFRESH_MINUTES)
        files = list(log_dir.glob("news_scan_*.json"))
        newest = max((f.stat().st_mtime for f in files), default=0)
        old_news = not args.dry_run and time.time() - newest > 5400
        news = [] if old_news else scan.get_latest_news_symbols(log_dir)
        kite = provider.get_kite_client()
        if kite is None:
            raise ConnectionError("no Kite login")
        instruments = provider.get_nfo_instruments(kite)
        picks, left_out = find(kite, instruments, news, now)
        if old_news:
            left_out.insert(0, ("News", "feed is over 90 minutes old, so only charts and volume were used"))
        seen = seen_today(log)
        for c in picks:
            c.update(option_idea(kite, instruments, c), seen=seen.get(c["symbol"]))
    except Exception as e:
        print(f"News watch failed: {type(e).__name__}: {e}")
        picks, problem = [], "The check failed this time (prices or news not available). No picks."

    text = render(picks, left_out, now, problem)
    print(ui.strip_html(text))
    if args.dry_run:
        return 0
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": now.isoformat(timespec="seconds"), "watch_only": True, "picks": picks,
                            "left_out": left_out, "problem": problem}, ensure_ascii=False) + "\n")
    from telegram_alerts.options_alert_sender import _send_tg
    sent = _send_tg(text)
    print("Telegram sent." if sent else "Telegram NOT sent.")
    return 0 if sent else 1


if __name__ == "__main__":
    raise SystemExit(main())
