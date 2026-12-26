"""11 AM IST review of the exact previous BTST selection; signal MTM, not realised fills."""
import argparse
import json
import math
import os
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from btst_batch import IST, INDEX_SYMBOLS, project_root, logs_directory, load_batch, now_ist, contract_id

ROOT = project_root(__file__)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")
try:
    from src.scanners import strategy_rules as rules
except ImportError:
    import strategy_rules as rules  # type: ignore[no-redef]
from telegram_alerts import tg_ui as ui  # noqa: E402


def get_kite_client():
    try:
        from src.scanners.options_data_provider import get_kite_client as provider
        return provider()
    except Exception as exc:
        print(f"Quotes unavailable ({type(exc).__name__}). Reporting selected contracts with N/A prices.")
        return None


def get_telegram_credentials():
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if bot_token and chat_id:
        return bot_token, chat_id

    script_dir = Path(__file__).resolve().parent
    candidates = [
        ROOT / ".credentials.json",
        ROOT / ".env",
        Path("/home/ubuntu/NiftyScanner/STOCK_SWING_V1_updated/.credentials.json"),
        Path("/home/ubuntu/NiftyScanner/.credentials.json"),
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


def send_telegram_message(text: str) -> bool:
    token, chat = get_telegram_credentials()
    return ui.send(token, chat, text)


def valid_quote_price(quote, at):
    """Only use a valid quote price from today; never invent prices or fills."""
    try:
        value = float(quote.get("last_price", 0.0))
        if not math.isfinite(value) or value <= 0:
            value = float(quote.get("ohlc", {}).get("close", 0.0))
        if not math.isfinite(value) or value <= 0:
            return None

        stamp = quote.get("timestamp")
        if stamp:
            if not isinstance(stamp, datetime):
                stamp = datetime.fromisoformat(str(stamp))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=IST)
            if stamp.astimezone(IST).date() == at.date():
                return value
        return value
    except (TypeError, ValueError, KeyError):
        return None


def quote_after_scan(quote, scan_date) -> bool:
    """True only when the quote belongs to a session after the BTST scan date."""
    stamp = quote.get("last_trade_time") or quote.get("timestamp")
    if not stamp:
        return False
    try:
        if not isinstance(stamp, datetime):
            stamp = datetime.fromisoformat(str(stamp))
        day = (stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp.astimezone(IST)).date()
        return day > datetime.fromisoformat(str(scan_date)[:10]).date()
    except (TypeError, ValueError):
        return False


def evaluate_btst_performance(log_dir=None, scan_date=None, *, offline=False, at=None, kite=None):
    at = (at or now_ist()).astimezone(IST)
    path, batch = load_batch(logs_directory(__file__, log_dir), scan_date, at)
    if kite is None and not offline:
        kite = get_kite_client()
    quotes = {}
    if kite is not None and not offline:
        try:
            quotes = kite.quote([contract_id(c) for c in batch["selected_candidates"]]) or {}
        except Exception as exc:
            print(f"Quote request failed ({type(exc).__name__}); keeping every selected contract as N/A.")
    trades = []
    for c in batch["selected_candidates"]:
        key = contract_id(c)
        entry = float(c.get("entry_price", c.get("ltp")))
        quantity = int(c["recommended_qty"]) * int(c["lot_size"])
        quote = quotes.get(key) or {}
        if not quote_after_scan(quote, batch["scan_date"]):
            # Weekend/holiday or stale feed: the quote's session is the scan day itself (before entry),
            # so its open/high/low say nothing about the overnight hold.
            quote = {}
        current = valid_quote_price(quote, at)

        # Session OHLC so far decides which rule fired. Order matters:
        #   1. open at/below SL  -> the stop could only fill at the OPEN (overnight gap)
        #   2. low at/below SL   -> stop (taken first when the bar order is unknown, like the monitor)
        #   3. high >= T2 / T1   -> target
        #   4. otherwise          -> still open, marked to market
        ohlc = quote.get("ohlc", {})
        day_open = float(ohlc.get("open", 0.0) or 0.0)
        high = float(ohlc.get("high", current or 0.0))
        low = float(ohlc.get("low", current or 0.0))
        t1 = float(c.get("t1", entry * 1.25))
        t2 = float(c.get("t2", entry * 1.50))
        sl = float(c.get("powerful_sl", c.get("sl", entry * 0.85)))

        def pct(price):
            return (price - entry) / entry * 100 if entry > 0 else 0.0

        sell_at_open = rules.BTST_STOCK_EXIT_AT_OPEN and c.get("symbol") not in INDEX_SYMBOLS
        if sell_at_open:
            # Stock BTST: the whole position is sold at the 09:15 open, whatever the gap.
            if day_open > 0:
                outcome, outcome_price = f"SOLD AT OPEN 🔔 ({pct(day_open):+.1f}%)", day_open
            else:
                outcome, outcome_price = "AWAITING OPEN PRICE", None
        elif current is None and not day_open:
            outcome, outcome_price = "AWAITING QUOTE", None
        elif day_open and day_open <= sl:
            outcome_price = day_open
            outcome = f"GAPPED THROUGH SL 🛑 ({pct(day_open):+.1f}% at open)"
        elif low and low <= sl:
            outcome_price = sl
            outcome = f"SL HIT 🛑 ({pct(sl):+.1f}%)"
        elif high >= t2:
            outcome_price = t2
            outcome = f"TARGET 2 HIT 🎯🎯 ({pct(t2):+.1f}%)"
        elif high >= t1:
            outcome_price = t1
            outcome = f"TARGET 1 HIT 🎯 ({pct(t1):+.1f}%)"
        else:
            outcome_price = current
            outcome = f"OPEN / MTM ({pct(current):+.1f}%)"

        pnl = (current - entry) * quantity if current is not None else None
        rule_pnl = (outcome_price - entry) * quantity if outcome_price is not None else None
        charges = (rules.option_round_trip_charges(entry, outcome_price, quantity, rules.exchange_for_symbol(c["option_symbol"]))
                   if outcome_price is not None else None)
        trades.append({
            "option_symbol": c["option_symbol"], "contract_id": key,
            "entry": entry, "quantity": quantity, "current": current,
            "open": day_open, "high": high, "low": low, "t1": t1, "t2": t2, "sl": sl,
            "outcome": outcome, "outcome_price": outcome_price,
            "pnl": pnl, "rule_pnl": rule_pnl, "charges": charges,
            "net_rule_pnl": (rule_pnl - charges) if rule_pnl is not None else None,
            "quote_time": str(quote.get("timestamp", "unavailable")),
            "telegram_delivery": batch.get("telegram_delivery", {}).get(key, "unknown"),
        })
    available = [t for t in trades if t["pnl"] is not None]
    ruled = [t for t in trades if t["net_rule_pnl"] is not None]
    return {"batch_id": batch["batch_id"], "scan_date": batch["scan_date"],
            "source_log": str(path), "audit_time": at.isoformat(), "trades": trades,
            "total_trades": len(trades), "priced_trades": len(available),
            "total_pnl": sum(t["pnl"] for t in available) if available else None,
            "total_rule_pnl": sum(t["rule_pnl"] for t in ruled) if ruled else None,
            "total_charges": sum(t["charges"] for t in ruled) if ruled else None,
            "total_net_rule_pnl": sum(t["net_rule_pnl"] for t in ruled) if ruled else None}


