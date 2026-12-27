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


_SETUP_NAMES = {"TECHNICAL SWING WATCH": "Technical setup", "STAGE 2 MOMENTUM BREAKOUT": "Stage-2 breakout",
                "CAPITULATION REVERSAL": "Reversal", "WEEKLY BREAKOUT": "Weekly breakout"}


def _px(v: float) -> str:
    """₹ price with paise: entry, stop and targets are order levels, so never rounded."""
    return ui.rupees(v, 2)


def _stars(score) -> str:
    try:
        n = max(1, min(5, round(float(score) / 20)))
    except (TypeError, ValueError):
        return ""
    return "★" * n + "☆" * (5 - n)


def _setup_name(setup: str) -> str:
    return _SETUP_NAMES.get(str(setup).upper(), ui.plain(setup).capitalize())


def _day(d) -> str:
    try:
        return datetime.strptime(str(d)[:10], "%Y-%m-%d").strftime("%d %b")
    except ValueError:
        return str(d or "")


def risk_reward_bar(entry: float, sl: float, t1: float, t2: float, width: int = 14) -> str:
    """🟥 stop..buy, 🔵 buy, 🟩 up to 🎯 target 1, 🟩 up to 🏁 target 2 (visual bar design, 20-Dec-2026)."""
    if not (sl < entry < t1 < t2):
        return ""
    pos = lambda x: max(0, min(width, round((x - sl) / (t2 - sl) * width)))  # noqa: E731
    pe, p1 = pos(entry), pos(t1)
    p1 = max(p1, pe + 1)
    return "🟥" * pe + "🔵" + "🟩" * max(0, p1 - pe - 1) + "🎯" + "🟩" * max(0, width - p1 - 1) + "🏁"


def _sell_by():
    """Trading day 10, counted Mon-Fri like the exit checker."""
    from trade_selection.active_swing_trade_registry import calculate_business_days_ahead
    return calculate_business_days_ahead(ui.now_ist(), 10)


def render_swing_card(i: int, c: dict) -> str:
    entry, sl = float(c["entry"]), float(c["stop_loss"])
    t1, t2, t3 = (float(c.get(k, 0) or 0) for k in ("target_1", "target_2", "target_3"))
    is_crude = "CRUDE" in str(c["symbol"]).upper()
    seg = c.get("cap_segment", "COMMODITY" if is_crude else "")
    qty = int(c.get("quantity", 1) or 1)
    rr = (t1 - entry) / (entry - sl) if entry > sl and t1 else 0
    no_target = c.get("plan") == "STRONG_CALM_10D"
    facts = [_setup_name(c.get("setup", ""))] if c.get("setup") else []
    if seg and seg not in ("UNKNOWN", "COMMODITY"):
        facts.append(ui.plain(seg).lower() + " cap")
    if rr:
        facts.append(f"reward {rr:.1f}× risk")
    # Open header, no side borders: Telegram's proportional font cannot line up a right edge.
    blocks = [f"{ui.keycap(i)} <b>{ui.esc(c['symbol'])}</b>{' 🛢️' if is_crude else ''}   {_stars(c.get('score'))}",
              f"<i>{ui.esc(' · '.join(facts))}</i>" if facts else "",
              "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄"]
    blocks = [x for x in blocks if x]
    if c.get("also_matched"):
        blocks.append("➕ <i>also " + ui.esc(" + ".join(ui.plain(x).lower() for x in c["also_matched"])) + "</i>")
    bar = risk_reward_bar(entry, sl, t1, t2)
    if bar:
        blocks.append(bar)
    blocks.append(f"🔵 Entry       <b>{_px(entry)}</b>")
    blocks.append(f"🛑 Stop loss  <b>{_px(sl)}</b>  <i>{_pct(sl, entry):+.1f}%</i>")
    for icon, name, tgt, when in (("🎯", "Target 1", t1, "1 week"), ("🏁", "Target 2", t2, "10 days"),
                                  ("🌙", "Target 3", t3, "1 month")):
        if tgt > entry:
            blocks.append(f"{icon} {name}   <b>{_px(tgt)}</b>  <i>{_pct(tgt, entry):+.1f}% · {when}</i>")
    if no_target:
        blocks.append(f"📅 Sell on        <b>{_sell_by():%a %d %b}</b>  <i>day 10, no target</i>")
    blocks.append(f"💼 <b>{ui.plural(qty, 'share')}</b> · {ui.rupees(float(c.get('capital_required', entry * qty)), 0)}"
                  f" · max loss {ui.rupees((entry - sl) * qty, 0)}"
                  + (" · <i>size capped</i>" if c.get("size_capped") else ""))
    reasons = [ui.plain(r) for r in c.get("friendly_reasons", [])[:2] if r]
    if reasons:
        blocks.append("💡 <i>" + ui.esc(" · ".join(reasons)) + "</i>")
    inst = get_institutional_indicator(c)
    if inst:
        blocks.append("🏦 " + ui.esc(ui.plain(inst)))
    if c.get("news_badge"):
        blocks.append("🗞 " + ui.esc(ui.plain(c["news_badge"])))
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
    return "\n".join(blocks)


