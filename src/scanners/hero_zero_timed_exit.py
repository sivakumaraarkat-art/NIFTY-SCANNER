"""
hero_zero_timed_exit.py
=======================
Sells the NIFTY Hero-Zero options that the scanner's own buy GTT bought today, if the stop/target GTT placed by
gtt_fill_sentinel.py has not sold them already.

    --phase check   15:00  sell a 14:30 trade if the option is below its buy price, otherwise keep it
    --phase final   15:20  cancel buy orders that never filled, then sell everything that is left

Rules chosen on real option prices of 264 expiries: docs/backtest_hero_zero_btst_real_prices_20261225.md

Safety
  * Only contracts in today's scan logs with a placed GTT and an exit plan are touched, and never more than that GTT
    bought today, less anything already sold. The trader's own options and BTST positions are left alone.
  * The stop/target GTT is removed first; if that fails nothing is sold, so the same lots are never sold twice. Cron runs
    this script and the sentinel under one lock.
  * A sell order that is already open is changed, never doubled. If it is not ours, nothing is sent and Telegram says so.
  * After an unclear reply the order book is read again before anything else is sent.
  * Cron repeats each phase every 2 minutes; a repeat only sells what is still held.
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.scanners import strategy_rules as rules  # noqa: E402
from telegram_alerts import hero_zero_cards as cards  # noqa: E402
from telegram_alerts import tg_ui as ui  # noqa: E402

LOG_DIR = ROOT / "logs"
STATE_FILE = ROOT / "database" / "hero_zero_exit_state.json"
TAG = "HZEXIT"
TICK = 0.05
MIN_SALE_VALUE = 40.0            # below this the charges are larger than the sale: let it expire
DONE = {"COMPLETE", "REJECTED", "CANCELLED"}
TRIES, POLLS = 6, 4              # up to 6 prices, about 4 seconds each


def planned_trades(log_dir, day):
    """{contract: {"qty", "gtt_ids", "check"}} for today's scans whose buy GTT was placed under the timed exit."""
    out = {}
    for path in sorted(Path(log_dir).glob(f"nifty_hero_zero_{day:%Y%m%d}_*.json")):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        plan, c = d.get("exit_plan"), (d.get("candidates") or [None])[0]
        if not plan or not c or not d.get("gtt_deployed") or not d.get("gtt_id") or d.get("is_fallback"):
            continue
        t = out.setdefault(c["option_symbol"], {"qty": 0, "gtt_ids": [], "check": True, "stop_rs": plan.get("stop_rs"), "target_rs": plan.get("target_rs")})
        t["qty"] += int(c["total_shares"])
        t["gtt_ids"].append(str(d["gtt_id"]))
        t["check"] = t["check"] and bool(plan.get("check_at"))
    return out


def _status(o):
    return str(o.get("status", "")).upper()


def holding(sym, planned_qty, orders, positions):
    """(quantity to sell, average buy price, open sell orders) from Kite's own order book and positions."""
    mine = [o for o in orders if o.get("tradingsymbol") == sym and o.get("product") == "NRML"]
    done = lambda side: [(int(o.get("filled_quantity") or 0), float(o.get("average_price") or 0))  # noqa: E731
                         for o in mine if o.get("transaction_type") == side]
    buys, sells = done("BUY"), done("SELL")
    bought, sold = sum(q for q, _ in buys), sum(q for q, _ in sells)
    net = sum(int(p.get("quantity") or 0) for p in positions if p.get("tradingsymbol") == sym and p.get("product") == "NRML")
    avg = sum(q * p for q, p in buys) / bought if bought else 0.0
    pending = [o for o in mine if o.get("transaction_type") == "SELL" and _status(o) not in DONE]
    return max(0, min(min(planned_qty, bought) - sold, net)), avg, pending


def bought_after_check(sym, orders):
    """True when the first fill came at or after 15:00: too late for the 15:00 check, sold at 15:20 (as in the backtest)."""
    times = [str(o.get("exchange_timestamp") or o.get("order_timestamp") or "")[11:16] for o in orders
             if o.get("tradingsymbol") == sym and o.get("product") == "NRML" and o.get("transaction_type") == "BUY"
             and int(o.get("filled_quantity") or 0) > 0]
    return bool(times) and min(times) >= rules.HERO_ZERO_CHECK_AT


def prices(kite, sym):
    """(last price, best bid); raises when Kite gives no price."""
    q = (kite.quote([f"NFO:{sym}"]) or {}).get(f"NFO:{sym}") or {}
    last = float(q.get("last_price") or 0)
    if last <= 0:
        raise RuntimeError("Kite returned no price")
    bids = (q.get("depth") or {}).get("buy") or [{}]
    return last, float(bids[0].get("price") or 0)


def sell_price(bid, last, attempt):
    """A limit under the best bid, so it fills like a market order; 3% lower on each new try."""
    return round(max(TICK, int((bid or last) * (1 - 0.03 * (attempt + 1)) / TICK + 1e-6) * TICK), 2)


