"""
gtt_fill_sentinel.py
====================
Automated Sentinel for GTT Buy Order Fills & OCO Exit Attachment.
Monitors Zerodha positions on trading mornings. When a Buy GTT fills:
1. Detects the new open position.
2. Automatically attaches a two-leg OCO Exit GTT (Target 1 + Stop Loss).
3. Dispatches a priority Telegram alert to notify the trader.

Target Profiles:
- CONCORDBIO: Target ₹603.00 (+10%), SL ₹540.40 (-1.7%)
- GALLANTT:   Target ₹592.00 (+10%), SL ₹516.90 (-4.2%)
- Generic:    Target +10%, SL -3.5% below average price

Usage:
    python src/scanners/gtt_fill_sentinel.py --test
    python src/scanners/gtt_fill_sentinel.py --cron
"""

import sys
import os
import argparse
import json
import math
import re
import datetime
from pathlib import Path
from dotenv import load_dotenv

# Windows console encoding fix
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from telegram_alerts import tg_ui as ui  # noqa: E402
from src.scanners import strategy_rules as rules  # noqa: E402

STATE_FILE = ROOT / "database" / "gtt_sentinel_state.json"

# ─── HERO ZERO INDEX OPTIONS PROFILES ───
# These use Hero Zero logic: SL = -50% of the fill, T1 = 2x (order), T2 = 4x (tracked)
HERO_ZERO_INDEX_OPTIONS = {
    "NIFTY",
    "BANKNIFTY",
    "SENSEX",
    "FINNIFTY",
    "MIDCPNIFTY",
}

TARGET_PROFILES = {
    "CONCORDBIO": {"target": 603.00, "sl": 540.40},
    "GALLANTT":   {"target": 592.00, "sl": 516.90},
    "VTL":        {"target": 581.20, "sl": 515.80},
}


# Index option symbols look like NIFTY26D2225750CE / SENSEX26DEC84000PE: the index name, then the
# 2-digit year, expiry code, strike and CE/PE. Anchoring the name stops NIFTYBEES (an ETF) or any other
# symbol that merely contains "NIFTY" from being treated as a Hero-Zero option.
_HERO_ZERO_RE = re.compile(r"^(" + "|".join(sorted(HERO_ZERO_INDEX_OPTIONS, key=len, reverse=True))
                           + r")\d{2}[0-9A-Z]{1,3}\d+(\.\d+)?(CE|PE)$")
OPTION_TICK = 0.05
HERO_ZERO_SL_FRACTION = 0.50       # same -50% stop the Hero-Zero alert card shows
HERO_ZERO_MIN_RISK = 0.50          # stop is always at least Rs0.50 below the fill
HERO_ZERO_SL_LIMIT_GAP = 0.10      # stop-leg limit sits 10% (min Rs0.50) under the trigger so it fills in a fast fall


def is_hero_zero_option(sym: str) -> bool:
    return bool(_HERO_ZERO_RE.match(str(sym).upper()))


def hero_zero_index(sym: str) -> str:
    m = _HERO_ZERO_RE.match(str(sym).upper())
    return m.group(1) if m else ""


def _tick_down(x: float) -> float:
    return max(OPTION_TICK, math.floor(round(x / OPTION_TICK, 6)) * OPTION_TICK)


def _tick_up(x: float) -> float:
    return math.ceil(round(x / OPTION_TICK, 6)) * OPTION_TICK


def hero_zero_exit_levels(avg: float):
    """(stop trigger, stop limit, target 2x, tracked 4x), all on the 0.05 tick.

    The old rule took min(50%, fill - Rs8), which gave -63% at a Rs12.75 fill and a Rs0 stop
    at or below Rs8: no protection at all on most SENSEX entries."""
    sl = _tick_down(min(avg * (1 - HERO_ZERO_SL_FRACTION), avg - HERO_ZERO_MIN_RISK))
    sl_limit = _tick_down(sl - max(HERO_ZERO_MIN_RISK, sl * HERO_ZERO_SL_LIMIT_GAP))
    target = _tick_up(avg * 2.0)
    t2 = _tick_up(avg * 4.0)
    return round(sl, 2), round(sl_limit, 2), round(target, 2), round(t2, 2)


