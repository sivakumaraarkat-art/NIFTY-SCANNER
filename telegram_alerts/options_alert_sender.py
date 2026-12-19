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

load_dotenv()

DIVIDER = "──────────────────────"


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


def _catalyst(c) -> str:
    """Short, emoji-free reason for the trade."""
    raw = str(c.get("sentiment_catalyst", ""))
    tags = []
    if "DUAL CONFIRMED" in raw.upper():
        tags.append("news + volume")
    if "REPEATED CONVICTION" in raw.upper():
        tags.append("repeat signal")
    meta = c.get("meta") or c.get("news_meta") or {}
    headline = meta.get("headline") or meta.get("title") if isinstance(meta, dict) else None
    if headline:
        tags.append(str(headline)[:70])
    return " · ".join(tags)


def render_option_card(i: int, c: dict, is_btst: bool) -> str:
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
    facts = [str(c.get("option_symbol", "")), f"score {c.get('score', '—')}"]
    if c.get("delta") not in (None, "N/A"):
        facts.append(f"Δ {abs(float(c['delta'])):.2f}")
    if c.get("iv") not in (None, "N/A"):
        facts.append(f"IV {float(c['iv']):.0f}%")
    sizing = [("Size", f"{lots} × {lot_size}"), ("Capital", ui.rupees(capital, 0))]
    if max_risk is not None:
        sizing.append(("Loss at stop", ui.rupees(float(max_risk), 0)))
    if is_btst and gap_risk:
        sizing.append(("Gap risk 40%", ui.rupees(float(gap_risk), 0)))
    blocks = [
        f"{dot} <b>{i} · BUY {ui.esc(symbol)} {strike:,.0f} {opt_type}</b>",
        ui.note(" · ".join(facts)),
        ui.levels_table(entry, sl, t1, t2 if is_btst else None),
        ui.kv(sizing),
    ]
    why = _catalyst(c)
    if why:
        blocks.append(ui.line("Why", ui.esc(why)))
    warn = str(c.get("warning_tag", "")).strip()
    if warn:
        blocks.append(ui.note("⚠ " + re.sub(r"[^\w\s%().:+/-]", "", warn).strip()))
    return ui.join(*blocks)


def render_options_scan(selected, *, is_btst: bool, batch_id=None, n_stock=0, n_index=0) -> str:
    title = "BTST overnight" if is_btst else "Intraday options"
    icon = "🌙" if is_btst else "⚡"
    n = len(selected)
    sub = f"{n} setup{'s' if n != 1 else ''} · {n_stock} stock, {n_index} index"
    if batch_id:
        sub += f" · {batch_id}"
    cards = [render_option_card(i, c, is_btst) for i, c in enumerate(selected, 1)]
    if is_btst:
        plan = ("Plan: 50% at T1, rest at T2 with stop moved to entry; flat by 11:00 next day. "
                "A gap below the stop fills at the open, so size is set on a 40% gap.")
    else:
        plan = ("Plan: exit all at T1 or the stop. Time stop: out at 90 min unless up 3%. "
                "No new entries after 13:00; flat by 15:25.")
    return ui.join(ui.header(icon, title, sub), ui.RULE, f"\n{ui.THIN}\n".join(cards), ui.RULE,
                   ui.note(plan), ui.footer("paper signals, not advice"))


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

    message = render_options_scan(selected, is_btst=is_btst, batch_id=batch_id,
                                  n_stock=len(stock_cands), n_index=len(index_cands))
    delivered = _send_tg(message)
    header_sent = delivered
    cards_sent = [delivered] * len(selected)
    if on_delivery is not None:
        for c in selected:
            on_delivery(c, delivered)
    return {"header_sent": header_sent, "cards_sent": cards_sent}


def send_btst_exit_telegram_alert(exit_recommendation: dict):
    """
    Sends a dedicated 9:15 AM BTST Exit Decision alert with compact formatting.
    """
    market_cond = str(exit_recommendation.get("market_condition", "flat")).lower()
    gap_pct = float(exit_recommendation.get("gap_pct", 0.0))
    entry = float(exit_recommendation.get("entry_price", 0.0))
    current = float(exit_recommendation.get("current_price", 0.0))
    sl = float(exit_recommendation.get("powerful_sl", 0.0))
    recom = exit_recommendation.get("final_recommendation", "Review position")
    symbol = exit_recommendation.get("symbol", "NIFTY/STOCK")

    if "up" in market_cond or gap_pct > 0.5:
        gap_emoji = "GAP UP 🚀"
        icon_hdr = "🟢"
    elif "down" in market_cond or gap_pct < -0.5:
        gap_emoji = "GAP DOWN ⚠️"
        icon_hdr = "🔴"
    else:
        gap_emoji = "FLAT ⚖️"
        icon_hdr = "🟡"

    pnl_pts = current - entry
    pnl_pct = (pnl_pts / entry * 100.0) if entry else 0.0
    pnl_sign = "+" if pnl_pts >= 0 else ""
    pnl_icon = "🟢" if pnl_pts >= 0 else "🔴"

    lines = [
        f"{icon_hdr} <b>BTST SMART EXIT (09:15 AM)</b>",
        f"{DIVIDER}",
        f"🏷️ <b>Symbol:</b> <code>{html.escape(str(symbol))}</code>",
        f"📈 <b>Market:</b> <b>{gap_pct:+.1f}%</b> ({gap_emoji})",
        "",
        "💰 <b>POSITION AUDIT</b>",
        f"├─ 🟢 <b>Entry:</b>   <code>₹{entry:,.2f}</code>",
        f"├─ ⚡ <b>Open:</b>    <code>₹{current:,.2f}</code>",
        f"├─ 📈 <b>P&L:</b>     {pnl_icon} <b>{pnl_sign}{pnl_pts:.2f} ({pnl_pct:+.1f}%)</b>",
        f"└─ 🛑 <b>SL:</b>      <code>₹{sl:,.2f}</code>",
        "",
        "🎯 <b>RECOMMENDATION:</b>",
        f"<b>{html.escape(str(recom))}</b>",
    ]

    rolling = exit_recommendation.get("rolling_available")
    if rolling and rolling.get("strategy") == "ROLL":
        lines.extend([
            "",
            "🔄 <b>ROLLING RECOVERY:</b>",
            f"├─ Sell current at <code>₹{current:,.2f}</code>.",
            f"└─ Buy D+1 @ <code>₹{rolling.get('day_2_entry', 0):,.2f}</code> (Basis: <code>₹{rolling.get('cost_basis_reduced', 0):,.2f}</code>).",
        ])

    lines.extend([
        f"{DIVIDER}",
        "✅ <i>Execution ready. Manage risk per plan.</i>",
    ])

    _send_tg("\n".join(lines))