def render_swing_scan(candidates: list[dict], settings, fii_dii_text: str = "",
                      notes: list[str] | None = None) -> str:
    from trade_selection import strong_calm_plan
    new_plan = candidates[0].get("plan") == strong_calm_plan.PLAN if candidates else strong_calm_plan.enabled()
    top = candidates[:10 if new_plan else 5]
    cap = float(settings.initial_capital)
    cap_txt = f"₹{cap / 100000:g}L" if cap >= 100000 else ui.rupees(cap, 0)
    head = ["🎯 <b>SWING PICKS</b>",
            f"<i>{ui.now_ist():%a %d %b} · {ui.plural(len(top), 'pick')} · {cap_txt} capital · "
            f"up to {settings.risk_per_trade * 100:g}% risk each</i>"]
    if fii_dii_text and fii_dii_text.strip():
        head.append(ui.note(ui.plain(ui.strip_html(fii_dii_text))))
    head += [ui.note("ℹ️ " + n) for n in notes or []]
    if not top:
        head.append("No new picks today.")
    cards = [render_swing_card(i, c) for i, c in enumerate(top, 1)]
    return ui.scan_message("\n".join(head), cards,
                           [ui.note("📌 Paper trades. Sell at the stop loss or on day 10, whichever is first" if new_plan
                                    else "📌 Half at 🎯, stop to entry +0.5%, rest rides to 🏁"),
                            ui.footer("signals only, not advice")])


def send_swing_alerts(candidates: list[dict], settings, notes: list[str] | None = None) -> None:
    if not candidates and not notes:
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
    text = render_swing_scan(formatted, settings, fii_dii_text, notes)
    if not bot_token or not chat_id:
        print("\n" + "=" * 70 + "\nTELEGRAM ALERTS (Console Preview - No Bot Token Configured)\n" + "=" * 70)
        print(ui.strip_html(text))
        return
    if not settings.signal_only:
        raise RuntimeError("Safety stop: SIGNAL_ONLY must remain true.")
    _post_telegram_message(bot_token, chat_id, text)


def _hold_bar(days: int, pnl: float) -> str:
    """One block per ~3 days held, coloured by the result."""
    n = max(1, min(10, round(days / 3)))
    return ("🟩" if pnl > 0 else "🟥" if pnl < 0 else "⬜") * n + "▫️" * (10 - n)


def render_exit(t: dict) -> str:
    entry, exit_p = float(t.get("entry_price", 0)), float(t.get("exit_price", 0))
    pnl, ret = float(t.get("pnl_amount", 0)), float(t.get("return_pct", 0))
    qty = int(t.get("quantity", 1) or 1)
    days = int(t.get("holding_days", 0) or 0)
    good = pnl > 0
    reason = str(t.get("exit_reason", "")).upper()
    title = ("TARGET HIT" if "TARGET" in reason else "STOPPED OUT" if "STOP" in reason
             else f"SOLD ON DAY {days}" if "TIME HORIZON" in reason
             else ui.plain(t.get("exit_reason", "EXIT")).upper())
    capital = float(t.get("capital_allocated") or entry * qty)
    return ui.join(
        f"{'🎉' if good else '🛑' if pnl < 0 else '⚪'} <b>{ui.esc(t.get('symbol', ''))}</b>  {ui.esc(title)}",
        f"<b>{ui.rupees(pnl, 0, signed=True)}</b>   <i>{ret:+.2f}% on {ui.rupees(capital, 0)} · {qty} sh</i>",
        "\n".join(x for x in [
            f"🔵 Entry  <b>{_px(entry)}</b>  ➜  {'🎯' if good else '🛑' if pnl < 0 else '⏹'} Exit  <b>{_px(exit_p)}</b>",
            (f"📅 {_day(t.get('entry_date'))} → {_day(t.get('exit_date'))} · {ui.plural(days, 'day')}"
             if t.get("entry_date") and t.get("exit_date") else f"📅 {ui.plural(days, 'day')} held"),
            _hold_bar(days, pnl)] if x),
        ui.footer(_setup_name(t["setup"])) if t.get("setup") else ui.footer())


