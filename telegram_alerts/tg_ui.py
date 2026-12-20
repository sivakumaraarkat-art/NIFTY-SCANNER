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


def indian(v: float, decimals: int = 0) -> str:
    """Indian digit grouping: 1234567.5 -> '12,34,567.50' (decimals=2)."""
    whole, _, frac = f"{abs(v):.{decimals}f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join([head] + groups + [tail]) if head else ",".join(groups + [tail])
    return whole + (f".{frac}" if frac else "")


def rupees(v: Optional[float], decimals: int = 2, signed: bool = False) -> str:
    if v is None:
        return "—"
    sign = ("+" if v > 0 else "-" if v < 0 else "") if signed else ("-" if v < 0 else "")
    return f"{sign}₹{indian(v, decimals)}"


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


def levels_table(entry: float, sl: Optional[float], t1: float, t2: Optional[float] = None) -> str:
    """Entry / Stop / Targets with % from entry, the core of every trade card. sl=None: no stop."""
    def p(x):
        return f"{(x - entry) / entry * 100:+.1f}%" if entry else ""
    rows = [("Entry", f"₹{entry:,.2f}", ""),
            ("Stop", "none", "hold") if sl is None else ("Stop", f"₹{sl:,.2f}", p(sl)),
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
    return ("+" if v > 0 else "-" if v < 0 else "") + indian(v, decimals)


def trade_line(result: Optional[float], contract: str, status: str, amount: Optional[float]) -> str:
    """One trade per line, proportional font, so it never needs horizontal room:
    🟢 BANKINDIA 125CE · T1 10:42 · +₹13,847"""
    return (f"{tone(result)} <b>{esc(short_contract(contract))}</b> · {esc(status)}"
            f" · <code>{rupees(amount, 0, signed=True)}</code>")


def option_card(title: str, dot: str, facts: Sequence[str], entry: float, sl: Optional[float], t1: float,
                t2: Optional[float], sizing: Sequence[tuple], extra: Sequence[str] = ()) -> str:
    """Standard trade card used by every option alert."""
    return join(f"{dot} <b>{esc(title)}</b>",
                note(" · ".join(str(f) for f in facts if f)) if facts else "",
                levels_table(entry, sl, t1, t2),
                kv(sizing) if sizing else "",
                *extra)


def banner(text: str) -> str:
    """Loud one-line warning (synthetic data, failures)."""
    return f"⚠️ <b>{esc(text)}</b>"


def scan_message(head: str, cards: Sequence[str], closing: Sequence[str] = ()) -> str:
    """Header, cards separated by thin rules, closing notes, footer."""
    # Cards are separated by a blank line so split_message() can cut between cards, never inside a <pre>.
    return join(head, RULE, f"\n\n{THIN}\n".join(cards), RULE, *closing)


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200d]+")


def plain(text) -> str:
    """Drop emoji and tidy spaces: for reasons/tags shown inside a calm card."""
    return re.sub(r"\s{2,}", " ", _EMOJI.sub("", str(text)).replace("_", " ")).strip(" •-")


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def send_document(token: Optional[str], chat_id, path, caption: str = "", *, retries: int = 3) -> bool:
    """Upload a file (Excel/PDF report). Same retry and redaction rules as send()."""
    import os
    if not token or not chat_id:
        print("⚠️ Telegram credentials missing; document not sent.")
        return False
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    for attempt in range(retries):
        try:
            with open(path, "rb") as fh:
                r = requests.post(url, data={"chat_id": chat_id, "caption": caption[:1000], "parse_mode": "HTML"},
                                  files={"document": (os.path.basename(str(path)), fh)}, timeout=60)
            if r.status_code == 200 and r.json().get("ok"):
                return True
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(3 * (attempt + 1))
                continue
            print(f"⚠️ Telegram rejected document ({r.status_code}): {_redact(r.text[:160])}")
            return False
        except (requests.RequestException, OSError) as exc:
            print(f"⚠️ Telegram document attempt {attempt + 1}/{retries} failed: {type(exc).__name__}")
            time.sleep(3 * (attempt + 1))
    return False
