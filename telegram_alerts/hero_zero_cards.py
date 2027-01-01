"""Hero-Zero (NIFTY / SENSEX expiry) Telegram messages in the shared tg_ui layout."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

try:
    from telegram_alerts import tg_ui as ui
except ImportError:  # run from inside telegram_alerts/
    import tg_ui as ui  # type: ignore[no-redef]


def _num(v) -> str:
    try:
        return f"{int(v):,}" if v else "—"
    except (TypeError, ValueError):
        return "—"


def _plan_text(plan: Dict[str, Any]) -> str:
    if plan.get("alert_only"):
        return f"Nothing is bought or sold for you. If you buy it yourself, close it by {plan['sell_at']}."
    first = f"Sold at {plan['check_at']} if it is below the buy price; otherwise sold" if plan.get("check_at") else "Sold"
    if not plan.get("stop_rs"):
        return f"No stop, no target. {first} at {plan['sell_at']}, automatically."
    return (f"After the buy fills, a GTT for a ₹{plan['stop_rs']:,.0f} loss limit and a ₹{plan['target_rs']:,.0f} profit target goes to Zerodha. "
            f"{first} at {plan['sell_at']}, automatically.")


def render_scan(index: str, candidates: List[Dict[str, Any]], time_label: str,
                budget: Optional[float] = None, alert_only: bool = False) -> str:
    synthetic = any(c.get("is_tradable") is False or c.get("is_fallback") is True for c in candidates)
    n = len(candidates)
    head = ui.header("🔥", f"{index} Hero-Zero · expiry day",
                     f"{ui.now_ist().strftime('%a %d %b')} · {time_label} · {n} strike{'s' if n != 1 else ''}")
    if synthetic:
        head += "\n" + ui.banner("SYNTHETIC TEST DATA — NOT TRADABLE")
    cards = []
    for i, c in enumerate(candidates, 1):
        opt = str(c.get("option_type", "CE")).upper()
        no_stop = c.get("no_stop") is True or c.get("sl") is None
        entry, sl = float(c.get("ltp", 0)), (None if no_stop else float(c.get("sl", 0)))
        sizing = [("Size", f"{c.get('recommended_qty', 1)} × {c.get('lot_size', 0)} = {c.get('total_shares', 0)}"),
                  ("Capital", ui.rupees(float(c.get("capital_needed", 0)), 0)
                   + (f" / {ui.rupees(budget, 0)}" if budget else "")),
                  ("Max loss (premium)" if no_stop else "Loss at stop", ui.rupees(float(c.get("max_risk", 0)), 0))]
        facts = [c.get("option_symbol", ""), f"score {c.get('score', '—')}",
                 f"spot {ui.rupees(float(c.get('spot_price', 0)), 0)}",
                 f"OI {_num(c.get('oi'))}", f"vol {_num(c.get('volume'))}"]
        extra = []
        if c.get("sentiment_catalyst"):
            extra.append(ui.line("Why", ui.esc(c["sentiment_catalyst"])))
        plan = c.get("exit_plan")
        own_levels = bool(plan) and not plan.get("alert_only")   # stop/target GTT levels of a trade the scan orders itself
        if plan:
            extra.append(ui.note(_plan_text(plan)))
        elif no_stop:
            extra.append(ui.note("No stop: sell the whole position at Target 1 (2×) or hold to the expiry settlement."))
        if c.get("is_tradable") is False:
            extra.append(ui.banner("not tradable"))
        cards.append(ui.option_card(f"{i} · {index} {int(float(c.get('strike', 0)))} {opt}",
                                    "🟢" if opt == "CE" else "🔴", facts, entry, sl,
                                    float(c.get("target") or 0) if own_levels else float(c.get("t1", 0)), None if own_levels else float(c.get("t2", 0)) or None, sizing, extra))
    closing = [ui.note("Lottery-style expiry trade: the premium can go to zero. Levels are illustrative; "
                       "check the live contract and liquidity first."),
               ui.footer("scan match, not advice")]
    if alert_only and not synthetic:
        closing.insert(0, ui.banner("ALERT ONLY: no order was placed. If you buy, use NRML, not MIS."))
    return ui.scan_message(head, cards, closing)


def render_no_setup(index: str, time_label: str, min_prem: float, max_prem: float) -> str:
    """The scan worked, but no contract passed the filters."""
    return ui.join(ui.header("⚪", f"{index} Hero-Zero · no setup",
                             f"{ui.now_ist().strftime('%a %d %b')} · {time_label}"),
                   ui.RULE,
                   ui.note(f"The scan ran normally. No option priced ₹{min_prem:g}–{max_prem:g} passed the volume and "
                           "open-interest checks. No order was placed."),
                   ui.footer())


def render_scan_failed(index: str, time_label: str, reason: str) -> str:
    """The scan could not see the market, so 'no setup' would be a false statement."""
    return ui.join(ui.header("🚨", f"{index} Hero-Zero · scan problem",
                             f"{ui.now_ist().strftime('%a %d %b')} · {time_label}"),
                   ui.RULE, ui.note(reason),
                   ui.note("This is not a 'no setup' result. No order was placed."), ui.footer())


def render_gtt_placed(index: str, gtt_id, symbol: str, trigger: float, limit: float, qty: int, lots,
                      loss_at_stop: Optional[float] = None, no_stop: bool = False, exit_plan: Optional[Dict[str, Any]] = None) -> str:
    rows = [("GTT id", str(gtt_id)), ("Buy above", ui.rupees(trigger)), ("Limit", ui.rupees(limit)),
            ("Quantity", f"{qty} ({lots} lots)"), ("Order value", ui.rupees(qty * limit, 0))]
    if no_stop:
        rows.append(("Max loss (premium)", ui.rupees(qty * limit, 0)))
    elif loss_at_stop is not None:
        rows.append(("Loss at stop", ui.rupees(loss_at_stop, 0)))
    return ui.join(ui.header("✅", f"{index} GTT placed on Zerodha", ui.short_contract(symbol)),
                   ui.RULE, ui.kv(rows),
                   ui.note("Live order: it buys automatically if the premium trades above the trigger."
                           + (" " + _plan_text(exit_plan) if exit_plan else "")),
                   ui.footer())


def render_gtt_failed(index: str, error: Any) -> str:
    return ui.join(ui.header("❌", f"{index} GTT not placed"), ui.RULE,
                   f"<code>{ui.esc(ui._redact(error))[:300]}</code>",
                   ui.note("No order is live. Place it by hand if you still want the trade."), ui.footer())


def _exit_card(icon: str, title: str, sym: str, sub: str, rows, *notes: str) -> str:
    return ui.join(ui.header(icon, f"{title} · {ui.short_contract(sym)}", sub), ui.RULE, ui.kv(rows) if rows else "", *notes, ui.footer())


def render_timed_exit_sold(sym: str, qty: int, avg: float, px: float, phase: str) -> str:
    pnl = (px - avg) * qty
    why = {"check": "It was below the buy price at 15:00.", "stop": "It was already below the stop, so it was sold at once.",
           "early": "Sold before the clock sale: by its stop/target GTT, or by you."}.get(phase, "The 15:20 sale.")
    return _exit_card(ui.tone(pnl), "Hero-Zero sold", sym, f"{qty} @ ₹{px:,.2f}",
                      [("Bought", ui.rupees(avg)), ("Sold", ui.rupees(px)), ("P&L before charges", ui.rupees(pnl, 0, signed=True))], ui.note(why))


def render_target_not_set(sym: str, qty: int, avg: float, target: float, error: Any) -> str:
    return _exit_card("⚠️", "Hero-Zero target GTT not placed", sym, f"{qty} @ ₹{avg:,.2f}", [("Wanted target", ui.rupees(target))],
                      f"<code>{ui.esc(ui._redact(error))[:300]}</code>", ui.note("It tries again in 2 minutes. The sale at 15:20 still runs."))


def render_timed_oco(sym: str, qty: int, avg: float, sl: Optional[float], target: float, gid, check: bool) -> str:
    return _exit_card("🛡️", "Hero-Zero bought · " + ("stop + target set" if sl else "target set"), sym, f"{qty} @ ₹{avg:,.2f}",
                      [("Stop", ui.rupees(sl) if sl else "not needed: the whole premium is within the limit"), ("Target", ui.rupees(target)), ("GTT", f"#{gid}"),
                       ("Loss at stop" if sl else "Most you can lose", ui.rupees((avg - (sl or 0)) * qty, 0))],
                      ui.note(("Also sold at 15:00 if below the buy price, otherwise" if check else "If neither is hit, it is sold") + " at 15:20."))


def render_timed_exit_kept(sym: str, qty: int, avg: float, last: float) -> str:
    return _exit_card("⏳", "Hero-Zero kept", sym, f"{qty} @ ₹{avg:,.2f}", [("Bought", ui.rupees(avg)), ("Now", ui.rupees(last))],
                      ui.note("At or above the buy price at 15:00, so it stays open. It is sold at 15:20."))


def render_timed_exit_worthless(sym: str, qty: int, avg: float, last: float) -> str:
    return _exit_card("⚪", "Hero-Zero left to expire", sym, f"{qty} @ ₹{avg:,.2f}", [("Bought", ui.rupees(avg)), ("Now", ui.rupees(last))],
                      ui.note("Selling would cost more in charges than it brings in."))


def render_timed_exit_failed(sym: str, qty: int, reason: str) -> str:
    return _exit_card("🚨", "HERO-ZERO NOT SOLD", sym, f"{qty} still open" if qty else "sale could not run", [],
                      f"<code>{ui.esc(reason)}</code>", ui.banner("Open Kite now: check this position and its orders, and sell by hand if needed."))


def _paper_code(e: Dict[str, Any]) -> str:
    if e.get("no_data"):
        return "no price data"
    if e.get("not_bought"):
        return "not bought, trigger not reached"
    if e.get("t2_hit"):
        return f"T2 {e.get('t2_time') or ''}"
    if e.get("sold_time"):
        return ("stop " if e.get("sl_hit") else "target " if e.get("t1_hit") else "sold ") + e["sold_time"]
    if e.get("t1_hit"):
        return f"T1 {e.get('t1_time') or ''}" + (" → cost" if e.get("runner_be_hit") else "")
    if e.get("sl_hit"):
        return f"SL {e.get('sl_time') or ''}"
    return "expired"


def render_summary(index: str, evaluations: List[Dict[str, Any]], day_label: str) -> str:
    live = [e for e in evaluations if e.get("source") == "LIVE"]
    paper = [e for e in evaluations if e.get("source") != "LIVE"]
    blocks = []
    if live:
        net = sum(float(e.get("net_pnl", e.get("pnl", 0))) for e in live)
        cap = sum(float(e.get("capital", 0)) for e in live)
        blocks.append(ui.join(
            "<b>💼 Real trades (Zerodha fills)</b>",
            ui.kv([("Net P&L", f"{ui.rupees(net, 0, signed=True)}  {net / cap * 100:+.0f}%" if cap else ui.rupees(net, 0, signed=True)),
                   ("Charges", ui.rupees(-sum(float(e.get('charges', 0)) for e in live), 0)),
                   ("Capital", ui.rupees(cap, 0))])))
        for e in live:
            amt = float(e.get("net_pnl", e.get("pnl", 0)))
            blocks.append(ui.join(
                ui.trade_line(amt, e["option_symbol"], f"bought {e.get('fill_time') or '?'} · {e['outcome'].lower()}", amt),
                ui.kv([("Fill", ui.rupees(float(e["entry_price"]))), ("Qty", f"{e.get('total_shares')}"),
                       ("Peak after fill", f"{ui.rupees(float(e.get('peak_high', 0)))}  {float(e.get('max_gain_pct', 0)):+.0f}%"),
                       ("Last 15:30", ui.rupees(float(e.get("settlement_price", 0))))])))
    if paper:
        pnl = sum(float(e.get("pnl", 0)) for e in paper)
        rows = []
        for e in paper:
            amt = None if e.get("no_data") or e.get("not_bought") else float(e.get("pnl", 0))
            rows.append(ui.trade_line(amt, e.get("option_symbol", "?"),
                                      f"alert {e.get('alert_time', '?')} @ {float(e.get('entry_price', 0)):.2f} · {_paper_code(e).strip()}", amt))
        blocks.append(ui.join("<b>📝 Alerts graded on paper</b>" + ("  <i>(not filled)</i>" if live else ""),
                              ui.kv([("Paper P&L", ui.rupees(pnl, 0, signed=True)), ("Alerts", str(len(paper)))]),
                              "\n".join(rows)))
    headline = (sum(float(e.get("net_pnl", e.get("pnl", 0))) for e in live) if live
                else sum(float(e.get("pnl", 0)) for e in paper))
    sub = day_label + (" · real fills" if live else " · no fills, paper only")
    return ui.join(ui.header(ui.tone(headline), f"{index} Hero-Zero · 15:50 result", sub),
                   ui.RULE, f"\n{ui.THIN}\n".join(blocks), ui.RULE,
                   ui.note("Real trades use Zerodha's executed orders: sold shares at the sale price, the rest at the last "
                           "15:30 price, net of charges. Paper alerts use 1-minute candles after the alert (or after the "
                           "buy GTT would have filled), before charges. NIFTY: stop ₹3,000, target ₹20,000, sold at 15:00 if below the buy price, else 15:20; 15:00 alerts at 15:25. "
                           "Older alerts: all sold at 2×, else the stop or 15:30 price."),
                   ui.footer())
