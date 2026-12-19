"""tg_ui.py — one look for every Telegram message, and one reliable way to send it.

Design rules (mobile first, Telegram HTML):
  * One status emoji per heading, not per line.
  * Numbers live in <pre> blocks so columns line up (Telegram renders <pre> monospaced).
  * Rows stay within ~32 characters so nothing wraps on a phone.
  * A whole scan is one message (split only past Telegram's 4096-character limit).

Sending:
  * Retries timeouts, 5xx and 429 (honouring retry_after); never retries a 4xx that will fail again.
  * If Telegram rejects the HTML, resends the same text as plain text instead of dropping the alert.
  * Never prints the bot token.
"""
from __future__ import annotations

import html
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Sequence

import requests

IST = timezone(timedelta(hours=5, minutes=30))
WIDTH = 32
RULE = "━" * 16
THIN = "┈" * 16
MAX_LEN = 3900


# ──────────────────────────────────────────────────────────────
# Text helpers
# ──────────────────────────────────────────────────────────────
def esc(value) -> str:
    return html.escape(str(value), quote=False)


def now_ist() -> datetime:
    return datetime.now(IST)


def rupees(v: Optional[float], decimals: int = 2, signed: bool = False) -> str:
    if v is None:
        return "—"
    sign = ("+" if v > 0 else "-" if v < 0 else "") if signed else ("-" if v < 0 else "")
    return f"{sign}₹{abs(v):,.{decimals}f}"


def pct(v: Optional[float], decimals: int = 1) -> str:
    return "—" if v is None else f"{v:+.{decimals}f}%"


def tone(v: Optional[float]) -> str:
    """Status dot for a P&L or move."""
    if v is None or abs(v) < 1e-9:
        return "⚪"
    return "🟢" if v > 0 else "🔴"


# ──────────────────────────────────────────────────────────────
# Building blocks
# ──────────────────────────────────────────────────────────────
def header(icon: str, title: str, subtitle: str = "") -> str:
    """Bold title line plus a quiet subtitle line."""
    out = f"{icon} <b>{esc(title)}</b>"
    if subtitle:
        out += f"\n<i>{esc(subtitle)}</i>"
    return out


def table(rows: Sequence[Sequence], align: str = "") -> str:
    """Monospaced, column-aligned block. ``align`` is a string of 'l'/'r' per column (default: first l, rest r)."""
    rows = [[("" if c is None else str(c)) for c in r] for r in rows if r is not None]
    if not rows:
        return ""
    ncol = max(len(r) for r in rows)
    rows = [r + [""] * (ncol - len(r)) for r in rows]
    widths = [max(len(r[i]) for r in rows) for i in range(ncol)]
    align = (align or ("l" + "r" * (ncol - 1))).ljust(ncol, "r")
    lines = []
    for r in rows:
        cells = [r[i].ljust(widths[i]) if align[i] == "l" else r[i].rjust(widths[i]) for i in range(ncol)]
        lines.append("  ".join(cells).rstrip())
    return "<pre>" + esc("\n".join(lines)) + "</pre>"


def kv(pairs: Iterable[tuple]) -> str:
    """Two-column key/value block."""
    return table([(k, v) for k, v in pairs], "lr")


def line(label: str, value: str) -> str:
    return f"<b>{esc(label)}</b> {value}"


def note(text: str) -> str:
    return f"<i>{esc(text)}</i>"


def footer(*parts: str) -> str:
    stamp = now_ist().strftime("%d %b %H:%M IST")
    bits = [p for p in parts if p] + [stamp]
    return f"<i>{esc(' · '.join(bits))}</i>"


def join(*blocks: Optional[str]) -> str:
    return "\n".join(b for b in blocks if b)


def levels_table(entry: float, sl: float, t1: float, t2: Optional[float] = None) -> str:
    """Entry / Stop / Targets with % from entry, the core of every trade card."""
    def p(x):
        return f"{(x - entry) / entry * 100:+.1f}%" if entry else ""
    rows = [("Entry", f"₹{entry:,.2f}", ""),
            ("Stop", f"₹{sl:,.2f}", p(sl)),
            ("Target 1", f"₹{t1:,.2f}", p(t1))]
    if t2:
        rows.append(("Target 2", f"₹{t2:,.2f}", p(t2)))
    return table(rows, "lrr")


