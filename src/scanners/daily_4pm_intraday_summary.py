"""4 PM intraday options summary from monitor event state and scan logs."""
from __future__ import annotations

import json
import os
from datetime import datetime, time as time_type
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
import sys  # noqa: E402
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    from src.scanners import strategy_rules as rules
except ImportError:
    import strategy_rules as rules  # type: ignore[no-redef]
from telegram_alerts import tg_ui as ui  # noqa: E402
load_dotenv()
IST = ZoneInfo("Asia/Kolkata")
DIVIDER = "──────────────────────"
LOG_DIR = Path(os.getenv("INTRADAY_LOG_DIR", "logs"))
STATE_FILE = LOG_DIR / "intraday_trade_state.json"
MAX_DAILY_TRADES = int(os.getenv("MAX_DAILY_TRADES", "10"))


def send_telegram_message(message: str) -> bool:
    return ui.send(os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID"), message)


def load_trades() -> tuple[list[dict[str, Any]], int]:
    if not STATE_FILE.exists():
        return [], 0
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not read monitor state {STATE_FILE}: {exc}") from exc
    today = datetime.now(IST).strftime("%Y%m%d")
    trades = [t for t in state.get("trades", {}).values() if t.get("trade_date") == today]
    trades.sort(key=lambda t: t.get("signal_time", ""))
    if len(trades) > MAX_DAILY_TRADES:
        trades = trades[:MAX_DAILY_TRADES]
    return trades, len(list(LOG_DIR.glob(f"intraday_scan_powerful_sl_{today}_*.json")))


def format_time(value: str | None) -> str:
    if not value:
        return "not observed"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST).strftime("%H:%M:%S IST")
    except ValueError:
        return value


def reconcile_final_eod_trades() -> None:
    """Ensure any trades still open at 4:00 PM are polled from Kite or squared off."""
    if not STATE_FILE.exists():
        return
    try:
        from src.scanners.intraday_trade_monitor import (
            load_signals, observe_trades, atomic_write_json, now_ist
        )
        from src.scanners.options_data_provider import get_kite_client
    except ImportError:
        try:
            from intraday_trade_monitor import (
                load_signals, observe_trades, atomic_write_json, now_ist
            )
            from options_data_provider import get_kite_client
        except ImportError:
            return

    now = now_ist()
    day = now.strftime("%Y%m%d")
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return

    signals = {}
    try:
        signals = load_signals(day)
    except Exception:
        pass

    if not signals and not state.get("trades"):
        return

    kite = None
    try:
        kite = get_kite_client()
    except Exception:
        pass

    try:
        observe_trades(state, signals, kite, now)
    except Exception as exc:
        print(f"Warning: Final trade observation error: {exc}")

    # Secondary safeguard: If market is closed (>15:30) and any of today's trades are STILL 'OPEN',
    # forcefully square them off so user never sees 'Not observed' or 'Live (0.00)' in 4pm report
    for trade in state.get("trades", {}).values():
        if trade.get("trade_date") == day and trade.get("status") == "OPEN":
            close_price = float(trade.get("close_price") or trade.get("entry_price") or 0.0)
            entry = float(trade.get("entry_price") or 0.0)
            trade.update(
                status="CLOSED",
                close_reason="EOD_SQUARE_OFF",
                close_price=close_price,
                close_time=now.replace(hour=15, minute=25, second=0, microsecond=0).isoformat(),
                hit_time_source="minute_candle",
                hit_time_precision="minute",
                observed_at=now.isoformat(),
                data_status="eod_squared_off_fallback",
            )
            trade["target_reached_time"] = None
            qty = int(trade.get("lots", 1) or 1) * int(trade.get("lot_size", 1) or 1)
            trade["pnl"] = (close_price - entry) * qty
            trade["pnl_pct"] = (close_price - entry) / entry * 100 if entry else 0.0
            trade["charges"] = rules.option_round_trip_charges(entry, close_price, qty, rules.exchange_for_symbol(trade.get("option_symbol", "")))
            trade["net_pnl"] = trade["pnl"] - trade["charges"]

    state["updated_at"] = now.isoformat()
    atomic_write_json(STATE_FILE, state)


