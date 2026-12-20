"""tg_ui.py — one look for every Telegram message, and one reliable way to send it.

Design: "price ladder" (chosen by the user 20-Dec-2026), mobile first, Telegram HTML:
  * Header: icon + BOLD UPPERCASE title, then a 📅 line with date and context, then a ━ rule.
  * Trades: numbered with keycaps (1️⃣ 2️⃣), levels stacked as the price moves:
        🏁 T2 (top) · 🎯 T1 · 🔵 BUY · 🛑 SL (bottom), each with % from entry.
  * Size / capital / risk on one 💼 line; reasons as 💡 / 📰 / 🏦 lines.
  * Stats as "▫️ label  value" lines; real multi-column tables stay monospaced in <pre>.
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
RULE = "━" * 18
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
_DATEISH = re.compile(r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b|\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}")
KEYCAPS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def header(icon: str, title: str, subtitle: str = "") -> str:
    """Icon + bold uppercase title; the subtitle goes on a 📅 line when it carries a date or time."""
    out = f"{icon} <b>{esc(title.upper())}</b>"
    if subtitle:
        out += f"\n{'📅' if _DATEISH.search(subtitle) else '▸'} {esc(subtitle)}"
    return out


def keycap(i: int) -> str:
    return KEYCAPS[i - 1] if 1 <= i <= len(KEYCAPS) else f"{i}."


def score_bar(score, width: int = 10) -> str:
    """<code>▰▰▰▰▰▰▰▰▰▱</code> 92/100"""
    try:
        v = float(score)
    except (TypeError, ValueError):
        return ""
    n = max(0, min(width, round(v / 100 * width)))
    return f"<code>{'▰' * n}{'▱' * (width - n)}</code> {v:.0f}/100"


def ladder(entry: float, sl: Optional[float], targets: Sequence[tuple], *, buy_label: str = "BUY",
           show_r: bool = False, no_stop_text: str = "no stop · hold") -> str:
    """Price ladder: targets on top (highest first), the buy in the middle, the stop at the bottom.
    targets: [(label, price), ...]; zero/None prices are skipped."""
    def p(x):
        return f"{(x - entry) / entry * 100:+.0f}%" if entry else ""
    risk = (entry - sl) if (sl is not None and entry > sl) else None
    tg = sorted([(lbl, float(px)) for lbl, px in targets if px], key=lambda t: -t[1])
    lines = []
    for k, (lbl, px) in enumerate(tg):
        r = f" · {(px - entry) / risk:.1f}R" if (show_r and risk) else ""
        lines.append(f"{'🏁' if k == 0 and len(tg) > 1 else '🎯'} <b>₹{px:,.2f}</b>  {esc(lbl)}  <i>{p(px)}{r}</i>")
    lines.append(f"🔵 <b>₹{entry:,.2f}</b>  {esc(buy_label)}")
    lines.append(f"🛑 {esc(no_stop_text)}" if sl is None else f"🛑 <b>₹{sl:,.2f}</b>  SL  <i>{p(sl)}</i>")
    return "\n".join(lines)


def money_line(parts: Iterable[tuple]) -> str:
    """💼 3 lots × 350 · ₹29,610 · risk ₹4,442"""
    bits = [f"{k} {v}".strip() if k else str(v) for k, v in parts if v not in (None, "")]
    return "💼 " + " · ".join(esc(b) for b in bits)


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
    """Key/value lines: ▫️ Net P&L  <b>+₹1,234</b>"""
    return "\n".join(f"▫️ {esc(k)}  <b>{esc(v)}</b>" for k, v in pairs if k is not None)


LINE_ICONS = {"why": "💡", "news": "📰", "fii/dii": "🏦", "outlook": "🔭", "plan": "🧭", "note": "📝"}


def line(label: str, value: str) -> str:
    icon = LINE_ICONS.get(str(label).strip().lower())
    return f"{icon} {value}" if icon else f"<b>{esc(label)}</b> {value}"


def note(text: str) -> str:
    return f"<i>{esc(text)}</i>"


def footer(*parts: str) -> str:
    stamp = now_ist().strftime("%d %b %H:%M IST")
    bits = [p for p in parts if p] + [stamp]
    return f"<i>{esc(' · '.join(bits))}</i>"


def join(*blocks: Optional[str]) -> str:
    return "\n".join(b for b in blocks if b)


def levels_table(entry: float, sl: Optional[float], t1: float, t2: Optional[float] = None) -> str:
    """Entry / Stop / Targets as a price ladder (kept under its old name for callers). sl=None: no stop."""
    return ladder(entry, sl, [("T1", t1), ("T2", t2)])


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
                t2: Optional[float], sizing: Sequence[tuple], extra: Sequence[str] = (), score=None) -> str:
    """Standard trade card: keycap + title + dot, score bar, price ladder, 💼 money line, extras.
    A title starting "3 · " gets the 3️⃣ keycap."""
    m = re.match(r"^(\d+)\s*·\s*(.*)$", str(title))
    head = f"{keycap(int(m.group(1)))} <b>{esc(m.group(2))}</b>" if m else f"<b>{esc(title)}</b>"
    if score is None:
        sm = next((re.search(r"score\s+(\d+)", str(f)) for f in facts if re.search(r"score\s+(\d+)", str(f))), None)
        score = sm.group(1) if sm else None
        facts = [f for f in facts if not re.fullmatch(r"\s*score\s+\d+\s*", str(f))]
    return join(f"{head}  {dot}",
                score_bar(score) if score is not None else "",
                note(" · ".join(str(f) for f in facts if f)) if facts else "",
                levels_table(entry, sl, t1, t2),
                money_line(sizing) if sizing else "",
                *extra)


def banner(text: str) -> str:
    """Loud one-line warning (synthetic data, failures)."""
    return f"⚠️ <b>{esc(text)}</b>"


def scan_message(head: str, cards: Sequence[str], closing: Sequence[str] = ()) -> str:
    """Header, ━ rule, cards separated by a blank line, ━ rule, closing notes, footer."""
    # Cards are separated by a blank line so split_message() can cut between cards, never inside a <pre>.
    return join(head, RULE, "\n\n".join(cards), RULE, *closing)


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
