"""
crude_daily_summary.py
=====================
Generates a daily MCX Crude Oil trade summary (same format as 4PM intraday options summary),
showing number of trades, target hits, SL hits, and net P&L.

Usage:
    python src/scanners/crude_daily_summary.py
"""

from __future__ import annotations

import html
import json
import os
import sys
from datetime import datetime, time as time_type
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IST = __import__("zoneinfo").ZoneInfo("Asia/Kolkata")

LOG_DIR = Path(os.getenv("INTRADAY_LOG_DIR", "logs"))
STATE_FILE = LOG_DIR / "crude_trade_state.json"
DIVIDER = "──────────────────────"


def now_ist() -> datetime:
    return datetime.now(IST)


def load_trades() -> List[Dict[str, Any]]:
    if not STATE_FILE.exists():
        return []
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    today = now_ist().strftime("%Y%m%d")
    trades = [t for t in state.get("trades", {}).values() if t.get("trade_date") == today]
    trades.sort(key=lambda t: t.get("signal_time", ""))
    return trades


def render_report() -> str | None:
    trades = load_trades()
    if not trades:
        return None

    total_trades = len(trades)
    wins = [
        t for t in trades
        if t.get("close_reason") in {"T1_HIT", "T2_HIT"}
        or (t.get("close_reason") == "EOD_SQUARE_OFF" and float(t.get("pnl", 0) or 0) > 0)
    ]
    losses = [
        t for t in trades
        if t.get("close_reason") == "SL_HIT"
        or (t.get("close_reason") == "EOD_SQUARE_OFF" and float(t.get("pnl", 0) or 0) < 0)
    ]
    open_count = sum(1 for t in trades if t.get("status") == "OPEN")
    win_rate = (len(wins) / total_trades * 100) if total_trades > 0 else 0.0
    net_pnl = sum(float(t.get("pnl", 0) or 0) for t in trades)
    total_capital = sum(float(t.get("capital", 0) or 0) for t in trades)

    t1_hits = sum(1 for t in trades if t.get("close_reason") == "T1_HIT")
    t2_hits = sum(1 for t in trades if t.get("close_reason") == "T2_HIT")
    sl_hits = sum(1 for t in trades if t.get("close_reason") == "SL_HIT")
    eod_count = sum(1 for t in trades if t.get("close_reason") == "EOD_SQUARE_OFF")

    lines = [
        "🛢️ <b>DAILY CRUDE OIL SUMMARY (MCX)</b>", DIVIDER,
        f"📅 <b>Date:</b>          <code>{now_ist().strftime('%d-%b-%Y')}</code>",
        f"🔍 <b>Total Setups:</b>  <code>{total_trades}</code>",
        f"🎯 <b>T1 Hits:</b>       <code>{t1_hits}</code>",
        f"🚀 <b>T2 Hits:</b>       <code>{t2_hits}</code>",
        f"🛑 <b>SL Hits:</b>       <code>{sl_hits}</code>",
        f"⏱️ <b>EOD Square-off:</b> <code>{eod_count}</code>",
        f"🟡 <b>Still Open:</b>     <code>{open_count}</code>",
        f"📊 <b>Win Rate:</b>      <b>{win_rate:.1f}%</b> ({len(wins)}W / {len(losses)}L)", DIVIDER,
        "💰 <b>CRUDE TRADE-BY-TRADE P&L BREAKDOWN</b>",
    ]

    for i, trade in enumerate(trades, 1):
        symbol = html.escape(str(trade.get("symbol", "unknown")))
        entry = float(trade.get("entry_price", 0) or 0)
        reason = trade.get("close_reason", "OPEN")
        close_price = float(trade.get("close_price", 0) or 0)
        pnl = float(trade.get("pnl", 0) or 0)
        pnl_pct = float(trade.get("pnl_pct", 0) or 0)
        opt_type = trade.get("opt_type", "")
        strike = trade.get("strike", 0)
        role = trade.get("role", "")

        if reason == "T2_HIT":
            status_str = "<b>TARGET 2 HIT 🔥</b>"
            icon = "🟢"
        elif reason == "T1_HIT":
            status_str = "<b>TARGET 1 HIT 🎯</b>"
            icon = "🟢"
        elif reason == "SL_HIT":
            status_str = "<b>SL HIT 🛑</b>"
            icon = "🔴"
        elif reason == "EOD_SQUARE_OFF":
            tag = "PROFIT" if pnl > 0 else ("LOSS" if pnl < 0 else "FLAT")
            icon = "🟢" if pnl > 0 else ("🔴" if pnl < 0 else "⚪")
            status_str = f"<b>EOD SQUARED OFF ⏱️ ({tag})</b>"
        elif reason == "OPEN" or reason is None:
            status_str = "<b>OPEN (Live)</b>"
            icon = "🟡"
        else:
            status_str = f"<b>{reason}</b>"
            icon = "🟡"

        pnl_str = f"+₹{pnl:,.2f}" if pnl >= 0 else f"-₹{abs(pnl):,.2f}"
        pct_str = f"+{pnl_pct:.1f}%" if pnl_pct >= 0 else f"{pnl_pct:.1f}%"

        lines.extend([
            f"\n{icon} <b>#{i} {symbol}</b> <code>({role})</code>",
            f"├─ Type: <code>{opt_type} Strike {int(strike)}</code> | Entry: <code>₹{entry:.1f}</code>",
            f"├─ Exit: <code>₹{close_price:.1f}</code> | SL: <code>₹{float(trade.get('stop_loss', 0) or 0):.1f}</code>",
            f"├─ Targets: T1 <code>₹{float(trade.get('target_1', 0) or 0):.1f}</code> | T2 <code>₹{float(trade.get('target_2', 0) or 0):.1f}</code>",
            f"├─ Status: {status_str}",
            f"└─ P&L: <b>{pnl_str}</b> (<b>{pct_str}</b>)",
        ])

    net_pnl_str = f"+₹{net_pnl:,.2f}" if net_pnl >= 0 else f"-₹{abs(net_pnl):,.2f}"
    net_pct = (net_pnl / total_capital * 100) if total_capital > 0 else 0.0

    lines.extend([
        DIVIDER,
        f"💼 <b>TOTAL CAPITAL:</b> <code>₹{total_capital:,.0f}</code>",
        f"💰 <b>NET P&L TODAY:</b>  <b>{net_pnl_str}</b> (<b>{net_pct:+.1f}%</b>)",
        DIVIDER,
        "<i>Crude oil trades tracked via crude_master_analyzer signals + live Kite quote observation.</i>"
    ])
    return "\n".join(lines)


def send_telegram_message(message: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram credentials missing; report printed locally only.")
        return False

    import requests
    chunks = []
    if len(message) <= 3800:
        chunks = [message]
    else:
        current_chunk = []
        current_len = 0
        for line in message.split("\n"):
            if current_len + len(line) + 1 > 3800 and current_chunk:
                chunks.append("\n".join(current_chunk))
                current_chunk = [line]
                current_len = len(line)
            else:
                current_chunk.append(line)
                current_len += len(line) + 1
        if current_chunk:
            chunks.append("\n".join(current_chunk))

    success = True
    for chunk in chunks:
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat, "text": chunk, "parse_mode": "HTML", "disable_web_page_preview": True},
                timeout=15,
            )
            response.raise_for_status()
        except Exception as exc:
            print(f"Telegram delivery error: {exc}")
            success = False
    return success


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="MCX Crude Oil Daily Trade Summary")
    parser.add_argument("--telegram", action="store_true", help="Send summary to Telegram")
    args = parser.parse_args()

    report = render_report()
    if not report:
        print("No crude oil trade records found for today.")
        return
    print(report)
    if args.telegram:
        send_telegram_message(report)


if __name__ == "__main__":
    main()