# ──────────────────────────────────────────────────────────────
# Sending
# ──────────────────────────────────────────────────────────────
def _redact(text) -> str:
    return re.sub(r"bot\d{6,}:[A-Za-z0-9_-]{20,}", "bot<REDACTED>", str(text))


def strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def split_message(text: str, limit: int = MAX_LEN) -> list[str]:
    """Split on blank lines (card boundaries) first, then on lines, never inside a <pre> block."""
    if len(text) <= limit:
        return [text]
    blocks, chunks, cur = text.split("\n\n"), [], ""
    for b in blocks:
        candidate = f"{cur}\n\n{b}" if cur else b
        if len(candidate) <= limit:
            cur = candidate
            continue
        if cur:
            chunks.append(cur)
        if len(b) <= limit:
            cur = b
            continue
        cur = ""
        for ln in b.split("\n"):
            cand = f"{cur}\n{ln}" if cur else ln
            if len(cand) > limit and cur:
                chunks.append(cur)
                cur = ln
            else:
                cur = cand
    if cur:
        chunks.append(cur)
    return chunks


def send(token: Optional[str], chat_id, text: str, *, retries: int = 3, timeout: int = 20,
         silent: bool = False) -> bool:
    """Send (and split if needed). True only if every part was delivered."""
    if not token or not chat_id:
        print("⚠️ Telegram credentials missing; message printed locally only.")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    ok_all = True
    for part in split_message(text):
        payload = {"chat_id": chat_id, "text": part, "parse_mode": "HTML",
                   "disable_web_page_preview": True, "disable_notification": silent}
        delivered = False
        for attempt in range(retries):
            try:
                r = requests.post(url, json=payload, timeout=timeout)
                body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
                if r.status_code == 200 and body.get("ok"):
                    delivered = True
                    break
                desc = str(body.get("description", r.text[:120]))
                if r.status_code == 429:
                    time.sleep(float(body.get("parameters", {}).get("retry_after", 3)) + 0.5)
                    continue
                if r.status_code == 400 and "parse" in desc.lower():
                    # Formatting rejected: deliver the content as plain text rather than lose the alert.
                    payload = {"chat_id": chat_id, "text": strip_html(part), "disable_web_page_preview": True,
                               "disable_notification": silent}
                    continue
                if 500 <= r.status_code < 600:
                    time.sleep(2 * (attempt + 1))
                    continue
                print(f"⚠️ Telegram rejected message ({r.status_code}): {_redact(desc)}")
                break
            except requests.RequestException as exc:
                print(f"⚠️ Telegram send attempt {attempt + 1}/{retries} failed: {type(exc).__name__}")
                time.sleep(2 * (attempt + 1))
        ok_all = ok_all and delivered
        time.sleep(0.35)
    return ok_all


# ──────────────────────────────────────────────────────────────
# Trading-specific helpers
# ──────────────────────────────────────────────────────────────
_OPT = re.compile(r"^([A-Z&\-]+?)(\d{2}(?:[A-Z]{3}|[1-9OND]\d{2}))(\d+(?:\.\d+)?)(CE|PE)$")


def short_contract(symbol: str) -> str:
    """BANKINDIA26DEC125CE -> 'BANKINDIA 125CE'; NIFTY26D2225750PE -> 'NIFTY 25750PE'."""
    m = _OPT.match(str(symbol).upper())
    if not m:
        return str(symbol)
    strike = m.group(3).rstrip("0").rstrip(".") if "." in m.group(3) else m.group(3)
    return f"{m.group(1)} {strike}{m.group(4)}"


def signed(v: Optional[float], decimals: int = 0) -> str:
    """Compact signed number for tables (no ₹, the column header carries it)."""
    if v is None:
        return "—"
    return f"{v:+,.{decimals}f}"


def trade_line(result: Optional[float], contract: str, status: str, amount: Optional[float]) -> str:
    """One trade per line, proportional font, so it never needs horizontal room:
    🟢 BANKINDIA 125CE · T1 10:42 · +₹13,847"""
    return (f"{tone(result)} <b>{esc(short_contract(contract))}</b> · {esc(status)}"
            f" · <code>{rupees(amount, 0, signed=True)}</code>")