def sell(kite, sym, qty, pending, known_ids, sleep=time.sleep, own_ids=()):
    """Sell qty now; known_ids are the orders that existed before. Returns (sold quantity, average price, error text or '')."""
    if any(str(o.get("tag") or "") != TAG and str(o.get("order_id")) not in own_ids for o in pending) or len(pending) > 1:
        return 0, 0.0, "Another sell order for this contract is already open in Kite."
    oid = pending[0]["order_id"] if pending else None
    o = {}
    for attempt in range(TRIES):
        try:
            last, bid = prices(kite, sym)
            px = sell_price(bid, last, attempt)
            if oid is None:
                try:
                    oid = kite.place_order(variety="regular", exchange="NFO", tradingsymbol=sym, transaction_type="SELL",
                                           quantity=qty, product="NRML", order_type="LIMIT", price=px, validity="DAY", tag=TAG)
                except Exception as ex:  # noqa: BLE001 - the order may still have reached Zerodha
                    sleep(2)
                    why = str(ui._redact(ex))[:200]
                    try:
                        sent = [x for x in kite.orders() if x.get("tradingsymbol") == sym and x.get("tag") == TAG
                                and str(x.get("order_id")) not in known_ids]
                    except Exception:  # noqa: BLE001 - never send a second order blind; the next run reads the book again
                        return 0, 0.0, f"Unclear whether the sell order was sent ({why})."
                    if not sent:
                        return 0, 0.0, why
                    oid = sent[-1]["order_id"]
            else:
                kite.modify_order(variety="regular", order_id=oid, order_type="LIMIT", price=px)
        except Exception as ex:  # noqa: BLE001 - e.g. the order filled while it was being changed
            print(f"⚠️ {sym}: {ui._redact(ex)}")
            if oid is None:
                sleep(1)
                continue
        for _ in range(POLLS):
            sleep(1)
            try:
                o = (kite.order_history(oid) or [{}])[-1]
            except Exception:  # noqa: BLE001
                continue
            if _status(o) in DONE:
                break
        if _status(o) in DONE:
            break
    filled, avg = int(o.get("filled_quantity") or 0), float(o.get("average_price") or 0)
    if _status(o) == "COMPLETE":
        return filled or qty, avg, ""
    if oid is None:
        return 0, 0.0, "No price from Kite, so no sell order was sent."
    return filled, avg, str(o.get("status_message") or f"Sell order {oid} is {_status(o) or 'unconfirmed'}")[:200]


def _order_ids(g):
    ids = [((leg.get("result") or {}).get("order_result") or {}).get("order_id") for leg in (g or {}).get("orders") or []]
    return {str(i) for i in ids if i}


def release_exit_gtt(kite, sym):
    """Remove our stop/target GTT before selling. Returns the order ids it already sent; raises if it is still active."""
    from src.scanners import gtt_fill_sentinel as sentinel
    gid = str((sentinel.load_state().get("attached_ocos", {}).get(sym) or {}).get("trigger_id"))
    find = lambda: next((g for g in kite.get_gtts() or [] if str(g.get("id")) == gid), None)  # noqa: E731
    g = find()
    if g and str(g.get("status", "")).lower() == "active":
        try:
            kite.delete_gtt(g["id"])
            print(f"🧹 Removed stop/target GTT #{gid} for {sym}")
        except Exception:  # noqa: BLE001 - it may have triggered this second
            g = find()
            if g and str(g.get("status", "")).lower() == "active":
                raise
        else:
            g = find()
    return _order_ids(g)


def cancel_unfilled_buys(kite, trades):
    """Remove the scanner's buy GTTs and their waiting orders, so nothing is bought after the sale."""
    problems = []
    for g in kite.get_gtts() or []:
        sym = (g.get("condition") or {}).get("tradingsymbol")
        if sym not in trades or str(g.get("id")) not in trades[sym]["gtt_ids"]:
            continue
        try:
            if str(g.get("status", "")).lower() == "active":
                kite.delete_gtt(g["id"])
                print(f"🧹 Cancelled unfilled buy GTT #{g['id']} for {sym}")
            for leg in g.get("orders") or []:
                oid = ((leg.get("result") or {}).get("order_result") or {}).get("order_id")
                if oid and any(str(o.get("order_id")) == str(oid) and _status(o) not in DONE for o in kite.orders()):
                    kite.cancel_order(variety="regular", order_id=oid)
                    print(f"🧹 Cancelled waiting buy order {oid} for {sym}")
        except Exception as ex:  # noqa: BLE001
            problems.append((sym, str(ui._redact(ex))[:200]))
    return problems


def _load_state(day):
    try:
        s = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if s.get("day") == day.isoformat():
            return s
    except (OSError, json.JSONDecodeError):
        pass
    return {"day": day.isoformat(), "decision": {}, "told": []}


def _save_state(s):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(s, indent=1), encoding="utf-8")


