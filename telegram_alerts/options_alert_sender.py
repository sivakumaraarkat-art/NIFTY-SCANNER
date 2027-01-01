"""
options_alert_sender.py
Options Alert Formatter & Telegram Sender for Intraday and BTST options scans.
Optimized for mobile view: compact headers, 22-char dividers, no horizontal text overflow.
"""

import html
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import re

import requests
from dotenv import load_dotenv

try:
    from telegram_alerts import tg_ui as ui
except ImportError:
    import tg_ui as ui  # type: ignore[no-redef]

try:
    from src.scanners import strategy_rules as rules
except ImportError:  # run from src/scanners
    import strategy_rules as rules  # type: ignore[no-redef]

load_dotenv()


def _get_credentials():
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if bot_token and chat_id:
        return bot_token, chat_id

    script_dir = Path(__file__).resolve().parent
    candidates = [
        script_dir.parent / ".credentials.json",
        script_dir.parent / ".env",
        Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/.credentials.json"),
        Path("D:/NiftyScanner/STOCK_SWING_V1_updated/.credentials.json"),
    ]
    for cred_path in candidates:
        if not cred_path.exists():
            continue
        try:
            if cred_path.suffix == ".json":
                with cred_path.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                tg = data.get("telegram", {})
                b = tg.get("bot_token")
                c = tg.get("chat_id")
                if b and c:
                    return b, c
        except Exception:
            continue
    return bot_token, chat_id


TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID = _get_credentials()


def _send_tg(text: str) -> bool:
    token, chat = _get_credentials()
    return ui.send(token, chat, text)


def _short(text: str, n: int) -> str:
    """Cut at a word boundary with an ellipsis, never mid-word."""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def _catalyst(c) -> tuple[str, str]:
    """(tags, headline): short, emoji-free reason for the trade."""
    raw = str(c.get("sentiment_catalyst", ""))
    tags = []
    if "DUAL CONFIRMED" in raw.upper():
        tags.append("news + volume")
    if "REPEATED CONVICTION" in raw.upper():
        tags.append("repeat signal")
    meta = c.get("meta") or c.get("news_meta") or {}
    headline = (meta.get("headline") or meta.get("title")) if isinstance(meta, dict) else None
    return " · ".join(tags), _short(headline, 75) if headline else ""


def render_option_card(i: int, c: dict, is_btst: bool) -> str:
    """Price-ladder trade card: 1️⃣ SYMBOL STRIKE CE 🟢 BUY / score bar / 🏁 T2 🎯 T1 🔵 BUY 🛑 SL / 💼 / 📰."""
    opt_type = str(c.get("option_type", c.get("type", "CE"))).upper()
    symbol = str(c.get("symbol", "N/A")).upper()
    strike = float(c.get("strike", 0) or 0)
    entry = float(c.get("ltp", c.get("entry_price", 0)) or 0)
    sl = float(c.get("powerful_sl", c.get("sl", 0)) or 0)
    t1 = float(c.get("t1", 0) or 0)
    t2 = float(c.get("t2", 0) or 0)
    lots = int(c.get("recommended_qty", 1) or 1)
    lot_size = int(c.get("lot_size", 0) or 0)
    capital = float(c.get("capital_needed", 0) or 0)
    max_risk = c.get("max_risk")
    gap_risk = c.get("gap_risk")
    dot = "🟢" if opt_type == "CE" else "🔴"
    greeks = []
    if c.get("delta") not in (None, "N/A"):
        greeks.append(f"Δ {abs(float(c['delta'])):.2f}")
    if c.get("iv") not in (None, "N/A"):
        greeks.append(f"IV {float(c['iv']):.0f}%")
    if c.get("dte") not in (None, "N/A"):
        greeks.append(f"{c['dte']}d to expiry")
    rr = (t1 - entry) / (entry - sl) if entry > sl > 0 and t1 else None
    # Stock BTST is sold at the next 09:15 open: no stop or target is used, so none is shown.
    sold_at_open = is_btst and symbol not in INDEX_SYMBOLS and rules.BTST_STOCK_EXIT_AT_OPEN
    money = [("", f"{lots} lot{'s' if lots != 1 else ''} × {lot_size}"), ("", ui.rupees(capital, 0))]
    if max_risk is not None and not sold_at_open:
        money.append(("risk", ui.rupees(float(max_risk), 0)))
    if is_btst and gap_risk:
        money.append((f"loss if it opens {rules.BTST_GAP_LOSS_PCT:g}% lower" if sold_at_open else "gap risk",
                      ui.rupees(float(gap_risk), 0)))
    if rr and not sold_at_open:
        money.append(("R:R", f"1:{rr:.1f}"))
    tags, headline = _catalyst(c)
    blocks = [
        f"{ui.keycap(i)} <b>{ui.esc(symbol)} {strike:,.0f} {opt_type}</b>  {dot} BUY",
        ui.score_bar(c.get("score")),
        (f"🔵 <b>₹{entry:,.2f}</b> BUY\n⏰ Sell all at the 09:15 open next trading day" if sold_at_open else
         ui.ladder(entry, sl or None, [("T1", t1), ("T2", t2 if is_btst else None)])),
        ui.money_line(money),
        ui.note(" · ".join(greeks + ([tags] if tags else []))) if (greeks or tags) else "",
        f"📰 <i>{ui.esc(headline)}</i>" if headline else "",
    ]
    warn = str(c.get("warning_tag", "")).strip()
    if warn:
        blocks.append("⚠️ " + ui.note(ui.plain(warn)))
    return ui.join(*blocks)