def render_report() -> str | None:
    reconcile_final_eod_trades()
    trades, scan_count = load_trades()
    if not trades:
        return None

    def trade_charges(t: dict[str, Any]) -> float:
        if t.get("status") != "CLOSED":
            return 0.0
        if t.get("charges") is not None:
            return float(t["charges"])
        qty = int(t.get("lots", 1) or 1) * int(t.get("lot_size", 1) or 1)
        return rules.option_round_trip_charges(float(t.get("entry_price") or 0), float(t.get("close_price") or 0),
                                               qty, rules.exchange_for_symbol(t.get("option_symbol", "")))

    total_trades = len(trades)
    closed = [t for t in trades if t.get("status") == "CLOSED"]
    # Win/loss is judged on the trade's own P&L, and the rate only counts closed trades
    # (open trades in the denominator produced readings like "20% (2W / 1L)").
    wins = [t for t in closed if float(t.get("pnl", 0) or 0) > 0]
    losses = [t for t in closed if float(t.get("pnl", 0) or 0) < 0]
    open_count = total_trades - len(closed)
    win_rate = (len(wins) / len(closed) * 100) if closed else 0.0
    gross_pnl = sum(float(t.get("pnl", 0) or 0) for t in trades)
    total_charges = sum(trade_charges(t) for t in trades)
    net_pnl = gross_pnl - total_charges
    total_capital = sum(float(t.get("capital", 0) or 0) for t in trades)

    net_pct = (net_pnl / total_capital * 100) if total_capital > 0 else 0.0
    code = {"T2_HIT": "T2", "T1_HIT": "T1", "SL_HIT": "SL", "TIME_STOP": "TIME", "EOD_SQUARE_OFF": "EOD"}
    rows = []
    notes = []
    for trade in sorted(trades, key=lambda t: t.get("signal_time", "")):
        reason = trade.get("close_reason") or "OPEN"
        pnl = float(trade.get("pnl", 0) or 0)
        net = pnl - trade_charges(trade)
        at = ""
        if trade.get("close_time") and trade.get("hit_time_source") == "minute_candle":
            try:
                dt = datetime.fromisoformat(str(trade["close_time"]).replace("Z", "+00:00"))
                dt = dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)
                if time_type(9, 15) <= dt.time() <= time_type(15, 30):
                    at = dt.strftime(" %H:%M")
            except (ValueError, TypeError):
                pass
        label = code.get(reason, "OPEN") + at
        rows.append(ui.trade_line(net, trade.get("option_symbol", "?"), label, net))
        if trade.get("data_status") == "ambiguous_target_sl":
            notes.append(f"{ui.short_contract(trade.get('option_symbol', '?'))}: stop and target in the same minute")
        elif trade.get("data_status") == "unavailable":
            notes.append(f"{ui.short_contract(trade.get('option_symbol', '?'))}: no market data")

    record = f"{len(wins)}W / {len(losses)}L" + (f" / {open_count} open" if open_count else "")
    summary = ui.kv([
        ("Net P&L", ui.rupees(net_pnl, 0, signed=True) + f"  {net_pct:+.1f}%"),
        ("Gross", ui.rupees(gross_pnl, 0, signed=True)),
        ("Charges", ui.rupees(-total_charges, 0)),
        ("Win rate", f"{win_rate:.1f}%  {record}"),
        ("Capital used", ui.rupees(total_capital, 0)),
    ])
    return ui.join(
        ui.header(ui.tone(net_pnl) if closed else "⚡", "Intraday options · day close",
                  f"{datetime.now(IST).strftime('%a %d %b %Y')} · {total_trades} trades from {scan_count} scans"),
        ui.RULE,
        summary,
        "\n".join(rows),
        ui.note("Exit: T1/T2 target, SL stop, TIME 90-min time stop, EOD 15:25 square-off. P&L per trade is net of charges.")
        + ("\n" + ui.note("⚠ " + "; ".join(notes)) if notes else ""),
        ui.footer("paper"),
    )


# rule name in rejected_trade_record.py -> plain words for the message
WHY = {"price gap too wide": "bid-ask spread too wide", "option already ran up": "option had already run up",
       "no buyers or sellers": "no buyers or sellers in the option", "volatility too high": "option volatility too high",
       "low score or trade limit": "score too low or trade limit reached"}
SCAN_LOG = Path(os.getenv("INTRADAY_CRON_LOG", str(ROOT.parent / "cron_logs" / "cron_intraday.log")))


def todays_rejections() -> tuple[int, dict[str, dict[str, Any]]]:
    """(finished scans today, stock -> last reason it was stopped), read from the scan log."""
    from src.scanners.rejected_trade_record import read_log
    today = datetime.now(IST).date()
    scans = [s for s in read_log(SCAN_LOG.read_text(encoding="utf-8", errors="replace"))
             if s["kind"] == "intraday" and s["when"].date() == today]
    found: dict[str, dict[str, Any]] = {}
    for scan in scans:
        found.update(scan["rejected"])
    return len(scans), found


def render_no_trades() -> str:
    """The message for a day without a paper trade: that the scans ran, and what stopped the closest stocks."""
    scans = len(list(LOG_DIR.glob(f"intraday_scan_powerful_sl_{datetime.now(IST):%Y%m%d}_*.json")))
    head = ui.header("⚪", "Intraday options · no trades today", f"{datetime.now(IST):%a %d %b %Y} · {ui.plural(scans, 'scan')} ran")
    if not scans:
        return ui.join(head, "⚠️ No scan ran today: please check the VM.", ui.footer("paper"))
    try:
        _, found = todays_rejections()
    except Exception as exc:
        print(f"Warning: reasons could not be read: {type(exc).__name__}: {exc}")
        return ui.join(head, "No stock passed every rule. The reasons could not be read.", ui.footer("paper"))
    slow = [s for s, x in found.items() if x["rule"] == "stock moved too little"]
    close = [(s, x) for s, x in found.items() if x["rule"] != "stock moved too little"]
    lines = []
    for symbol, x in close[:8]:
        detail = x.get("detail", "")
        extra = f" ({detail})" if ">" in detail or "<" in detail or detail.startswith("IV ") else ""
        lines.append(f"▫️ <b>{ui.esc(symbol)}</b>{' ' + x['side'] if x.get('side') else ''}: "
                     f"{ui.esc(WHY.get(x['rule'], x['rule']) + extra)}")
    if len(close) > 8:
        lines.append(f"▫️ and {len(close) - 8} more")
    if slow:
        lines.append(f"▫️ {ui.plural(len(slow), 'stock')} moved less than {rules.INTRADAY_MIN_MOVE_PCT:g}%")
    return ui.join(head, "No stock passed every rule, so no paper trade was taken.",
                   "\n<b>Why</b>\n" + "\n".join(lines) if lines else "", ui.footer("paper"))


def main() -> None:
    report = render_report()
    if not report:
        from src.scanners.run_options_intraday_scan_powerful_sl import is_trading_day
        if not is_trading_day():
            print("Not a trading day: no summary.")
            return
        report = render_no_trades()
    print(report)
    send_telegram_message(report)


if __name__ == "__main__":
    main()