def run(kite, phase, now=None, send=print, sleep=time.sleep, dry_run=False, log_dir=None):
    """One pass. Returns [(contract, action)] for the log and the tests."""
    now, done = now or datetime.now(), []
    trades = planned_trades(log_dir or LOG_DIR, now.date())
    if phase == "check":
        trades = {s: t for s, t in trades.items() if t["check"]}
    if not trades:
        return done
    state = _load_state(now.date())

    def tell(key, text):                       # each message once a day; a failed sale is repeated on every run
        if key not in state["told"] and not dry_run:
            if send(text) is not False and not key.startswith("fail"):
                state["told"].append(key)
                _save_state(state)

    if phase == "final" and not dry_run:
        try:
            for sym, err in cancel_unfilled_buys(kite, trades):
                tell(f"fail-buy-{sym}", cards.render_timed_exit_failed(sym, trades[sym]["qty"], "Could not cancel the unfilled buy order. " + err))
        except Exception as ex:  # noqa: BLE001 - still sell what is held
            print(f"⚠️ Could not read GTTs: {ui._redact(ex)}")
    orders, positions = kite.orders() or [], (kite.positions() or {}).get("net") or []
    for sym, t in trades.items():
        qty, avg, pending = holding(sym, t["qty"], orders, positions)
        if qty <= 0:
            done.append((sym, "nothing held"))
            out = [(int(o.get("filled_quantity") or 0), float(o.get("average_price") or 0)) for o in orders
                   if o.get("tradingsymbol") == sym and o.get("product") == "NRML" and o.get("transaction_type") == "SELL"]
            if avg and sum(q for q, _ in out) and not any(k.startswith("sold-") and k.endswith(sym) for k in state["told"]):
                n = sum(q for q, _ in out)
                tell(f"sold-early-{sym}", cards.render_timed_exit_sold(sym, n, avg, sum(q * p for q, p in out) / n, "early"))
            continue
        if phase == "check" and sym not in state["decision"] and bought_after_check(sym, orders):
            done.append((sym, "bought after 15:00"))
            continue
        try:
            last, bid = prices(kite, sym)
        except Exception as ex:  # noqa: BLE001
            done.append((sym, "no price"))
            tell(f"fail-{sym}", cards.render_timed_exit_failed(sym, qty, f"No price from Kite ({type(ex).__name__})."))
            continue
        if phase == "check":
            want = state["decision"].setdefault(sym, "sell" if last < avg else "keep")   # decided once, at 15:00
            if not dry_run:
                _save_state(state)
            if want == "keep":
                done.append((sym, "keep"))
                tell(f"keep-{sym}", cards.render_timed_exit_kept(sym, qty, avg, last))
                continue
        if (bid or last) * qty < MIN_SALE_VALUE and not pending:
            done.append((sym, "left to expire"))
            tell(f"worthless-{sym}", cards.render_timed_exit_worthless(sym, qty, avg, last))
            continue
        if dry_run:
            done.append((sym, f"would sell {qty}"))
            continue
        try:                                   # our stop/target GTT goes first, then look again at what is really held
            own = release_exit_gtt(kite, sym)
            orders, positions = kite.orders() or [], (kite.positions() or {}).get("net") or []
        except Exception as ex:  # noqa: BLE001
            done.append((sym, "FAILED: GTT not removed"))
            tell(f"fail-{sym}", cards.render_timed_exit_failed(sym, qty, f"Could not remove the stop/target GTT ({ui._redact(ex)}), so no sell order was sent."))
            continue
        qty, avg, pending = holding(sym, t["qty"], orders, positions)
        if qty <= 0:
            done.append((sym, "sold by its GTT"))
            continue
        sold, px, err = sell(kite, sym, qty, pending, {str(o.get("order_id")) for o in orders}, sleep, own)
        if err:
            done.append((sym, f"FAILED: {err}"))
            tell(f"fail-{sym}", cards.render_timed_exit_failed(sym, qty - sold, err))
        else:
            done.append((sym, f"sold {sold} @ {px}"))
            tell(f"sold-{phase}-{sym}", cards.render_timed_exit_sold(sym, sold, avg, px, phase))
    return done


def main():
    ap = argparse.ArgumentParser(description="NIFTY Hero-Zero timed exit")
    ap.add_argument("--phase", choices=["check", "final"], required=True)
    ap.add_argument("--dry-run", action="store_true", help="Show what would be sold; sends no order and no Telegram")
    args = ap.parse_args()
    if not planned_trades(LOG_DIR, datetime.now().date()):
        return 0                               # nothing was bought by the system today: no Kite call
    from src.scanners.nifty_hero_zero_expiry_scanner import _send_hero_zero_tg, get_kite_client
    send = _send_hero_zero_tg
    kite = get_kite_client()
    if kite is None:
        send(cards.render_timed_exit_failed("NIFTY Hero-Zero", 0, "Could not connect to Zerodha Kite."))
        return 1
    try:
        done = run(kite, args.phase, send=send, dry_run=args.dry_run)
    except Exception as ex:  # noqa: BLE001
        send(cards.render_timed_exit_failed("NIFTY Hero-Zero", 0, str(ui._redact(ex))[:200]))
        raise
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), args.phase, done)
    return 1 if any("FAILED" in a or a == "no price" for _, a in done) else 0


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