# ──────────────────────────────────────────────────────────────
# Intraday options: the layout the user received until Fri 18-Dec-2026 (commit ae85dec), restored at
# the user's request on 20-Dec: one header message, then one tree-style card per trade.
# Only the plan line changed, to state the current intraday exit rules. BTST uses the price ladder.
# ──────────────────────────────────────────────────────────────
DIVIDER = "──────────────────────"
INDEX_SYMBOLS = {"NIFTY", "SENSEX", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}
INTRADAY_PLAN = "Exit all at T2 or SL (T1 = checkpoint). Out at 90 min unless up 3%. Flat by 15:25."


def render_intraday_messages(selected, *, n_stock=0, n_index=0, batch_id=None) -> list:
    """[header, card 1, card 2, ...] in the Friday layout."""
    scan_time = ui.now_ist().strftime("%I:%M %p")
    header = (
        "⚡ <b>INTRADAY OPTIONS SCAN</b>\n"
        f"{DIVIDER}\n"
        f"🔍 <b>Setups:</b> <code>{len(selected)} Top Ranked ({n_stock} Stocks, {n_index} Index)</code>\n"
        "🛡️ <b>Shield:</b> <code>4-Layer Dyn SL</code>\n"
        f"🕒 <b>Time:</b>   <code>{scan_time} IST</code>\n"
        f"{DIVIDER}\n"
        "<i>Top algorithmic setups by momentum &amp; liquidity:</i>"
    )
    if batch_id:
        header += f"\n<b>Batch:</b> <code>{html.escape(str(batch_id))}</code>"
    msgs = [header]
    for i, c in enumerate(selected, 1):
        opt_type = str(c.get("option_type", c.get("type", "CE"))).upper()
        is_call = opt_type == "CE"
        is_index = str(c.get("symbol", "")).upper() in INDEX_SYMBOLS
        icon = ("🏛️ " if is_index else "") + ("🟢" if is_call else "🔴")
        symbol_esc = html.escape(str(c.get("symbol", "N/A")))
        strike = float(c.get("strike", 0) or 0)
        contract = html.escape(str(c.get("option_symbol") or f"{symbol_esc} {strike:.0f} {opt_type}"))
        spot = float(c.get("spot_price", 0) or 0)
        ltp = float(c.get("ltp", c.get("entry_price", 0)) or 0)
        sl = float(c.get("powerful_sl", c.get("sl", 0)) or 0)
        t1 = float(c.get("t1", 0) or 0)
        t2 = float(c.get("t2", 0) or 0)
        lots, lot_size = c.get("recommended_qty", 1), c.get("lot_size", 0)
        capital = float(c.get("capital_needed", 0) or 0)
        delta, iv = c.get("delta", "N/A"), c.get("iv", "N/A")
        sl_pts = abs(ltp - sl) if ltp and sl else 0.0
        t1_pts = abs(t1 - ltp) if ltp and t1 else 0.0
        t2_pts = abs(t2 - ltp) if ltp and t2 else 0.0
        warning = str(c.get("warning_tag", "") or "").strip()
        alt = float(c.get("conservative_strike", 0) or 0)
        lines = [f"{icon} <b>#{i} BUY {contract}</b>", DIVIDER,
                 f"⭐ <b>Score:</b> <b>{c.get('score', 0)}/100</b> • ⚡ <b>Delta:</b> <code>{delta}</code> • "
                 f"<b>IV:</b> <code>{iv}%</code>"]
        if warning:
            lines.append(f"🛡️ <b>Shield Tag:</b> <code>{html.escape(warning)}</code>")
        lines += ["", "💰 <b>TRADE LEVELS</b>"]
        if spot > 0:
            lines.append(f"├─ 📊 <b>Spot:</b>    <code>₹{spot:,.2f}</code> (ATM {strike:.0f})")
        if alt > 0 and alt != strike:
            lines.append(f"├─ 🛡️ <b>ITM Alt:</b>  <code>{alt:.0f} {opt_type}</code> (High Delta)")
        lines += [f"├─ 🟢 <b>Entry:</b>   <code>₹{ltp:,.2f}</code>",
                  f"├─ 🛑 <b>SL:</b>      <code>₹{sl:,.2f}</code> (<b>-{sl_pts:.2f} pts</b>)",
                  f"├─ 🥇 <b>T1:</b>      <code>₹{t1:,.2f}</code> (<b>+{t1_pts:.2f} pts</b>)",
                  f"└─ 🥈 <b>T2:</b>      <code>₹{t2:,.2f}</code> (<b>+{t2_pts:.2f} pts</b>)",
                  "", "📦 <b>POSITION SIZING</b>"]
        if capital > 0:
            lines += [f"├─ 🏷️ <b>Lots:</b>    <code>{lots} lots</code> ({lot_size} / lot)",
                      f"└─ 💵 <b>Capital:</b> <code>₹{capital:,.0f}</code>"]
        else:
            lines.append(f"└─ 🏷️ <b>Lots:</b> <code>{lots} lots</code> ({lot_size} / lot)")
        lines += [DIVIDER, f"⚡ <b>INTRADAY PLAN:</b> <i>{INTRADAY_PLAN}</i>"]
        msgs.append("\n".join(lines))
    return msgs


