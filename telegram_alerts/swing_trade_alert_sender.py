"""
Swing Trade Alert Sender
Formats and sends swing trade alerts via Telegram.
Price-ladder design (tg_ui): targets above, buy in the middle, stop below.
Includes MCX Crude Oil futures & options support.
"""

import html
import re
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from telegram_alerts import tg_ui as ui  # noqa: E402
load_dotenv(ROOT / ".env")
if str(ROOT / "institutional_data") not in sys.path:
    sys.path.insert(0, str(ROOT / "institutional_data"))
if str(ROOT / "news_analysis") not in sys.path:
    sys.path.insert(0, str(ROOT / "news_analysis"))

try:
    from fii_dii_data_fetcher import (
        fetch_daily_fii_dii_summary,
        format_institutional_flow_header,
        get_institutional_indicator,
    )
except ImportError:
    def get_institutional_indicator(candidate):
        return ""

    def fetch_daily_fii_dii_summary():
        return None

    def format_institutional_flow_header(fii_dii):
        return ""


DIVIDER = "──────────────────────"

FRIENDLY_REASONS = {
    "uptrend: price > SMA20 > SMA50": "📈 Strong Uptrend (Above 20/50 SMA)",
    "healthy RSI (50-70 range)": "⚡ Healthy Momentum (RSI 50-70)",
    "volume surge (1.5x+ average)": "🔥 Volume Surge (1.5x+ avg volume)",
    "positive momentum (3%+ in 20d)": "🚀 Strong Momentum (+3% in 20d)",
    "near 20-day high breakout": "⭐ Near 1-Month High Breakout",
    "breakout: price at 20-day high": "🚀 20-Day High Breakout",
    "volume surge: 2x average": "🔥 Huge Volume Surge (2x normal)",
    "trend support: above MAs": "📈 Above Moving Averages",
    "momentum: 5%+ gain in 20 days": "💪 Price Momentum (+5% in 20d)",
    "strong uptrend: price > SMA50, SMA50 rising": "📈 50-Day Trend Rising",
    "pullback to SMA20 support": "🛒 Dip Buying @ 20 SMA Support",
    "near SMA20 support": "🛒 Near Support Level",
    "volume expansion on bounce": "🔥 Volume Rising on Bounce",
    "bullish price action": "🟢 Bullish Price Action",
    "crude oil momentum breakout": "🛢️ Crude Oil Trend Continuation",
}


def _make_friendly_reason(raw_reason: str) -> str:
    if raw_reason in FRIENDLY_REASONS:
        return FRIENDLY_REASONS[raw_reason]
    if "RSI bounce" in raw_reason or "oversold recovery" in raw_reason:
        return "🔄 Oversold Dip Recovery"
    if "consolidation" in raw_reason or "tight ATR" in raw_reason:
        return "📦 Tight Range Consolidation"
    return f"• {raw_reason}"


def _post_telegram_message(bot_token: str, chat_id: str, text: str) -> bool:
    return ui.send(bot_token, chat_id, text)


def resolve_telegram_credentials(settings=None) -> tuple[str, str]:
    """
    Resolve Telegram credentials, prioritizing the dedicated Portfolio Telegram Bot.
    """
    # 1. Check Portfolio Telegram Bot environment / settings first
    port_token = os.getenv("PORTFOLIO_TELEGRAM_BOT_TOKEN", "").strip()
    port_chat = os.getenv("PORTFOLIO_TELEGRAM_CHAT_ID", "").strip()

    if settings:
        if not port_token:
            port_token = getattr(settings, "portfolio_telegram_bot_token", "").strip()
        if not port_chat:
            port_chat = getattr(settings, "portfolio_telegram_chat_id", "").strip()

    if port_token and port_chat:
        return port_token, port_chat

    # 2. Fall back to standard swing bot credentials
    std_token = getattr(settings, "telegram_bot_token", "").strip() if settings else os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    std_chat = getattr(settings, "telegram_chat_id", "").strip() if settings else os.getenv("TELEGRAM_CHAT_ID", "").strip()

    return std_token, std_chat


def _pct(x: float, entry: float) -> float:
    return (x - entry) / entry * 100 if entry else 0.0


def _swing_levels(entry: float, sl: float, targets: list[tuple[str, float]]) -> str:
    return ui.ladder(entry, sl, targets, show_r=True)


_JUNK_HEADLINE = re.compile(r"share price|stock price|option chain|price target|forecast|prediction|live nse|"
                            r"live quote|technical analysis|corporate actions?:? latest", re.I)