def send_swing_exit_alert(closed_trade: dict, settings=None) -> bool:
    bot_token, chat_id = resolve_telegram_credentials(settings)
    text = render_exit(closed_trade)
    if not bot_token or not chat_id:
        print("TELEGRAM SWING EXIT ALERT (Console Preview)\n" + ui.strip_html(text))
        return False
    return _post_telegram_message(bot_token, chat_id, text)


def _progress_bar(entry: float, now: float, goal: float, width: int = 13) -> str:
    """🟩 how far the price has come from entry towards the final target, ⬜ what is left."""
    k = max(1, min(width - 1, round((now - entry) / (goal - entry) * width))) if goal > entry else width // 2
    return "🔵" + "🟩" * (k - 1) + "🎯" + "⬜" * (width - k - 1) + "🏁"


def render_partial_exit(part: dict, rest: dict) -> str:
    entry = float(part.get("entry_price", 0))
    t2 = float(rest.get("target_2", entry * 1.10))
    new_sl = float(rest.get("stop_loss", entry * 1.005))
    pnl = float(part.get("pnl_amount", 0))
    return ui.join(
        f"🎯 <b>{ui.esc(part.get('symbol', ''))}</b>  TARGET 1 HIT · half booked",
        f"<b>{ui.rupees(pnl, 0, signed=True)}</b>   <i>{float(part.get('return_pct', 0)):+.2f}% · "
        f"{part.get('quantity', 0)} sh sold</i>",
        "\n".join([f"🔵 Entry  <b>{_px(entry)}</b>  ➜  🎯 Target 1  <b>{_px(float(part.get('exit_price', 0)))}</b>",
                    f"🔒 {rest.get('quantity', 0)} sh still held · now risk-free",
                    _progress_bar(entry, float(part.get("exit_price", 0)), t2),
                    f"🛑 New stop loss  <b>{_px(new_sl)}</b>  <i>entry +0.5%</i>",
                    f"🏁 Target 2         <b>{_px(t2)}</b>  <i>{_pct(t2, entry):+.1f}%</i>"]),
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
    trades = sorted(summary.get("trades", []), key=lambda t: -float(t.get("pnl_amount") or 0))[:10]
    biggest = max([abs(float(t.get("pnl_amount") or 0)) for t in trades] + [1.0])
    lines = []
    for t in trades:
        amt = float(t.get("pnl_amount") or 0)
        n = max(1, round(abs(amt) / biggest * 6))
        lines.append(f"{('🟩' if amt > 0 else '🟥') * n} <b>{ui.esc(t.get('symbol', ''))}</b> "
                     f"{ui.rupees(amt, 0, signed=True)} <i>{float(t.get('return_pct', 0)):+.1f}%</i>")
    wins, losses = int(summary.get("wins", 0)), int(summary.get("losses", 0))
    return ui.join(
        "\n".join([f"{ui.tone(net)} <b>SWING WEEK</b> · {ui.esc(summary.get('period', ''))}",
                    f"<b>{ui.rupees(net, 0, signed=True)}</b> net  ·  🏆 {wins}/{wins + losses} won  ·  "
                    f"<i>{float(summary.get('net_return_pct', 0)):+.2f}%</i>"]),
        "\n".join(lines) if lines else ui.note("No closed trades in this period."),
        ui.note(f"⏱ avg hold {float(summary.get('avg_holding_days', 0)):.0f} days · "
                f"avg {float(summary.get('avg_return', 0)):+.2f}% per trade · 📎 Excel below"),
        ui.footer())


def send_swing_audit_alert(summary: dict, settings=None) -> bool:
    bot_token, chat_id = resolve_telegram_credentials(settings)
    text = render_audit(summary)
    if not bot_token or not chat_id:
        print("TELEGRAM SWING AUDIT SUMMARY (Console Preview)\n" + ui.strip_html(text))
        return False
    return _post_telegram_message(bot_token, chat_id, text)