def render_options_scan(selected, *, is_btst: bool, batch_id=None, n_stock=0, n_index=0) -> str:
    title = "BTST signals" if is_btst else "Intraday options"
    icon = "🌙" if is_btst else "⚡"
    n = len(selected)
    sub = f"{ui.now_ist().strftime('%a %d %b · %H:%M')} · {n} setup{'s' if n != 1 else ''}"
    sub += f" · {n_stock} stock, {n_index} index" if (n_stock or n_index) else ""
    cards = [render_option_card(i, c, is_btst) for i, c in enumerate(selected, 1)]
    if is_btst:
        plan = ("Plan: stock options, sell all at the 09:15 open next day. "
                "Index options: 50% at T1, rest at T2 with stop moved to entry; flat by 11:00. "
                "Size is set on a 40% overnight gap.")
    else:
        plan = ("Plan: exit all at T2 or the stop (T1 is a checkpoint only). Time stop: out at 90 min unless up 3%. "
                "New entries 10:00-13:00 only; flat by 15:25.")
    return ui.scan_message(ui.header(icon, title, sub), cards,
                           [ui.note(plan), ui.footer(*(([batch_id] if batch_id else []) + ["paper signals, not advice"]))])


def render_no_btst(prices_ok: bool = True) -> str:
    """15:00 message for a day without a BTST trade, so silence never looks like a crash."""
    why = ("The scan ran; no stock or index option passed all the rules." if prices_ok else
           "The scan could not log in for live prices, so nothing was checked.")
    return ui.join(ui.header("🌙" if prices_ok else "⚠️", "No BTST today", ui.now_ist().strftime("%a %d %b · %H:%M")),
                   ui.note(why), ui.footer("paper"))


def send_no_btst_message(prices_ok: bool = True) -> bool:
    return _send_tg(render_no_btst(prices_ok))


