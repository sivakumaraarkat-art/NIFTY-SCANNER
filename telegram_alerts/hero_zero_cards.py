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


def render_scan(index: str, candidates: List[Dict[str, Any]], time_label: str,
                budget: Optional[float] = None) -> str:
    synthetic = any(c.get("is_tradable") is False or c.get("is_fallback") is True for c in candidates)
    n = len(candidates)
    head = ui.header("🔥", f"{index} Hero-Zero · expiry day",
                     f"{ui.now_ist().strftime('%a %d %b')} · {time_label} · {n} strike{'s' if n != 1 else ''}")
    if synthetic:
        head += "\n" + ui.banner("SYNTHETIC TEST DATA — NOT TRADABLE")
    cards = []
    for i, c in enumerate(candidates, 1):
        opt = str(c.get("option_type", "CE")).upper()
        entry, sl = float(c.get("ltp", 0)), float(c.get("sl", 0))
        sizing = [("Size", f"{c.get('recommended_qty', 1)} × {c.get('lot_size', 0)} = {c.get('total_shares', 0)}"),
                  ("Capital", ui.rupees(float(c.get("capital_needed", 0)), 0)
                   + (f" / {ui.rupees(budget, 0)}" if budget else "")),
                  ("Loss at stop", ui.rupees(float(c.get("max_risk", 0)), 0))]
        facts = [c.get("option_symbol", ""), f"score {c.get('score', '—')}",
                 f"spot {ui.rupees(float(c.get('spot_price', 0)), 0)}",
                 f"OI {_num(c.get('oi'))}", f"vol {_num(c.get('volume'))}"]
        extra = []
        if c.get("sentiment_catalyst"):
            extra.append(ui.line("Why", ui.esc(c["sentiment_catalyst"])))
        if c.get("is_tradable") is False:
            extra.append(ui.banner("not tradable"))
        cards.append(ui.option_card(f"{i} · {index} {int(float(c.get('strike', 0)))} {opt}",
                                    "🟢" if opt == "CE" else "🔴", facts, entry, sl,
                                    float(c.get("t1", 0)), float(c.get("t2", 0)) or None, sizing, extra))
    closing = [ui.note("Lottery-style expiry trade: the premium can go to zero. Levels are illustrative; "
                       "check the live contract and liquidity first."),
               ui.footer("scan match, not advice")]
    return ui.scan_message(head, cards, closing)


def render_gtt_placed(index: str, gtt_id, symbol: str, trigger: float, limit: float, qty: int, lots,
                      loss_at_stop: Optional[float] = None) -> str:
    rows = [("GTT id", str(gtt_id)), ("Buy above", ui.rupees(trigger)), ("Limit", ui.rupees(limit)),
            ("Quantity", f"{qty} ({lots} lots)"), ("Order value", ui.rupees(qty * limit, 0))]
    if loss_at_stop is not None:
        rows.append(("Loss at stop", ui.rupees(loss_at_stop, 0)))
    return ui.join(ui.header("✅", f"{index} GTT placed on Zerodha", ui.short_contract(symbol)),
                   ui.RULE, ui.kv(rows),
                   ui.note("Live order: it buys automatically if the premium trades above the trigger."),
                   ui.footer())


def render_gtt_failed(index: str, error: Any) -> str:
    return ui.join(ui.header("❌", f"{index} GTT not placed"), ui.RULE,
                   f"<code>{ui.esc(ui._redact(error))[:300]}</code>",
                   ui.note("No order is live. Place it by hand if you still want the trade."), ui.footer())


def render_summary(index: str, evaluations: List[Dict[str, Any]], day_label: str) -> str:
    cap = sum(float(e.get("capital", 0)) for e in evaluations)
    pnl = sum(float(e.get("pnl", 0)) for e in evaluations)
    t1 = sum(1 for e in evaluations if e.get("t1_hit"))
    t2 = sum(1 for e in evaluations if e.get("t2_hit"))
    roi = pnl / cap * 100 if cap else 0.0
    rows = []
    for e in evaluations:
        if e.get("t2_hit"):
            code = f"T2 {e.get('t2_time') or ''}"
        elif e.get("t1_hit"):
            code = f"T1 {e.get('t1_time') or ''}" + (" → cost" if e.get("runner_be_hit") else "")
        elif e.get("sl_hit"):
            code = f"SL {e.get('sl_time') or ''}"
        else:
            code = "expired"
        entry = float(e.get("entry_price", 0))
        detail = ui.kv([("Entry", ui.rupees(entry)),
                        ("Peak", f"{ui.rupees(float(e.get('peak_high', 0)))}  {float(e.get('max_gain_pct', 0)):+.0f}%"),
                        ("15:30 settle", ui.rupees(float(e.get("settlement_price", 0)))),
                        ("Size", f"{e.get('recommended_qty')} × {e.get('lot_size')}")])
        rows.append(ui.join(ui.trade_line(float(e.get("pnl", 0)), e.get("option_symbol", "?"), code.strip(),
                                          float(e.get("pnl", 0))), detail))
    summary = ui.kv([("Net P&L", f"{ui.rupees(pnl, 0, signed=True)}  {roi:+.0f}%"),
                     ("Capital", ui.rupees(cap, 0)),
                     ("Hit T1 / T2", f"{t1}/{len(evaluations)} · {t2}/{len(evaluations)}")])
    return ui.join(ui.header(ui.tone(pnl), f"{index} Hero-Zero · 15:50 result", day_label),
                   ui.RULE, summary, ui.THIN, f"\n{ui.THIN}\n".join(rows), ui.RULE,
                   ui.note("Graded from 1-minute candles on the alerted strike (paper). "
                           "T1 books half at 2×; the rest trails to cost. Charges not included."),
                   ui.footer("paper"))
