"""Entry alerts for a small stock watchlist, sent to the Portfolio Telegram bot.

Reads prices and sends messages only: it never places, changes or cancels an order or GTT.
Levels live in config/stock_entry_watch.json.

  dip       price touches the entry -> ENTRY ZONE. A close below the stop cancels the plan.
  breakout  price touches the entry -> "do not buy yet" (once a day).
            A close above the level -> ENTRY CONFIRMED for the next trading day.

Usage: stock_entry_watch.py [--close] [--dry-run]     (--close = the check after the market has closed)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from telegram_alerts import tg_ui as ui  # noqa: E402

CONFIG = ROOT / "config" / "stock_entry_watch.json"
STATE = ROOT / "logs" / "stock_entry_watch_state.json"


def decide(s: dict, q: dict, st: dict, today: str, closing: bool) -> str | None:
    """Which alert is due: touch / confirmed / entry / cancelled / None. st is this stock's saved state."""
    if st.get("done"):
        return None
    last, high, low = q["last"], q["high"], q["low"]
    if s["type"] == "dip":
        if closing and last < s["sl"]:
            return "cancelled"
        if not st.get("entry") and low <= s["entry"] and last > s["sl"]:
            return "entry"
        return None
    if closing:
        return "confirmed" if last > s["level"] else None
    return "touch" if high >= s["entry"] and st.get("touch") != today else None


def apply(st: dict, event: str, today: str) -> None:
    st[event] = today
    if event in ("confirmed", "cancelled"):
        st["done"] = event


def render(s: dict, q: dict, event: str) -> str:
    when = ui.now_ist().strftime("%a %d %b · %H:%M")
    head = {"entry": ("🟢", "Entry zone"), "touch": ("🟡", "Entry price touched"),
            "confirmed": ("🟢", "Entry confirmed"), "cancelled": ("⛔", "Plan cancelled")}[event]
    now = f"▫️ Price now <b>{ui.rupees(q['last'])}</b>"
    if event == "cancelled":
        return ui.join(ui.header(head[0], f"{head[1]}: {s['name']}", when) + "\n" + ui.RULE, now,
                       f"🛑 Closed below the stop {ui.rupees(s['sl'])}. Do not buy.")
    todo = {"entry": f"👉 Buy near {ui.rupees(s['entry'])}, not above {ui.rupees(s['max_buy'])}. Check for bad news first.",
            "touch": f"✋ <b>Do not buy yet.</b> Wait for today's close above {ui.rupees(s.get('level', s['entry']))}. I check it at 15:55.",
            "confirmed": f"👉 Closed above {ui.rupees(s.get('level', s['entry']))}. Buy on the next trading day near {ui.rupees(s['entry'])}, "
                         f"not above {ui.rupees(s['max_buy'])}."}[event]
    if event == "entry" and q["last"] > s["max_buy"]:
        todo = f"✋ It touched {ui.rupees(s['entry'])} but has bounced above {ui.rupees(s['max_buy'])}. Do not chase."
    size = ui.money_line([("", f"{s['qty']} shares"), ("", ui.rupees(s["qty"] * s["entry"], 0)),
                          ("risk", ui.rupees(s["qty"] * (s["entry"] - s["sl"]), 0))])
    return ui.join(ui.header(head[0], f"{head[1]}: {s['name']}", when) + "\n" + ui.RULE, now,
                   ui.ladder(s["entry"], s["sl"], [("T1", s["t1"]), ("T2", s["t2"])], show_r=True), size,
                   todo + (f"\n⚠️ {ui.esc(s['extra'])}" if s.get("extra") else ""),
                   "<i>Alert only. No order was placed.</i>")


def fetch(stocks: list[dict], today: str) -> dict:
    """{id: {last, high, low}} for stocks that traded today (so holidays give nothing)."""
    base = next(p for p in (ROOT.parent, ROOT) if (p / ".kite_access_token").exists())
    rd = lambda f: (base / f).read_text(encoding="utf-8").strip()  # noqa: E731
    r = requests.get("https://api.kite.trade/quote", params=[("i", s["quote"]) for s in stocks], timeout=15,
                     headers={"X-Kite-Version": "3", "Authorization": f"token {rd('.kite_api_key')}:{rd('.kite_access_token')}"})
    if r.status_code != 200:
        raise RuntimeError(f"Kite quote HTTP {r.status_code}")
    data, out = r.json()["data"], {}
    for s in stocks:
        d = data.get(s["quote"])
        if d and str(d.get("last_trade_time", ""))[:10] == today and d["ohlc"]["low"] > 0:
            out[s["id"]] = {"last": d["last_price"], "high": d["ohlc"]["high"], "low": d["ohlc"]["low"]}
    return out


def credentials() -> tuple[str, str]:
    env = dict(os.environ)
    f = ROOT / ".env"
    if f.exists():
        for ln in f.read_text(encoding="utf-8").splitlines():
            k, sep, v = ln.partition("=")
            if sep and not k.strip().startswith("#"):
                env.setdefault(k.strip(), v.strip().strip("'\""))
    return env.get("PORTFOLIO_TELEGRAM_BOT_TOKEN", ""), env.get("PORTFOLIO_TELEGRAM_CHAT_ID", "")


def save(state: dict) -> None:
    STATE.parent.mkdir(exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--close", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="print instead of sending; saves nothing")
    a = ap.parse_args(argv)
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    today = ui.now_ist().date().isoformat()

    def deliver(text: str) -> bool:
        if a.dry_run:
            print(ui.strip_html(text), "\n")
            return False
        return ui.send(*credentials(), text)

    def once(key: str, text: str) -> None:
        if state.get(key) != today and deliver(text):
            state[key] = today
            save(state)

    if date.fromisoformat(today) > date.fromisoformat(cfg["valid_until"]):
        if not state.get("_expired"):
            once("_expired", "⏰ <b>STOCK ENTRY ALERTS HAVE STOPPED</b>\nThe levels were valid until "
                             f"{cfg['valid_until']}. They need new levels after the December results.")
        return 0
    try:
        quotes = fetch(cfg["stocks"], today)
    except Exception as exc:  # network, login or data trouble: say so once a day, after the close
        print(f"{ui.now_ist():%F %T} price check failed: {type(exc).__name__}: {exc}")
        if a.close:
            once("_failed", "⚠️ <b>STOCK ENTRY ALERTS</b>\nI could not read today's closing prices, so no entry was checked. "
                            "Please check the six stocks yourself.")
        return 1
    sent = 0
    for s in cfg["stocks"]:
        q = quotes.get(s["id"])
        st = state.setdefault(s["id"], {})
        event = decide(s, q, st, today, a.close) if q else None
        if event and deliver(render(s, q, event)):
            apply(st, event, today)
            save(state)
            sent += 1
    print(f"{ui.now_ist():%F %T} {'close' if a.close else 'live'} checked {len(quotes)}/{len(cfg['stocks'])} sent {sent}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