def _short(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def render_swing_card(i: int, c: dict) -> str:
    entry, sl = float(c["entry"]), float(c["stop_loss"])
    is_crude = "CRUDE" in str(c["symbol"]).upper()
    seg = c.get("cap_segment", "COMMODITY" if is_crude else "")
    qty = int(c.get("quantity", 1) or 1)
    facts = [ui.plain(c.get("setup", "")), ui.plain(seg).lower() + " cap" if seg and seg not in ("UNKNOWN", "COMMODITY") else ""]
    if c.get("also_matched"):
        facts.append("also " + " + ".join(ui.plain(x).lower() for x in c["also_matched"]))
    blocks = [f"{ui.keycap(i)} <b>{ui.esc(c['symbol'])}</b>  {'🛢️' if is_crude else '🟢'} BUY",
              ui.score_bar(c.get("score")),
              ui.note(" · ".join(f for f in facts if f)),
              _swing_levels(entry, sl, [("1 week", float(c.get("target_1", 0))), ("10 days", float(c.get("target_2", 0))),
                                        ("1 month", float(c.get("target_3", 0)))]),
              ui.money_line([("", f"{qty} shares"), ("", ui.rupees(float(c.get("capital_required", entry)), 0)),
                             ("risk", ui.rupees((entry - sl) * qty, 0))])]
    reasons = [ui.plain(r) for r in c.get("friendly_reasons", [])[:3]]
    if reasons:
        blocks.append(ui.line("Why", ui.esc(" · ".join(r for r in reasons if r))))
    inst = get_institutional_indicator(c)
    if inst:
        blocks.append(ui.line("FII/DII", ui.esc(ui.plain(inst))))
    if c.get("news_badge"):
        blocks.append(ui.line("News", ui.esc(ui.plain(c["news_badge"]))))
    for rf in (c.get("news_red_flags") or [])[:1]:
        blocks.append("⚠️ " + ui.note(ui.plain(rf)))
    # one real headline at most: quote/forecast/option-chain pages are not news
    for nh in (c.get("news_headlines_with_dates", c.get("news_headlines", [])) or []):
        head = nh.get("headline", "") if isinstance(nh, dict) else str(nh)
        if not head or _JUNK_HEADLINE.search(head):
            continue
        h = f"{nh.get('date', '')} {head}".strip() if isinstance(nh, dict) else head
        blocks.append(f"📰 <i>{ui.esc(_short(h, 80))}</i>")
        break
    return ui.join(*blocks)


def render_swing_scan(candidates: list[dict], settings, fii_dii_text: str = "") -> str:
    top = candidates[:5]
    head = ui.header("🎯", "Swing signals", f"{ui.now_ist().strftime('%a %d %b %H:%M')} · {ui.plural(len(top), 'setup')}")
    summary = ui.kv([("Capital", ui.rupees(float(settings.initial_capital), 0)),
                     ("Risk / trade", f"{settings.risk_per_trade * 100:.1f}%")])
    flow = ui.note(ui.plain(ui.strip_html(fii_dii_text))) if fii_dii_text and fii_dii_text.strip() else ""
    cards = [render_swing_card(i, c) for i, c in enumerate(top, 1)]
    return ui.scan_message(ui.join(head, summary, flow), cards,
                           [ui.note("Plan: book 50% at the 1-week target, move the stop to entry +0.5% and let the rest run."),
                            ui.footer("signals only, not advice")])


def send_swing_alerts(candidates: list[dict], settings) -> None:
    if not candidates:
        print("No candidates to alert.")
        return
    bot_token, chat_id = resolve_telegram_credentials(settings)
    fii_dii = fetch_daily_fii_dii_summary()
    fii_dii_text = format_institutional_flow_header(fii_dii)
    formatted = []
    for c in candidates:
        cand = dict(c)
        cand["friendly_reasons"] = [_make_friendly_reason(r) for r in c.get("reasons", [])]
        formatted.append(cand)
    text = render_swing_scan(formatted, settings, fii_dii_text)
    if not bot_token or not chat_id:
        print("\n" + "=" * 70 + "\nTELEGRAM ALERTS (Console Preview - No Bot Token Configured)\n" + "=" * 70)
        print(ui.strip_html(text))
        return
    if not settings.signal_only:
        raise RuntimeError("Safety stop: SIGNAL_ONLY must remain true.")
    _post_telegram_message(bot_token, chat_id, text)


def render_exit(t: dict) -> str:
    entry, exit_p = float(t.get("entry_price", 0)), float(t.get("exit_price", 0))
    pnl, ret = float(t.get("pnl_amount", 0)), float(t.get("return_pct", 0))
    return ui.join(
        ui.header(ui.tone(pnl), f"Swing exit · {t.get('symbol', '')}",
                  f"{ui.plain(t.get('exit_reason', 'EXIT'))} · {ui.plural(int(t.get('holding_days', 0) or 0), 'day')}"),
        ui.RULE,
        ui.kv([("Bought", f"₹{entry:,.2f}  {t.get('entry_date', '')}"), ("Sold", f"₹{exit_p:,.2f}  {t.get('exit_date', '')}"),
               ("Return", f"{ret:+.2f}%"), ("P&L", f"{ui.rupees(pnl, 0, signed=True)}  ({t.get('quantity', 1)} sh)")]),
        ui.footer(ui.plain(t.get("setup", ""))))


def send_swing_exit_alert(closed_trade: dict, settings=None) -> bool:
    bot_token, chat_id = resolve_telegram_credentials(settings)
    text = render_exit(closed_trade)
    if not bot_token or not chat_id:
        print("TELEGRAM SWING EXIT ALERT (Console Preview)\n" + ui.strip_html(text))
        return False
    return _post_telegram_message(bot_token, chat_id, text)


def render_partial_exit(part: dict, rest: dict) -> str:
    entry = float(part.get("entry_price", 0))
    t2 = float(rest.get("target_2", entry * 1.10))
    new_sl = float(rest.get("stop_loss", entry * 1.005))
    return ui.join(
        ui.header("🟢", f"Swing T1 hit · {part.get('symbol', '')}", "half booked, rest is risk-free"),
        ui.RULE,
        ui.kv([("Booked", f"{part.get('quantity', 0)} sh @ ₹{float(part.get('exit_price', 0)):,.2f}"),
               ("Return", f"{float(part.get('return_pct', 0)):+.2f}%"),
               ("P&L", ui.rupees(float(part.get("pnl_amount", 0)), 0, signed=True))]),
        ui.kv([("Still holding", f"{rest.get('quantity', 0)} sh"), ("New stop", f"₹{new_sl:,.2f}  entry +0.5%"),
               ("Target 2", f"₹{t2:,.2f}  {_pct(t2, entry):+.1f}%")]),
        ui.footer())


def send_swing_partial_exit_alert(closed_part: dict, remaining_trade: dict, settings=None) -> bool:
    bot_token, chat_id = resolve_telegram_credentials(settings)
    text = render_partial_exit(closed_part, remaining_trade)
    if not bot_token or not chat_id:
        print("TELEGRAM SWING PARTIAL EXIT (Console Preview)\n" + ui.strip_html(text))
        return False
    return _post_telegram_message(bot_token, chat_id, text)


def render_audit(summary: dict) -> str:
    net = float(summary.get("net_pnl", 0))
    trades = summary.get("trades", [])[:8]
    lines = [ui.trade_line(float(t.get("return_pct", 0)), str(t.get("symbol", "")),
                           f"{float(t.get('return_pct', 0)):+.1f}% · {t.get('holding_days', 0)}d · {ui.plain(t.get('exit_reason', ''))}",
                           float(t["pnl_amount"]) if t.get("pnl_amount") is not None else None)
             for t in trades]
    return ui.join(
        ui.header(ui.tone(net), "Swing performance", str(summary.get("period", ""))),
        ui.RULE,
        ui.kv([("Net P&L", ui.rupees(net, 0, signed=True)), ("Total return", f"{float(summary.get('net_return_pct', 0)):+.2f}%"),
               ("Win rate", f"{float(summary.get('win_rate', 0)):.0f}%  {summary.get('wins', 0)}W / {summary.get('losses', 0)}L"),
               ("Avg / trade", f"{float(summary.get('avg_return', 0)):+.2f}%"),
               ("Avg hold", f"{float(summary.get('avg_holding_days', 0)):.1f} days")]),
        "\n".join(lines) if lines else ui.note("No closed trades in this period."),
        ui.footer())


def send_swing_audit_alert(summary: dict, settings=None) -> bool:
    bot_token, chat_id = resolve_telegram_credentials(settings)
    text = render_audit(summary)
    if not bot_token or not chat_id:
        print("TELEGRAM SWING AUDIT SUMMARY (Console Preview)\n" + ui.strip_html(text))
        return False
    return _post_telegram_message(bot_token, chat_id, text)