def get_kite_client():
    from kiteconnect import KiteConnect
    token_paths = [
        ROOT / ".kite_access_token",
        ROOT.parent / ".kite_access_token",
        Path("/home/ubuntu/NiftyScanner/.kite_access_token"),
        Path("D:/NiftyScanner/.kite_access_token"),
    ]
    token = None
    for p in token_paths:
        if p.exists():
            t = p.read_text(encoding="utf-8").strip()
            if t:
                token = t
                break

    key_paths = [
        ROOT / ".kite_api_key",
        ROOT.parent / ".kite_api_key",
        Path("/home/ubuntu/NiftyScanner/.kite_api_key"),
        Path("D:/NiftyScanner/.kite_api_key"),
    ]
    key = None
    for p in key_paths:
        if p.exists():
            k = p.read_text(encoding="utf-8").strip()
            if k:
                key = k
                break

    if not key:
        key = os.getenv("ZERODHA_API_KEY", "")

    if not key or not token:
        raise RuntimeError("Missing Zerodha Kite API key or access token")

    kite = KiteConnect(api_key=key)
    kite.set_access_token(token)
    return kite


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"attached_ocos": {}}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def send_telegram(message):
    token = os.getenv("PORTFOLIO_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("PORTFOLIO_TELEGRAM_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")
    return ui.send(token, chat_id, message)


def _p(x, base):
    return f"{(x - base) / base * 100:+.1f}%" if base else ""


def render_target_attached(sym, exchange, qty, avg, product, target, t2, gid):
    """NIFTY Hero-Zero: one sell GTT at 2x, no stop (strategy_rules.HERO_ZERO_NO_STOP_INDICES)."""
    rows = [("Stop", "none", "hold"), ("Target", f"₹{target:,.2f}", _p(target, avg))]
    if t2:
        rows.append(("Watch (4×)", f"₹{t2:,.2f}", _p(t2, avg)))
    return ui.join(
        ui.header("🎯", f"Filled · target set · {ui.short_contract(sym)}",
                  f"{qty} @ ₹{avg:,.2f} · {product} · {exchange}"),
        ui.RULE,
        ui.table(rows, "lrr"),
        ui.kv([("Target GTT", f"#{gid}"), ("Max loss (premium)", ui.rupees(avg * qty, 0))]),
        ui.note("No stop by design: it sells everything at 2× or settles at expiry. The 4× level is only tracked."),
        ui.footer())


def render_oco_attached(sym, exchange, qty, avg, product, sl, target, t2, gid, hero_zero):
    rows = [("Stop", f"₹{sl:,.2f}", _p(sl, avg)), ("Target", f"₹{target:,.2f}", _p(target, avg))]
    if hero_zero and t2:
        rows.append(("Watch (4×)", f"₹{t2:,.2f}", _p(t2, avg)))
    return ui.join(
        ui.header("🛡️", f"Filled & protected · {ui.short_contract(sym)}",
                  f"{qty} @ ₹{avg:,.2f} · {product} · {exchange}"),
        ui.RULE,
        ui.table(rows, "lrr"),
        ui.kv([("OCO GTT", f"#{gid}"), ("Loss at stop", ui.rupees((avg - sl) * qty, 0))]),
        ui.note("Stop and target sit on Zerodha as one OCO GTT: whichever hits first cancels the other."
                + (" The 4× level is only tracked, not an order." if hero_zero else "")),
        ui.footer())


def render_target_failed(sym, qty, avg, target, error):
    return ui.join(
        ui.header("🚨", f"NO TARGET ORDER · {ui.short_contract(sym)}", f"{qty} @ ₹{avg:,.2f}"),
        ui.RULE,
        ui.kv([("Wanted target", f"₹{target:,.2f}"), ("Stop", "none (by design)")]),
        f"<code>{ui.esc(ui._redact(error))[:300]}</code>",
        ui.banner("Place the 2× sell GTT by hand."),
        ui.footer())


def render_oco_failed(sym, qty, avg, sl, target, error):
    return ui.join(
        ui.header("🚨", f"UNPROTECTED · {ui.short_contract(sym)}", f"{qty} @ ₹{avg:,.2f} has no stop on Zerodha"),
        ui.RULE,
        ui.kv([("Wanted stop", f"₹{sl:,.2f}"), ("Wanted target", f"₹{target:,.2f}")]),
        f"<code>{ui.esc(ui._redact(error))[:300]}</code>",
        ui.banner("Place the stop by hand now."),
        ui.footer())


def check_and_attach_oco(kite, verbose=False, hero_zero_only=False):
    state = load_state()
    attached = state.get("attached_ocos", {})

    try:
        positions = kite.positions().get("net", [])
    except Exception as e:
        if verbose:
            print(f"❌ Error fetching positions: {e}")
        return

    try:
        gtts = kite.get_gtts()
    except Exception as e:
        if verbose:
            print(f"❌ Error fetching GTTs: {e}")
        return

    active_symbols_with_oco = set()
    for g in gtts:
        cond = g.get("condition", {})
        sym = cond.get("tradingsymbol")
        gtype = g.get("type", "").lower()
        status = g.get("status", "").lower()
        if status != "active":
            continue
        if gtype == "two-leg":
            active_symbols_with_oco.add(sym)
        elif gtype == "single" and is_hero_zero_option(sym) and any(str(o.get("transaction_type", "")).upper() == "SELL" for o in g.get("orders", []) or []):
            active_symbols_with_oco.add(sym)   # a target-only sell GTT (NIFTY Hero-Zero, no stop)

    if verbose:
        print(f"Active positions in account: {len(positions)}")
        print(f"Active OCO GTT orders on Kite: {list(active_symbols_with_oco)}")

    for pos in positions:
        sym = pos.get("tradingsymbol")
        qty = pos.get("quantity", 0)
        product = pos.get("product", "CNC")
        exchange = pos.get("exchange", "NSE")
        avg_price = pos.get("average_price", 0.0)
        ltp = pos.get("last_price", avg_price)

        # Only process long equity positions
        if qty <= 0:
            continue
        if hero_zero_only and not is_hero_zero_option(sym):
            continue

        # GTT orders require NRML or CNC product type (MIS is not supported by Zerodha GTT)
        product = "NRML" if product == "MIS" else product

        # Check if already protected
        if sym in active_symbols_with_oco or sym in attached:
            if verbose:
                print(f"✓ {sym} ({qty} sh) is already protected by OCO GTT.")
            continue

        # Check if this is a monitored target
        profile = TARGET_PROFILES.get(sym)
        is_hero_zero = is_hero_zero_option(sym)
        t2 = None
        if profile:
            target = profile["target"]
            sl = profile["sl"]
            sl_limit = round(max(0.05, sl - 0.50), 2)
        elif is_hero_zero:
            sl, sl_limit, target, t2 = hero_zero_exit_levels(avg_price)
        else:
            # Default fallback: 10% target, 3.5% SL
            target = round(avg_price * 1.10, 1)
            sl = round(avg_price * 0.965, 1)
            sl_limit = round(max(0.05, sl - 0.50), 2)

        print(f"\n🚨 NEW FILL DETECTED: {sym} (Qty: {qty} @ ₹{avg_price:.2f})")
        no_stop = is_hero_zero and not profile and not rules.hero_zero_uses_stop(hero_zero_index(sym))
        if no_stop:
            print(f"   🏛️ HERO ZERO MODE (no stop): T1 ₹{target:.2f} (2x, sell all) | T2 ₹{t2:.2f} (4x, tracked)")
            try:
                resp = kite.place_gtt(
                    trigger_type=kite.GTT_TYPE_SINGLE,
                    tradingsymbol=sym,
                    exchange=exchange,
                    trigger_values=[target],
                    last_price=ltp,
                    orders=[{"transaction_type": kite.TRANSACTION_TYPE_SELL, "quantity": qty,
                             "order_type": kite.ORDER_TYPE_LIMIT, "product": product, "price": target}],
                )
                gid = resp.get("trigger_id")
                print(f"🎉 SUCCESS! Target GTT #{gid} attached for {sym} (no stop)")
                attached[sym] = {"trigger_id": gid, "qty": qty, "avg_price": avg_price, "target": target,
                                 "sl": None, "t2": t2, "timestamp": datetime.datetime.now().isoformat()}
                state["attached_ocos"] = attached
                save_state(state)
                send_telegram(render_target_attached(sym, exchange, qty, avg_price, product, target, t2, gid))
            except Exception as ex:
                print(f"❌ Failed to attach target GTT for {sym}: {ui._redact(ex)}")
                send_telegram(render_target_failed(sym, qty, avg_price, target, ex))
            continue
        if is_hero_zero:
            print(f"   🏛️ HERO ZERO MODE: SL ₹{sl:.2f} (-50%, limit ₹{sl_limit:.2f}) | T1 ₹{target:.2f} (2x) | T2 ₹{t2:.2f} (4x, tracked)")
        else:
            print(f"   • Attaching OCO Stop Loss @ ₹{sl:.2f} | Target @ ₹{target:.2f}...")

        if is_hero_zero:
            # Zerodha GTT OCO supports exactly 2 trigger values: SL + Target.
            # Use T1 as the target leg; T2 is tracked as an informational tier only.
            trigger_values = [sl, target]
            sell_orders = [
                {"transaction_type": kite.TRANSACTION_TYPE_SELL, "quantity": qty, "order_type": kite.ORDER_TYPE_LIMIT, "product": product, "price": sl_limit},
                {"transaction_type": kite.TRANSACTION_TYPE_SELL, "quantity": qty, "order_type": kite.ORDER_TYPE_LIMIT, "product": product, "price": target},
            ]
        else:
            # Standard 2-leg OCO
            trigger_values = [sl, target]
            sell_orders = [
                {"transaction_type": kite.TRANSACTION_TYPE_SELL, "quantity": qty, "order_type": kite.ORDER_TYPE_LIMIT, "product": product, "price": sl_limit},
                {"transaction_type": kite.TRANSACTION_TYPE_SELL, "quantity": qty, "order_type": kite.ORDER_TYPE_LIMIT, "product": product, "price": target},
            ]

        try:
            resp = kite.place_gtt(
                trigger_type=kite.GTT_TYPE_OCO,
                tradingsymbol=sym,
                exchange=exchange,
                trigger_values=trigger_values,
                last_price=ltp,
                orders=sell_orders
            )
            gid = resp.get("trigger_id")
            print(f"🎉 SUCCESS! OCO GTT #{gid} attached for {sym}!")

            attached[sym] = {
                "trigger_id": gid,
                "qty": qty,
                "avg_price": avg_price,
                "target": target,
                "sl": sl,
                "t2": t2,
                "timestamp": datetime.datetime.now().isoformat()
            }
            state["attached_ocos"] = attached
            save_state(state)

            # Send Telegram Alert
            send_telegram(render_oco_attached(sym, exchange, qty, avg_price, product, sl, target, t2, gid, is_hero_zero))
        except Exception as ex:
            print(f"❌ Failed to attach OCO GTT for {sym}: {ui._redact(ex)}")
            send_telegram(render_oco_failed(sym, qty, avg_price, sl, target, ex))


def expiry_indices_today(now=None):
    """Indices whose weekly expiry is today, using the same holiday-shift rules as the Hero-Zero cron wrapper."""
    try:
        from src.scanners.run_hero_zero_smart import is_nifty_expiry_day, is_sensex_expiry_day
    except ImportError:
        from run_hero_zero_smart import is_nifty_expiry_day, is_sensex_expiry_day  # type: ignore[no-redef]
    now = now or datetime.datetime.now()
    return [name for name, check in (("NIFTY", is_nifty_expiry_day), ("SENSEX", is_sensex_expiry_day))
            if check(now)[0]]


def main():
    parser = argparse.ArgumentParser(description="GTT Fill Sentinel")
    parser.add_argument("--test", action="store_true", help="Verbose test mode")
    parser.add_argument("--cron", action="store_true", help="Silent cron mode")
    parser.add_argument("--hero-zero-only", action="store_true",
                        help="Expiry-afternoon mode: run only on a NIFTY/SENSEX expiry day and only protect index options")
    args = parser.parse_args()

    if args.hero_zero_only:
        today_expiries = expiry_indices_today()
        if not today_expiries:
            return

    verbose = args.test or not args.cron
    if verbose:
        print("=" * 70)
        print("🛡️ GTT FILL & OCO PROTECTION SENTINEL")
        print("=" * 70)

    try:
        kite = get_kite_client()
        if verbose:
            print("✓ Connected to Zerodha Kite API.")
    except Exception as e:
        if verbose:
            print(f"❌ Kite connection error: {e}")
        return

    check_and_attach_oco(kite, verbose=verbose, hero_zero_only=args.hero_zero_only)

    if verbose:
        print("=" * 70)


if __name__ == "__main__":
    main()
