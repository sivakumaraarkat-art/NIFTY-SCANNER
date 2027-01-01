"""
gtt_fill_sentinel.py
====================
Adds an exit GTT to new buys that came from THIS SYSTEM'S alerts, and leaves the trader's own buys alone.

Since 21-Dec-2026 (a long-term ASHOKLEY buy had been given a -3.5% / +10% GTT):
1. A new position is matched to a recent alert for that exact stock or option contract
   (swing, weekly breakout, BTST, intraday options, Hero-Zero; see find_system_alert).
   NIFTY Hero-Zero trades bought by the scanner's own GTT get a stop/target OCO in rupees (strategy_rules); hero_zero_timed_exit.py
   removes it and sells by the clock at 15:00 / 15:20.
2. Match    -> exit GTT with that alert's own stop and target, plus a Telegram message.
3. No match -> no GTT. One Telegram message says so, so the trader can decide.
4. MIS      -> never a GTT: Zerodha GTTs cannot close MIS, and an NRML sell could open a short.
5. Hero-Zero position closed by hand -> the exit GTT this script placed is cancelled, because it could
   otherwise sell contracts no longer held (a short). GTTs the trader placed are never touched.
6. A stop GTT this script placed is gone while the shares are still held -> one Telegram warning. No order.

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
from src.scanners import hero_zero_timed_exit as timed_exit  # noqa: E402
from telegram_alerts import hero_zero_cards as hz_cards  # noqa: E402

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

LOG_DIR = ROOT / "logs"
SWING_FILE = ROOT / "database" / "active_swing_trades.json"
# how many calendar days after the alert a buy still counts as that trade
ALERT_VALID_DAYS = {"Swing": 7, "Weekly breakout": 7, "BTST": 4, "Intraday options": 0, "Hero-Zero": 0}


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


# ─── MATCHING A BUY TO A SYSTEM ALERT ───
def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        print(f"⚠️ Could not read {Path(path).name}: {type(e).__name__}")
        return {}


def _recent_logs(prefix, days, today):
    """Files named <prefix>YYYYMMDD... dated within the last `days` days, today included."""
    for back in range(days + 1):
        yield from sorted(LOG_DIR.glob(f"{prefix}{today - datetime.timedelta(days=back):%Y%m%d}*.json"))


def _alert(source, when, entry, sl, target):
    try:
        entry, target = float(entry), float(target)
        sl = float(sl) if sl is not None else None
    except (TypeError, ValueError):
        return None
    if entry <= 0 or target <= entry or (sl is not None and not 0 < sl < entry):
        return None
    return {"source": source, "when": str(when)[:19], "entry": entry, "sl": sl, "target": target}


def find_system_alert(sym, now=None):
    """Newest recent alert of this system for exactly this symbol, or None (= the trader's own buy)."""
    now = now or datetime.datetime.now()
    today, sym, found = now.date(), str(sym).upper(), []

    for t in _read_json(SWING_FILE).get("active_trades", []) if SWING_FILE.exists() else []:
        if str(t.get("symbol", "")).upper() != sym or t.get("status") != "OPEN":
            continue
        try:
            age = (today - datetime.date.fromisoformat(str(t.get("entry_date")))).days
        except ValueError:
            continue
        if 0 <= age <= ALERT_VALID_DAYS["Swing"]:
            found.append(_alert("Swing", f"{t['entry_date']}T{t.get('entry_time') or '00:00:00'}",
                                t.get("entry_price"), t.get("stop_loss"), t.get("target_1")))

    for path in _recent_logs("weekly_breakout_alerts_", ALERT_VALID_DAYS["Weekly breakout"], today):
        data = _read_json(path)
        for c in data.get("candidates", []):
            if str(c.get("symbol", "")).upper() == sym:
                found.append(_alert("Weekly breakout", data.get("sent_at", ""), c.get("ltp"), c.get("sl"), c.get("t10")))

    for path in _recent_logs("btst_alert_batch_", ALERT_VALID_DAYS["BTST"], today):
        data = _read_json(path)
        sent = {k.split(":")[-1] for k, v in (data.get("telegram_delivery") or {}).items() if v == "sent"}
        for c in data.get("selected_candidates", []):
            if str(c.get("option_symbol", "")).upper() == sym and sym in sent:
                found.append(_alert("BTST", data.get("created_at", ""), c.get("entry_price"),
                                    c.get("powerful_sl"), c.get("target_1")))

    target_key = "t1" if rules.INTRADAY_EXIT_TARGET == "T1" else "t2"
    for path in _recent_logs("intraday_scan_powerful_sl_", ALERT_VALID_DAYS["Intraday options"], today):
        data = _read_json(path)
        for c in data.get("candidates", []):
            if str(c.get("option_symbol", "")).upper() == sym:
                found.append(_alert("Intraday options", (data.get("execution") or {}).get("timestamp", ""),
                                    c.get("entry_price"), c.get("powerful_sl"), c.get(target_key)))

    if is_hero_zero_option(sym):
        for index in ("nifty", "sensex"):
            for path in _recent_logs(f"{index}_hero_zero_", ALERT_VALID_DAYS["Hero-Zero"], today):
                data = _read_json(path)
                stamp = path.stem.split("_")[-1]                        # ..._HHMMSS
                when = data.get("scan_time") or f"{today}T{stamp[:2]}:{stamp[2:4]}:{stamp[4:6]}"
                for c in data.get("candidates", []):
                    if str(c.get("option_symbol", "")).upper() == sym and c.get("is_tradable") is not False:
                        # levels come from the fill (hero_zero_exit_levels / 2x), not from the scan price
                        found.append({"source": "Hero-Zero", "when": str(when)[:19], "entry": None, "sl": None, "target": None,
                                      "alert_only": (data.get("exit_plan") or {}).get("alert_only") is True})

    found = [a for a in found if a]
    return max(found, key=lambda a: a["when"]) if found else None


def alert_exit_levels(alert, avg, is_option):
    """(stop, stop limit, target) for a swing / breakout / BTST / intraday fill.

    The alert's own prices when they still bracket the fill; otherwise the same percentages from the fill."""
    sl, target = alert["sl"], alert["target"]
    if sl is None:
        return None
    if not (sl < avg * 0.995 and target > avg * 1.005):
        sl, target = avg * sl / alert["entry"], avg * target / alert["entry"]
    if is_option:
        sl, target = _tick_down(sl), _tick_down(target)
        sl_limit = _tick_down(sl - max(0.50, sl * 0.03))
    else:
        sl, target = round(sl, 1), round(target, 1)
        sl_limit = max(0.05, sl - 0.50)
    return round(sl, 2), round(sl_limit, 2), round(target, 2)


def same_position(record, avg, today):
    """True when a saved record is about this position: made today, or the same average price carried over.
    An older trade in the same symbol no longer blocks protection of a new one."""
    if not record:
        return False
    return str(record.get("timestamp", ""))[:10] == today.isoformat() or abs(float(record.get("avg_price") or 0) - avg) < 0.005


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
    levels = ui.ladder(avg, None, [("Target", target), ("Watch 4×", t2)], buy_label="FILLED",
                       no_stop_text="no stop · sells at 2× or expiry")
    return ui.join(
        ui.header("🎯", f"Filled · target set · {ui.short_contract(sym)}",
                  f"{qty} @ ₹{avg:,.2f} · {product} · {exchange}"),
        ui.RULE,
        levels,
        ui.kv([("Target GTT", f"#{gid}"), ("Max loss (premium)", ui.rupees(avg * qty, 0))]),
        ui.note("No stop by design: it sells everything at 2× or settles at expiry. The 4× level is only tracked."),
        ui.footer())


def render_not_protected(sym, exchange, qty, avg, product, reason):
    return ui.join(
        ui.header("ℹ️", f"No GTT added · {ui.short_contract(sym)}", f"{qty} @ ₹{avg:,.2f} · {product} · {exchange}"),
        ui.RULE,
        ui.note(reason),
        ui.footer())


def render_oco_attached(sym, exchange, qty, avg, product, sl, target, t2, gid, hero_zero, source=""):
    levels = ui.ladder(avg, sl, [("Target", target), ("Watch 4×", t2 if hero_zero else None)], buy_label="FILLED")
    return ui.join(
        ui.header("🛡️", f"Filled & protected · {ui.short_contract(sym)}",
                  f"{qty} @ ₹{avg:,.2f} · {product} · {exchange}"),
        ui.RULE,
        levels,
        ui.kv(([("From alert", source)] if source else []) + [("OCO GTT", f"#{gid}"), ("Loss at stop", ui.rupees((avg - sl) * qty, 0))]),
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


def render_exit_cancelled(sym, gid):
    return ui.join(
        ui.header("🧹", f"Sell GTT cancelled · {ui.short_contract(sym)}", "position is closed"),
        ui.RULE,
        ui.kv([("Cancelled GTT", f"#{gid}")]),
        ui.note("You no longer hold this contract, so the automatic sell order was removed. It could have opened a short."),
        ui.footer())


def render_cancel_failed(sym, gid, error):
    return ui.join(
        ui.header("🚨", f"SELL GTT STILL ACTIVE · {ui.short_contract(sym)}", "position is closed"),
        ui.RULE,
        ui.kv([("GTT", f"#{gid}")]),
        f"<code>{ui.esc(ui._redact(error))[:300]}</code>",
        ui.banner("Delete this GTT by hand in Kite now: it could open a short."),
        ui.footer())


def cancel_orphaned_hero_zero_exits(kite, positions, gtts, state):
    """Cancel this script's own Hero-Zero sell GTT once Kite shows that position closed.

    The GTT must carry the trigger id saved when it was placed. A position missing from Kite's reply is
    not proof of an exit (closed positions stay listed, with quantity 0, for the rest of the day)."""
    attached = state.get("attached_ocos", {})
    by_id = {str(g.get("id")): g for g in gtts}
    for sym, rec in list(attached.items()):
        # only Hero-Zero records carry a tracked 4x level (t2)
        if not is_hero_zero_option(sym) or rec.get("t2") is None:
            continue
        gid = rec.get("trigger_id")
        g = by_id.get(str(gid))
        if not g or str(g.get("status", "")).lower() != "active" or (g.get("condition") or {}).get("tradingsymbol") != sym:
            continue
        orders = g.get("orders") or []
        if not orders or any(str(o.get("transaction_type", "")).upper() != "SELL" for o in orders):
            continue
        product = orders[0].get("product")
        held = [p.get("quantity") for p in positions if p.get("tradingsymbol") == sym and p.get("product") == product]
        if not held or any(q is None or q > 0 for q in held):
            continue
        try:
            kite.delete_gtt(gid)
        except Exception as ex:
            print(f"❌ Could not cancel leftover GTT #{gid} for {sym}: {ui._redact(ex)}")
            if not rec.get("cancel_warned"):               # retried every run, reported once
                rec["cancel_warned"] = True
                save_state(state)
                send_telegram(render_cancel_failed(sym, gid, ex))
            continue
        print(f"\n🧹 CANCELLED leftover GTT #{gid} for {sym}: the position is closed.")
        del attached[sym]                                  # a new buy of the same contract gets a new exit GTT
        save_state(state)
        send_telegram(render_exit_cancelled(sym, gid))


def render_stop_gone(sym, qty, sl, gid):
    return ui.join(
        ui.header("🚨", f"STOP NO LONGER ACTIVE · {ui.short_contract(sym)}", f"{qty} still held"),
        ui.RULE,
        ui.kv([("GTT", f"#{gid}"), ("Stop was", f"₹{float(sl):,.2f}")]),
        ui.note("The system's stop is gone but no matching sale shows. It may have triggered without filling, "
                "or been deleted. If you deleted it yourself, ignore this."),
        ui.banner("Check Orders in Kite and set a stop by hand if you need one."),
        ui.footer())


def warn_missing_stops(kite, positions, gtts, state, now, hero_zero_only=False):
    """Warn once when a stop GTT placed here is no longer active but the quantity was not sold.

    Only GTTs seen active by this check count, with the holding saved at that time as the baseline. The
    warning waits for a second run so an order that is just filling is not reported. Never places an order."""
    active = {str(g.get("id")) for g in gtts if str(g.get("status", "")).lower() == "active"}
    today, holdings = now.date().isoformat(), None
    for sym, rec in state.get("attached_ocos", {}).items():
        if rec.get("sl") is None or rec.get("stop_check_done") or (hero_zero_only and not is_hero_zero_option(sym)):
            continue
        is_active = str(rec.get("trigger_id")) in active
        if (is_active and rec.get("seen_active") == today) or (not is_active and not rec.get("seen_active")):
            continue
        if holdings is None:
            try:
                holdings = kite.holdings()
            except Exception as ex:
                print(f"⚠️ Stop check skipped: holdings not available ({type(ex).__name__})")
                return
        net = sum(p.get("quantity") or 0 for p in positions if p.get("tradingsymbol") == sym)
        held = max(net, 0) + sum((h.get("quantity") or 0) + (h.get("t1_quantity") or 0)
                                 for h in holdings if h.get("tradingsymbol") == sym)
        if is_active:
            rec.update(seen_active=today, held=held)
            rec.pop("missing_since", None)
        elif held <= 0 or max(rec.get("held", held) - held, -net) >= rec["qty"]:
            rec["stop_check_done"] = "sold"
        elif not rec.get("missing_since"):
            rec["missing_since"] = now.isoformat()
        else:
            print(f"\n🚨 STOP GONE for {sym}: GTT #{rec.get('trigger_id')} is not active, {held} still held.")
            if send_telegram(render_stop_gone(sym, held, rec["sl"], rec.get("trigger_id"))) is not False:
                rec["stop_check_done"] = "warned"
        save_state(state)


def check_and_attach_oco(kite, verbose=False, hero_zero_only=False):
    state = load_state()
    attached = state.get("attached_ocos", {})
    noticed = state.setdefault("own_buys_noticed", {})
    now = datetime.datetime.now()

    def notice_once(sym, exchange, qty, avg, product, reason):
        if same_position(noticed.get(sym), avg, now.date()):
            return
        print(f"\nℹ️ NO GTT for {sym} ({qty} @ ₹{avg:.2f}, {product}): {reason}")
        noticed[sym] = {"avg_price": avg, "qty": qty, "timestamp": now.isoformat()}
        save_state(state)
        send_telegram(render_not_protected(sym, exchange, qty, avg, product, reason))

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

    cancel_orphaned_hero_zero_exits(kite, positions, gtts, state)
    try:
        warn_missing_stops(kite, positions, gtts, state, now, hero_zero_only)
    except Exception as e:                       # a warning must never stop new buys being protected
        print(f"⚠️ Stop check failed: {type(e).__name__}")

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

        # Check if already handled (a GTT the trader deleted is not put back)
        if sym in active_symbols_with_oco or same_position(attached.get(sym), avg_price, now.date()):
            if verbose:
                print(f"✓ {sym} ({qty} sh) already handled.")
            continue

        alert = find_system_alert(sym, now)
        if alert is None:
            notice_once(sym, exchange, qty, avg_price, product,
                        "Your own buy: no recent system alert matches it, so nothing will sell it automatically. "
                        "Add a stop in Kite if this is a short-term trade.")
            continue
        if product not in ("CNC", "NRML"):
            notice_once(sym, exchange, qty, avg_price, product,
                        f"Matches a {alert['source']} alert, but Zerodha GTTs cannot protect {product} positions. "
                        "Place the stop by hand in Kite.")
            continue

        source = alert["source"]
        is_hero_zero = source == "Hero-Zero"
        planned = timed_exit.planned_trades(LOG_DIR, now.date()).get(sym) if is_hero_zero and product == "NRML" else None
        if planned and planned.get("stop_rs"):
            attach_timed_oco(kite, sym, exchange, product, planned, positions, state, attached, now, notice_once)
            continue
        if is_hero_zero and alert.get("alert_only"):
            notice_once(sym, exchange, qty, avg_price, product,
                        f"Your own buy of an alert-only Hero-Zero option: nothing will sell it for you. Close it by {rules.HERO_ZERO_ALERT_PLAN['sell_at']}.")
            continue
        t2 = None
        if is_hero_zero:
            sl, sl_limit, target, t2 = hero_zero_exit_levels(avg_price)
        else:
            levels = alert_exit_levels(alert, avg_price, exchange in ("NFO", "BFO"))
            if levels is None:
                notice_once(sym, exchange, qty, avg_price, product, f"The {source} alert has no stop price. Place the stop by hand in Kite.")
                continue
            sl, sl_limit, target = levels

        print(f"\n🚨 NEW {source.upper()} FILL: {sym} (Qty: {qty} @ ₹{avg_price:.2f})")
        no_stop = is_hero_zero and not rules.hero_zero_uses_stop(hero_zero_index(sym))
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
                "source": source,
                "timestamp": datetime.datetime.now().isoformat()
            }
            state["attached_ocos"] = attached
            save_state(state)

            # Send Telegram Alert
            send_telegram(render_oco_attached(sym, exchange, qty, avg_price, product, sl, target, t2, gid, is_hero_zero, source))
        except Exception as ex:
            print(f"❌ Failed to attach OCO GTT for {sym}: {ui._redact(ex)}")
            send_telegram(render_oco_failed(sym, qty, avg_price, sl, target, ex))


def attach_timed_oco(kite, sym, exchange, product, planned, positions, state, attached, now, notice_once):
    """Stop + target GTT for what the NIFTY Hero-Zero scan itself bought; never for the trader's own lots."""
    if now.strftime("%H:%M") >= rules.HERO_ZERO_SELL_AT:
        return                                        # hero_zero_timed_exit.py is selling it now
    try:
        orders = kite.orders() or []
        qty, avg, pending = timed_exit.holding(sym, planned["qty"], orders, positions)
        if pending:
            return                                    # a sell order is already working
        if qty <= 0:
            held = next(p for p in positions if p.get("tradingsymbol") == sym and p.get("product") == product)
            notice_once(sym, exchange, held["quantity"], held.get("average_price", 0.0), product,
                        "Your own buy: the Hero-Zero scan's order did not buy this, so nothing will sell it automatically.")
            return
        last, _bid = timed_exit.prices(kite, sym)
    except Exception as ex:
        print(f"⚠️ {sym}: could not prepare the stop/target GTT, trying again next run: {ui._redact(ex)}")
        return
    sl, target = rules.hero_zero_exit_prices(planned, avg, planned["qty"])
    sl_limit = round(_tick_down(sl * 0.75), 2) if sl else None        # a deep limit still sells at the best bid; it only stops a fast fall skipping it
    if sl and last <= sl:                                    # already under the stop: Zerodha refuses such a GTT, so sell now
        sold, px, err = timed_exit.sell(kite, sym, qty, [], {str(o.get("order_id")) for o in orders})
        send_telegram(hz_cards.render_timed_exit_failed(sym, qty - sold, err) if err
                      else hz_cards.render_timed_exit_sold(sym, sold, avg, px, "stop"))
        return
    leg = {"transaction_type": kite.TRANSACTION_TYPE_SELL, "quantity": qty, "order_type": kite.ORDER_TYPE_LIMIT, "product": product}
    try:
        both = {"trigger_type": kite.GTT_TYPE_OCO, "trigger_values": [sl, target], "orders": [dict(leg, price=sl_limit), dict(leg, price=target)]}
        only_target = {"trigger_type": kite.GTT_TYPE_SINGLE, "trigger_values": [target], "orders": [dict(leg, price=target)]}
        gid = kite.place_gtt(tradingsymbol=sym, exchange=exchange, last_price=last, **(both if sl else only_target)).get("trigger_id")
    except Exception as ex:
        print(f"❌ Failed to attach OCO GTT for {sym}: {ui._redact(ex)}")
        send_telegram(render_oco_failed(sym, qty, avg, sl, target, ex) if sl else hz_cards.render_target_not_set(sym, qty, avg, target, ex))
        return
    print(f"🎉 SUCCESS! OCO GTT #{gid} attached for {sym}: stop {sl}, target {target}")
    # t2 marks it as a Hero-Zero exit, so a manual sale also removes the GTT (cancel_orphaned_hero_zero_exits)
    attached[sym] = {"trigger_id": gid, "qty": qty, "avg_price": avg, "target": target, "sl": sl, "t2": target,
                     "source": "Hero-Zero", "timestamp": now.isoformat()}
    state["attached_ocos"] = attached
    save_state(state)
    send_telegram(hz_cards.render_timed_oco(sym, qty, avg, sl, target, gid, planned["check"]))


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
