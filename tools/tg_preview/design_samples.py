"""Build Telegram design samples (current + 3 styles) from a real BTST batch. Writes samples.json.

Usage: python tools/tg_preview/design_samples.py BATCH_JSON OUT_JSON
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from telegram_alerts import tg_ui as ui  # noqa: E402
from telegram_alerts.options_alert_sender import render_options_scan  # noqa: E402

E = ui.esc


def short(text, n):
    """Cut at a word boundary with an ellipsis, never mid-word."""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def pc(x, entry):
    return f"{(x - entry) / entry * 100:+.0f}%"


def facts(c):
    entry, sl = float(c["entry_price"]), float(c["powerful_sl"])
    return dict(sym=c["symbol"], strike=f"{float(c['strike']):,.0f}", typ=c["option_type"], entry=entry, sl=sl,
                t1=float(c["t1"]), t2=float(c["t2"]), lots=int(c["recommended_qty"]), lot=int(c["lot_size"]),
                cap=float(c["capital_needed"]), risk=float(c["max_risk"]), score=c.get("score"),
                delta=abs(float(c.get("delta", 0))), iv=float(c.get("iv", 0)), dte=c.get("dte"),
                dot="🟢" if c["option_type"] == "CE" else "🔴",
                news=short((c.get("meta") or {}).get("headline") or "", 75),
                nsrc=(c.get("meta") or {}).get("unique_sources"))


def tag(label):
    return f"🧪 <b>DESIGN SAMPLE {label}</b> — not a real alert\n"


# ── Style A: card with one aligned table ────────────────────────────
def style_a(cands, date):
    head = f"🌙 <b>BTST SIGNALS</b> · {date}\n<i>{len(cands)} setups · sell all at 09:15 open</i>"
    cards = []
    for c in cands:
        f = facts(c)
        rows = [("Entry", f"₹{f['entry']:,.2f}", ""), ("Stop", f"₹{f['sl']:,.2f}", pc(f["sl"], f["entry"])),
                ("Target 1", f"₹{f['t1']:,.2f}", pc(f["t1"], f["entry"])), ("Target 2", f"₹{f['t2']:,.2f}", pc(f["t2"], f["entry"]))]
        tbl = ui.table(rows, "lrr")
        size = ui.table([(f"{f['lots']} lots × {f['lot']}", ui.rupees(f["cap"], 0)), ("Loss at stop", ui.rupees(f["risk"], 0))], "lr")
        cards.append(ui.join(f"{f['dot']} <b>BUY {E(f['sym'])} {f['strike']} {f['typ']}</b>",
                             f"<i>Score {f['score']} · Δ {f['delta']:.2f} · IV {f['iv']:.0f}% · {f['dte']} days left</i>",
                             tbl, size, f"📰 {E(f['news'])}" if f["news"] else ""))
    return tag("A · card + table") + ui.join(head, ui.RULE, f"\n\n{ui.THIN}\n".join(cards), ui.RULE,
                                              "<i>Paper signals, not advice</i>")


# ── Style B: emoji lines, no monospace ─────────────────────────────
def style_b(cands, date):
    out = [f"🌙 <b>BTST SIGNALS — {date}</b>", f"<i>{len(cands)} setups · sell all at 09:15 open</i>", ""]
    for i, c in enumerate(cands, 1):
        f = facts(c)
        out += [f"{f['dot']} <b>{i}. BUY {E(f['sym'])} {f['strike']} {f['typ']}</b>  ·  ⭐ {f['score']}",
                f"🎯 Entry  <b>₹{f['entry']:,.2f}</b>",
                f"🛑 Stop   ₹{f['sl']:,.2f}  <i>({pc(f['sl'], f['entry'])})</i>",
                f"✅ T1  ₹{f['t1']:,.2f} <i>({pc(f['t1'], f['entry'])})</i>  ·  T2  ₹{f['t2']:,.2f} <i>({pc(f['t2'], f['entry'])})</i>",
                f"📦 {f['lots']} lots × {f['lot']} = <b>{ui.rupees(f['cap'], 0)}</b>  ·  risk {ui.rupees(f['risk'], 0)}",
                f"📰 <i>{E(f['news'])}</i>" if f["news"] else "", ""]
    out.append("<i>Paper signals, not advice</i>")
    return tag("B · emoji lines") + "\n".join(x for x in out if x is not None)


# ── Style C: one quote block per trade ─────────────────────────────
def style_c(cands, date):
    out = [f"🌙 <b>BTST SIGNALS</b>  |  {date}", f"<i>{len(cands)} setups · sell all at 09:15 open</i>"]
    for c in cands:
        f = facts(c)
        out.append("<blockquote>" + "\n".join([
            f"{f['dot']} <b>{E(f['sym'])} {f['strike']} {f['typ']}</b>   ⭐ {f['score']}",
            f"Buy   <code>₹{f['entry']:,.2f}</code>",
            f"Stop  <code>₹{f['sl']:,.2f}</code>  {pc(f['sl'], f['entry'])}",
            f"Tgt   <code>₹{f['t1']:,.2f}</code> → <code>₹{f['t2']:,.2f}</code>",
            f"Size  {f['lots']}×{f['lot']} · {ui.rupees(f['cap'], 0)} · risk {ui.rupees(f['risk'], 0)}",
        ] + ([f"<i>📰 {E(f['news'])}</i>"] if f["news"] else [])) + "</blockquote>")
    out.append("<i>Paper signals, not advice</i>")
    return tag("C · quote blocks") + "\n".join(out)


def main():
    batch = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    cands = [c for c in batch["selected_candidates"] if c.get("option_type") == "CE"][:2]
    date = "Fri 18 Dec"
    current = tag("0 · current design") + render_options_scan(cands, is_btst=True, batch_id=None,
                                                              n_stock=len(cands), n_index=0)
    samples = [("0_current", current), ("A_card_table", style_a(cands, date)),
               ("B_emoji_lines", style_b(cands, date)), ("C_quote_blocks", style_c(cands, date)),
               ("D_price_ladder", style_d(cands, date)), ("E_ticket_box", style_e(cands, date)),
               ("F_tap_to_expand", style_f(cands, date))]
    Path(sys.argv[2]).write_text(json.dumps(samples, ensure_ascii=False, indent=1), encoding="utf-8")
    for name, text in samples:
        print(name, len(text))



# ── Style D: price ladder (targets above, stop below) ──────────────
def style_d(cands, date):
    nums = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
    out = [f"🌙 <b>BTST SIGNALS</b>", f"📅 {date}  ·  {len(cands)} setups  ·  exit 09:15 open", "━━━━━━━━━━━━━━━━━━"]
    for i, c in enumerate(cands):
        f = facts(c)
        rr = (f["t1"] - f["entry"]) / (f["entry"] - f["sl"]) if f["entry"] > f["sl"] else 0
        filled = max(1, min(10, round(f["score"] / 10)))
        out += ["",
                f"{nums[i]} <b>{E(f['sym'])} {f['strike']} {f['typ']}</b>  {f['dot']} BUY",
                f"<code>{'▰' * filled}{'▱' * (10 - filled)}</code> {f['score']}/100",
                f"🏁 <b>₹{f['t2']:,.2f}</b>  T2  <i>{pc(f['t2'], f['entry'])}</i>",
                f"🎯 <b>₹{f['t1']:,.2f}</b>  T1  <i>{pc(f['t1'], f['entry'])}</i>",
                f"🔵 <b>₹{f['entry']:,.2f}</b>  BUY",
                f"🛑 <b>₹{f['sl']:,.2f}</b>  SL  <i>{pc(f['sl'], f['entry'])}</i>",
                f"💼 {f['lots']} lots × {f['lot']} · {ui.rupees(f['cap'], 0)} · risk {ui.rupees(f['risk'], 0)} · R:R 1:{rr:.1f}",
                f"📰 <i>{E(f['news'])}</i>" if f["news"] else ""]
    out += ["", "━━━━━━━━━━━━━━━━━━", "<i>Paper signals · not advice</i>"]
    return tag("D · price ladder") + "\n".join(out).replace("\n\n\n", "\n\n")


# ── Style E: boxed ticket (monospace) ──────────────────────────────
def style_e(cands, date):
    W = 28
    def row(l, r=""):
        return "│ " + (l + r.rjust(W - len(l))) + " │"
    out = [f"🌙 <b>BTST SIGNALS · {date}</b>", f"<i>{len(cands)} setups · exit at 09:15 open</i>"]
    for i, c in enumerate(cands, 1):
        f = facts(c)
        box = ["╭" + "─" * (W + 2) + "╮",
               row("BUY", f"₹{f['entry']:,.2f}"),
               row("STOP", f"₹{f['sl']:,.2f} {pc(f['sl'], f['entry']):>5}"),
               row("T1", f"₹{f['t1']:,.2f} {pc(f['t1'], f['entry']):>5}"),
               row("T2", f"₹{f['t2']:,.2f} {pc(f['t2'], f['entry']):>5}"),
               "├" + "─" * (W + 2) + "┤",
               row(f"{f['lots']} × {f['lot']}", ui.rupees(f['cap'], 0)),
               row("Risk at stop", ui.rupees(f['risk'], 0)),
               "╰" + "─" * (W + 2) + "╯"]
        out.append(f"\n{f['dot']} <b>{i} · {E(f['sym'])} {f['strike']} {f['typ']}</b>   ⭐ {f['score']}"
                   "<pre>" + E("\n".join(box)) + "</pre>" + (f"📰 <i>{E(f['news'])}</i>" if f["news"] else ""))
    out.append("<i>Paper signals · not advice</i>")
    return tag("E · ticket box") + "\n".join(out)


# ── Style F: one line per trade, details tap-to-expand ─────────────
def style_f(cands, date):
    out = [f"🌙 <b>BTST SIGNALS</b> · {date}", f"<i>{len(cands)} setups · exit at 09:15 open · tap a trade for details</i>", ""]
    for c in cands:
        f = facts(c)
        out.append(f"{f['dot']} <b>{E(f['sym'])} {f['strike']} {f['typ']}</b>  ·  buy <b>₹{f['entry']:,.2f}</b>  ·  SL ₹{f['sl']:,.2f}")
        out.append("<blockquote expandable>" + "\n".join([
            f"🎯 T1 ₹{f['t1']:,.2f} ({pc(f['t1'], f['entry'])})   🏁 T2 ₹{f['t2']:,.2f} ({pc(f['t2'], f['entry'])})",
            f"💼 {f['lots']} lots × {f['lot']} = {ui.rupees(f['cap'], 0)}",
            f"🛑 Loss at stop {ui.rupees(f['risk'], 0)}",
            f"📊 Score {f['score']} · Δ {f['delta']:.2f} · IV {f['iv']:.0f}% · {f['dte']}d left",
        ] + ([f"📰 {E(f['news'])}"] if f["news"] else [])) + "</blockquote>")
    out.append("<i>Paper signals · not advice</i>")
    return tag("F · tap to expand") + "\n".join(out)


if __name__ == "__main__":
    main()