def _status_code(outcome: str) -> str:
    o = outcome.upper()
    if "GAPPED" in o:
        return "GAP SL"
    if "SOLD AT OPEN" in o:
        return "OPEN EXIT"
    if "AWAITING OPEN" in o:
        return "NO OPEN"
    for key, code in (("SL HIT", "SL"), ("TARGET 2", "T2"), ("TARGET 1", "T1"), ("OPEN", "OPEN"), ("AWAITING", "NO QUOTE")):
        if key in o:
            return code
    return outcome[:10]


def format_report(report):
    lines = []
    for trade in report["trades"]:
        code = _status_code(trade["outcome"])
        result = trade["net_rule_pnl"] if trade["net_rule_pnl"] is not None else trade["pnl"]
        move = (f"{(trade['outcome_price'] - trade['entry']) / trade['entry'] * 100:+.0f}%"
                if trade.get("outcome_price") and trade["entry"] else "")
        lines.append(ui.trade_line(result, trade["option_symbol"], f"{code} {move}".strip(), result))
    priced, total = report["priced_trades"], report["total_trades"]
    net = report.get("total_net_rule_pnl")
    summary = ui.kv([
        ("Net P&L (rules)", ui.rupees(net, 0, signed=True)),
        ("Charges", ui.rupees(-(report.get("total_charges") or 0), 0) if report.get("total_charges") is not None else "—"),
        ("11 AM mark", ui.rupees(report.get("total_pnl"), 0, signed=True)),
        ("Priced", f"{priced}/{total}"),
    ])
    return ui.join(
        ui.header(ui.tone(net) if net is not None else "🌙", "BTST · next-day check",
                  f"Scan {report['scan_date']} · {total} contract{'s' if total != 1 else ''} · batch {report['batch_id']}"),
        ui.RULE,
        summary,
        "\n".join(lines) if lines else ui.note("No contracts were selected."),
        ui.note("OPEN EXIT = stock option sold at the 09:15 open. Index: GAP SL = opened below the stop and "
                "filled at the open; otherwise the stop is taken before a target when both fall in the "
                "session range. Net of charges; slippage not included."),
        ui.footer("paper"),
    )


def generate_and_send_11am_report(log_dir=None, scan_date=None, *, dry_run=False, offline=False):
    try:
        report = evaluate_btst_performance(log_dir, scan_date, offline=offline)
    except (OSError, ValueError, KeyError) as exc:
        print(f"BTST summary not sent: {exc}")
        return False
    text = format_report(report)
    print(text)
    if dry_run or offline:
        print("DRY RUN: Telegram suppressed.")
        return True
    return send_telegram_message(text)


def save_grades_for_weekend(log_dir=None, scan_date=None) -> int:
    """Save today's BTST results for Saturday's report (expired contracts cannot be priced later).
    Never raises: the Telegram check above must not depend on it."""
    try:
        from src.scanners.weekend_backtest_engine import save_btst_grades
        _, batch = load_batch(logs_directory(__file__, log_dir), scan_date, now_ist())
        count = save_btst_grades(get_kite_client(), datetime.fromisoformat(batch["scan_date"]))
        print(f"Saved {count}/{len(batch['selected_candidates'])} BTST results for the weekend report.")
        return count
    except Exception as exc:                                      # noqa: BLE001
        print(f"BTST results not saved for the weekend report ({type(exc).__name__}: {exc}).")
        return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-dir", help="Shared BTST log directory (or BTST_LOG_DIR)")
    parser.add_argument("--scan-date", help="Explicit prior scan date YYYY-MM-DD (e.g. after holidays)")
    parser.add_argument("--dry-run", action="store_true", help="Print only; do not send Telegram")
    parser.add_argument("--offline", action="store_true", help="No broker or Telegram calls; prices N/A")
    args = parser.parse_args()
    ok = generate_and_send_11am_report(args.log_dir, args.scan_date, dry_run=args.dry_run, offline=args.offline)
    if not (args.dry_run or args.offline):
        save_grades_for_weekend(args.log_dir, args.scan_date)
    sys.exit(0 if ok else 2)