def send_options_telegram_alerts(candidates, strategy_name="INTRADAY OPTIONS", *,
                                 exact_selection=False, batch_id=None, on_delivery=None):
    """
    Sends clean, mobile-optimized HTML formatted Telegram alerts for Options Scanners.
    """
    if not candidates:
        return

    is_btst = "BTST" in strategy_name.upper()
    title = "🌙 <b>BTST OVERNIGHT SCAN</b>" if is_btst else "⚡ <b>INTRADAY OPTIONS SCAN</b>"
    scan_time = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%I:%M %p")

    INDEX_SYMBOLS = {"NIFTY", "SENSEX", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}
    stock_cands = [c for c in candidates if str(c.get("symbol", "")).upper() not in INDEX_SYMBOLS]
    index_cands = [c for c in candidates if str(c.get("symbol", "")).upper() in INDEX_SYMBOLS]

    # Sort each group by score descending
    stock_cands.sort(key=lambda x: float(x.get("score", 0)), reverse=True)
    index_cands.sort(key=lambda x: float(x.get("score", 0)), reverse=True)

    # Balanced selection: Top stock options + Top index options (NIFTY & SENSEX)
    # Default cap is Top 5 candidates; additional included ONLY if high conviction (score >= 75)
    selected = stock_cands[:3] + index_cands[:2]
    all_sorted = sorted(candidates, key=lambda x: float(x.get("score", 0)), reverse=True)

    selected_final = []
    for c in all_sorted:
        score = float(c.get("score", 0))
        if len(selected_final) < 5:
            if c not in selected_final:
                selected_final.append(c)
        elif score >= 75:  # High conviction threshold
            if c not in selected_final:
                selected_final.append(c)
        else:
            break

    # The BTST scanner owns selection. Other callers retain their existing policy.
    selected = list(candidates) if exact_selection else selected_final
    if exact_selection and len(selected) > 5:
        raise ValueError("BTST exact selection exceeds five contracts")

    if not is_btst:
        msgs = render_intraday_messages(selected, n_stock=len(stock_cands), n_index=len(index_cands), batch_id=batch_id)
        header_sent = _send_tg(msgs[0])
        cards_sent = []
        for c, card in zip(selected, msgs[1:]):
            time.sleep(0.3)
            ok = _send_tg(card)
            cards_sent.append(ok)
            if on_delivery is not None:
                on_delivery(c, ok)
        return {"header_sent": header_sent, "cards_sent": cards_sent}

    message = render_options_scan(selected, is_btst=is_btst, batch_id=batch_id,
                                  n_stock=len(stock_cands), n_index=len(index_cands))
    delivered = _send_tg(message)
    header_sent = delivered
    cards_sent = [delivered] * len(selected)
    if on_delivery is not None:
        for c in selected:
            on_delivery(c, delivered)
    return {"header_sent": header_sent, "cards_sent": cards_sent}


def render_btst_exit(r: dict) -> str:
    gap = float(r.get("gap_pct", 0.0))
    cond = str(r.get("market_condition", "flat")).lower()
    entry, cur, sl = float(r.get("entry_price", 0)), float(r.get("current_price", 0)), float(r.get("powerful_sl", 0))
    if "up" in cond or gap > 0.5:
        icon, mkt = "🟢", "gap up"
    elif "down" in cond or gap < -0.5:
        icon, mkt = "🔴", "gap down"
    else:
        icon, mkt = "🟡", "flat open"
    move = (cur - entry) / entry * 100 if entry else 0.0
    blocks = [ui.header(icon, f"BTST exit check · {r.get('symbol', '')}", f"09:15 · market {gap:+.1f}% {mkt}"),
              ui.RULE,
              ui.table([("Entry", f"₹{entry:,.2f}", ""), ("Open", f"₹{cur:,.2f}", f"{move:+.1f}%"),
                        ("Stop", f"₹{sl:,.2f}", f"{(sl - entry) / entry * 100:+.1f}%" if entry else "")], "lrr"),
              ui.line("Do", ui.esc(ui.plain(r.get("final_recommendation", "Review position"))))]
    roll = r.get("rolling_available")
    if roll and roll.get("strategy") == "ROLL":
        blocks.append(ui.note(f"Roll option: sell at ₹{cur:,.2f}, buy next day at ₹{float(roll.get('day_2_entry', 0)):,.2f} "
                              f"(cost basis ₹{float(roll.get('cost_basis_reduced', 0)):,.2f})."))
    blocks.append(ui.footer("paper"))
    return ui.join(*blocks)


def send_btst_exit_telegram_alert(exit_recommendation: dict):
    """9:15 AM BTST exit decision."""
    return _send_tg(render_btst_exit(exit_recommendation))
