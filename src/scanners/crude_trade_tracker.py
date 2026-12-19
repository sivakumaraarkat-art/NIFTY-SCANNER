"""
crude_trade_tracker.py
=====================
Saves MCX Crude Oil signals from crude_master_analyzer.py to a state JSON file,
and can observe T1/T2/SL hits using live Kite quotes.

Usage:
    python src/scanners/crude_trade_tracker.py --save-signals    # after running crude_master_analyzer
    python src/scanners/crude_trade_tracker.py --observe         # poll live quotes and update hits
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, time as time_type
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IST = __import__("zoneinfo").ZoneInfo("Asia/Kolkata")

LOG_DIR = Path(os.getenv("INTRADAY_LOG_DIR", "logs"))
STATE_FILE = LOG_DIR / "crude_trade_state.json"
MARKET_CLOSE = time_type(15, 30)
SQUARE_OFF_TIME = time_type(15, 25)


def now_ist() -> datetime:
    return datetime.now(IST)


def atomic_write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def load_state() -> dict:
    if not STATE_FILE.exists():
        return {"schema_version": 1, "trades": {}}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data.get("trades"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"schema_version": 1, "trades": {}}


def save_signals_from_analysis(analysis_payload: dict) -> None:
    """Convert crude_master_analyzer summary_payload into trade state records."""
    state = load_state()
    today = now_ist().strftime("%Y%m%d")
    bias = analysis_payload.get("bias", "NEUTRAL")
    conviction = analysis_payload.get("conviction", 0)
    future_ltp = analysis_payload.get("future_ltp", 0)

    plans = analysis_payload.get("recommended_strikes", [])
    for p in plans:
        sym = p.get("tradingsymbol", "")
        if not sym:
            continue
        if sym not in state["trades"]:
            state["trades"][sym] = {
                "symbol": sym,
                "trade_date": today,
                "segment": "MCX",
                "underlying": "CRUDEOIL",
                "bias": bias,
                "conviction": conviction,
                "future_ltp_at_signal": future_ltp,
                "entry_price": p.get("ltp", 0),
                "stop_loss": p.get("sl", 0),
                "target_1": p.get("t1", 0),
                "target_2": p.get("t2", 0),
                "lot_size": p.get("lot_size", 100),
                "capital": p.get("capital_1lot", 0),
                "risk": p.get("risk_1lot", 0),
                "oi": p.get("oi", 0),
                "volume": p.get("volume", 0),
                "role": p.get("role", ""),
                "strike": p.get("strike", 0),
                "opt_type": p.get("type", ""),
                "status": "OPEN",
                "close_reason": None,
                "close_price": None,
                "close_time": None,
                "pnl": 0.0,
                "pnl_pct": 0.0,
                "signal_time": now_ist().isoformat(),
                "observed_at": now_ist().isoformat(),
            }

    state["updated_at"] = now_ist().isoformat()
    atomic_write_json(STATE_FILE, state)
    print(f"✅ Saved {len(plans)} crude oil signal(s) to {STATE_FILE}")


def observe_trades(kite=None) -> None:
    """Poll live quotes for open crude trades and mark T1/T2/SL hits."""
    from kiteconnect import KiteConnect

    state = load_state()
    today = now_ist().strftime("%Y%m%d")
    open_trades = {
        k: v for k, v in state["trades"].items()
        if v.get("trade_date") == today and v.get("status") == "OPEN"
    }

    if not open_trades:
        print("No open crude trades to observe today.")
        return

    if kite is None:
        # Try to get kite client
        try:
            from src.scanners.options_data_provider import get_kite_client
            kite = get_kite_client()
        except Exception:
            try:
                from options_data_provider import get_kite_client
                kite = get_kite_client()
            except Exception as exc:
                print(f"Cannot get Kite client: {exc}")
                return

    symbols = [f"MCX:{sym}" for sym in open_trades.keys()]
    try:
        quotes = kite.ltp(symbols)
    except Exception as exc:
        print(f"Kite LTP error: {exc}")
        return

    updated = False
    for sym, trade in open_trades.items():
        key = f"MCX:{sym}"
        if key not in quotes:
            continue
        ltp = float(quotes[key].get("last_price", 0) or 0)
        entry = float(trade.get("entry_price", 0) or 0)
        sl = float(trade.get("stop_loss", 0) or 0)
        t1 = float(trade.get("target_1", 0) or 0)
        t2 = float(trade.get("target_2", 0) or 0)
        opt_type = trade.get("opt_type", "PE")
        lot_size = int(trade.get("lot_size", 100) or 100)

        # Determine hit direction based on option type
        # For PE (put): price goes UP = profit (bearish bias)
        # For CE (call): price goes UP = profit (bullish bias)
        hit_reason = None
        close_price = ltp

        if opt_type == "PE":
            # Bearish: profit when premium rises
            if ltp >= t2 and t2 > 0:
                hit_reason = "T2_HIT"
            elif ltp >= t1 and t1 > 0:
                hit_reason = "T1_HIT"
            elif ltp <= sl and sl > 0:
                hit_reason = "SL_HIT"
        elif opt_type == "CE":
            # Bullish: profit when premium rises
            if ltp >= t2 and t2 > 0:
                hit_reason = "T2_HIT"
            elif ltp >= t1 and t1 > 0:
                hit_reason = "T1_HIT"
            elif ltp <= sl and sl > 0:
                hit_reason = "SL_HIT"

        if hit_reason:
            pnl = (ltp - entry) * lot_size
            pnl_pct = (ltp - entry) / entry * 100 if entry else 0
            trade.update({
                "status": "CLOSED",
                "close_reason": hit_reason,
                "close_price": ltp,
                "close_time": now_ist().isoformat(),
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl_pct, 2),
                "observed_at": now_ist().isoformat(),
            })
            updated = True
            print(f"🎯 {sym}: {hit_reason} @ ₹{ltp:.1f} (P&L: {pnl_str(pnl)})")

    if updated:
        state["updated_at"] = now_ist().isoformat()
        atomic_write_json(STATE_FILE, state)
        print(f"✅ Crude trade state updated at {now_ist().strftime('%H:%M:%S IST')}")


def pnl_str(val: float) -> str:
    return f"+₹{val:,.2f}" if val >= 0 else f"-₹{abs(val):,.2f}"


def square_off_eod(kite=None) -> None:
    """Force close any still-open crude trades at EOD."""
    state = load_state()
    today = now_ist().strftime("%Y%m%d")
    updated = False

    for sym, trade in state["trades"].items():
        if trade.get("trade_date") == today and trade.get("status") == "OPEN":
            entry = float(trade.get("entry_price", 0) or 0)
            close_price = float(trade.get("close_price") or entry)
            lot_size = int(trade.get("lot_size", 100) or 100)
            pnl = (close_price - entry) * lot_size
            pnl_pct = (close_price - entry) / entry * 100 if entry else 0
            trade.update({
                "status": "CLOSED",
                "close_reason": "EOD_SQUARE_OFF",
                "close_price": close_price,
                "close_time": now_ist().replace(hour=15, minute=25, second=0).isoformat(),
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl_pct, 2),
                "observed_at": now_ist().isoformat(),
            })
            updated = True

    if updated:
        state["updated_at"] = now_ist().isoformat()
        atomic_write_json(STATE_FILE, state)
        print("✅ EOD square-off applied to remaining open crude trades.")


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="MCX Crude Oil Trade Tracker")
    parser.add_argument("--save-signals", action="store_true", help="Save crude signals from last analysis to state file")
    parser.add_argument("--observe", action="store_true", help="Poll live quotes and mark T1/T2/SL hits")
    parser.add_argument("--square-off", action="store_true", help="EOD square-off for open crude trades")
    args = parser.parse_args()

    if args.save_signals:
        # Read the latest crude analysis JSON if available
        import glob
        pattern = str(LOG_DIR / "crude_master_*.json")
        files = sorted(glob.glob(pattern))
        if files:
            latest = files[-1]
            try:
                payload = json.loads(Path(latest).read_text(encoding="utf-8"))
                save_signals_from_analysis(payload)
            except Exception as exc:
                print(f"Error reading {latest}: {exc}")
        else:
            print("No crude_master_*.json found in logs/. Run crude_master_analyzer.py --save-json first.")
    elif args.observe:
        observe_trades()
    elif args.square_off:
        square_off_eod()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
