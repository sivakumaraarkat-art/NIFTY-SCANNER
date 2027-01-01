"""
telegram_gui.py
Standalone Telegram presentation/notification layer for Stage 10 paper trading.
Price-ladder design (20-Dec-2026, same look as STOCK_SWING alerts): bold uppercase title + 📅 line,
━ rules, prices stacked target → buy → stop, "▫️ label value" stats.
"""

import json
import os
import queue
import threading
import time
from datetime import datetime
from html import escape as html_escape
from pathlib import Path
from typing import Any, Optional

try:
    import requests
except ImportError:
    requests = None

DIVIDER = "━" * 18
RULE = DIVIDER
KEYCAPS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def _join(*parts) -> str:
    return "\n".join(p for p in parts if p)


def _hdr(icon: str, title: str, sub: str = "") -> str:
    """Icon + BOLD UPPERCASE title, then a 📅 line (price-ladder design)."""
    out = f"{icon} <b>{html_escape(title.upper())}</b>"
    return out + (f"\n📅 {html_escape(sub)}" if sub else "")


def _kv(label: str, value: Any) -> str:
    return f"▫️ {html_escape(str(label))}  <b>{html_escape(str(value))}</b>"


def _strike(value: Any) -> str:
    try:
        return f"{int(float(value)):,}"
    except (TypeError, ValueError):
        return str(value)


def _pts(price: Any, entry: Any) -> str:
    try:
        return f"{float(price) - float(entry):+.2f} pts"
    except (TypeError, ValueError):
        return ""


def _ratio(value: Any) -> str:
    """Volume ratio with two decimals, e.g. 1.90x."""
    try:
        return f"{float(str(value).strip().rstrip('xX')):.2f}x"
    except ValueError:
        return "N/A"


def _ladder_rows(rows, entry) -> str:
    """rows: [(icon, price, label)], shown highest price first; points from entry in italics."""
    good = []
    for icon, price, label in rows:
        try:
            good.append((icon, float(price), label))
        except (TypeError, ValueError):
            continue
    good.sort(key=lambda r: -r[1])
    out = []
    for icon, price, label in good:
        diff = "" if label == "BUY" else f"  <i>{_pts(price, entry)}</i>"
        out.append(f"{icon} <b>₹{price:,.2f}</b>  {html_escape(label)}{diff}")
    return "\n".join(out)


def _levels(rows) -> str:
    """[(icon, value, label)] sorted highest first; non-numbers keep their place at the end."""
    num, other = [], []
    for icon, value, label in rows:
        try:
            num.append((float(str(value).replace(",", "")), icon, value, label))
        except (TypeError, ValueError):
            other.append((icon, value, label))
    num.sort(key=lambda r: -r[0])
    return "\n".join([f"{i} <b>{html_escape(str(v))}</b>  {l}" for _, i, v, l in num] +
                     [f"{i} <b>{html_escape(str(v))}</b>  {l}" for i, v, l in other])


def _ladder(entry, targets, sl, buy_label="BUY") -> str:
    rows = [("🎯", px, lbl) for lbl, px in targets] + [("🔵", entry, buy_label), ("🛑", sl, "SL")]
    return _ladder_rows(rows, entry)


def tg_code(value: Any) -> str:
    if value is None or value == "":
        return "N/A"
    return f"<code>{html_escape(str(value))}</code>"


def tg_money(value: Any) -> str:
    if value is None or value == "":
        return "N/A"
    try:
        return f"₹{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def tg_money_signed(value: Any) -> str:
    if value is None or value == "":
        return "N/A"
    try:
        val = float(value)
        sign = "+" if val > 0 else ""
        return f"{sign}₹{val:,.2f}" if val >= 0 else f"-₹{abs(val):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def tg_points(value: Any, signed: bool = False) -> str:
    if value is None or value == "":
        return "N/A"
    try:
        number = float(value)
        return f"{number:+.2f}" if signed else f"{number:.2f}"
    except (TypeError, ValueError):
        return str(value)


def tg_index(value: Any) -> str:
    if value is None or value == "":
        return "N/A"
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def tg_duration(seconds: Any) -> str:
    if seconds is None or seconds == "":
        return "N/A"
    try:
        total = int(seconds)
        minutes, secs = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours}h {minutes}m" if hours else f"{minutes}m {secs}s"
    except (TypeError, ValueError):
        return str(seconds)


def format_time_12h(value: Any) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, datetime):
        return value.strftime("%I:%M %p")
    text = str(value)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%H:%M:%S"):
        try:
            return datetime.strptime(text.split(".")[0], fmt.split(".")[0]).strftime("%I:%M %p")
        except ValueError:
            pass
    return text


def _load_credentials_from_file() -> dict:
    script_dir = Path(__file__).resolve().parent
    candidates = [
        script_dir / ".credentials.json",
        script_dir.parent / ".credentials.json",
        Path("/home/ubuntu/NiftyScanner/nifty_v14_7/.credentials.json"),
        Path("/home/ubuntu/NiftyScanner/.credentials.json"),
    ]
    for creds_path in candidates:
        if not creds_path.exists():
            continue
        try:
            with creds_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {"zerodha": {}, "telegram": {}}
        except Exception:
            continue
    return {"zerodha": {}, "telegram": {}}


def _normalize_chat_ids(raw_chat_id: Any) -> list:
    if raw_chat_id is None:
        return []
    if isinstance(raw_chat_id, (list, tuple, set)):
        result = []
        for item in raw_chat_id:
            if item is not None and str(item).strip():
                result.append(str(item).strip())
        return list(dict.fromkeys(result))
    if isinstance(raw_chat_id, str):
        parts = [p.strip() for p in raw_chat_id.replace(";", ",").replace("\n", ",").split(",") if p.strip()]
        return list(dict.fromkeys(parts))
    return [str(raw_chat_id).strip()]


class TelegramGUI:
    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[Any] = None,
        enabled: bool = True,
    ):
        if bot_token is None:
            bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        if chat_id is None:
            chat_id = os.getenv("TELEGRAM_CHAT_IDS") or os.getenv("TELEGRAM_CHAT_ID")

        if bot_token is None or chat_id is None:
            creds = _load_credentials_from_file()
            telegram = creds.get("telegram", {}) if isinstance(creds, dict) else {}
            bot_token = bot_token or telegram.get("bot_token")
            chat_id = chat_id or telegram.get("chat_ids") or telegram.get("chat_id")

        self.bot_token = bot_token
        self.chat_ids = _normalize_chat_ids(chat_id)
        self.chat_id = self.chat_ids[0] if self.chat_ids else None
        self.enabled = enabled
        self._message_queue = queue.Queue()
        self._worker = None
        self._worker_lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.bot_token and self.chat_ids and requests is not None)

    def send(self, message: str, max_age_seconds: Optional[float] = None) -> bool:
        """Queue a Telegram message without blocking the trading engine."""
        if not self.enabled:
            return False
        if not self.bot_token or not self.chat_ids:
            print("[TELEGRAM] Bot token/chat ID not configured")
            return False
        if requests is None:
            print("[TELEGRAM] requests package is not installed")
            return False

        self._ensure_worker()
        if max_age_seconds is None:
            item = message
        else:
            item = (time.monotonic(), max(0.0, float(max_age_seconds)), message)
        self._message_queue.put_nowait(item)
        return True

    def send_sync(self, message: str) -> bool:
        """Deliver immediately for explicit connectivity checks only."""
        if not self.enabled:
            return False
        if not self.bot_token or not self.chat_ids:
            print("[TELEGRAM] Bot token/chat ID not configured")
            return False
        if requests is None:
            print("[TELEGRAM] requests package is not installed")
            return False
        return self._send_now(message)

    def _ensure_worker(self):
        if self._worker is not None and self._worker.is_alive():
            return
        with self._worker_lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="telegram-delivery",
                daemon=True,
            )
            self._worker.start()

    def _worker_loop(self):
        while True:
            item = self._message_queue.get()
            try:
                if isinstance(item, tuple) and len(item) == 3:
                    queued_at, max_age_seconds, message = item
                    if time.monotonic() - queued_at > max_age_seconds:
                        print("[TELEGRAM] Dropping stale time-sensitive alert")
                        continue
                else:
                    message = item
                self._send_now(message)
            finally:
                self._message_queue.task_done()

    def wait_until_idle(self, timeout: float = 15.0) -> bool:
        """Wait for queued messages to finish; intended for shutdown and tests."""
        deadline = time.monotonic() + max(0.0, timeout)
        while self._message_queue.unfinished_tasks:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return True

    def _send_now(self, message: str) -> bool:
        """Deliver message to all configured chat IDs with retry for transient failures."""
        if not self.bot_token or not self.chat_ids:
            print("[TELEGRAM] Bot token/chat IDs not configured")
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        max_attempts = 3
        backoff_seconds = (1.0, 2.0)
        transient_statuses = {408, 425, 429, 500, 502, 503, 504}
        any_success = False

        for cid in self.chat_ids:
            payload = {
                "chat_id": cid,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            for attempt in range(1, max_attempts + 1):
                try:
                    response = requests.post(url, json=payload, timeout=10)
                    if response.status_code in transient_statuses:
                        if attempt < max_attempts:
                            time.sleep(backoff_seconds[attempt - 1])
                            continue
                        response.raise_for_status()

                    response.raise_for_status()
                    result = response.json()
                    if isinstance(result, dict) and result.get("ok") is False:
                        print(f"[TELEGRAM] API rejected message for {cid}: {result}")
                        break
                    any_success = True
                    break
                except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
                    if attempt < max_attempts:
                        time.sleep(backoff_seconds[attempt - 1])
                        continue
                    print(f"[TELEGRAM] send to {cid} failed after retries: {exc}")
                except Exception as exc:
                    print(f"[TELEGRAM] send to {cid} failed: {exc}")
                    break

        return any_success

    # ── Price-ladder design (shared look with STOCK_SWING tg_ui, 20-Dec-2026) ──────────────
    def startup(self, symbol, sl_points, target_points, lot_size,
                entry_cutoff="15:20 IST", force_exit="15:25 IST", dynamic_sl_enabled=False):
        try:
            target_display = f"{float(target_points):.0f} pts"
        except (TypeError, ValueError):
            target_display = f"{target_points} pts"
        message = _join(
            _hdr("🚀", "V16 engine ready", f"{datetime.now().strftime('%a %d %b · %H:%M')} · paper trading"),
            RULE,
            _kv("Symbol", symbol), _kv("Stop", f"{sl_points} pts"), _kv("Target", target_display),
            _kv("Qty", lot_size), _kv("Last entry", entry_cutoff), _kv("Square-off", force_exit),
            RULE,
            "<i>Watching NIFTY option signals.</i>",
        )
        return self.send(message)

    def paper_entry(self, data: dict):
        option_type = str(data.get("option_type", "CE")).upper()
        dot = "🟢" if option_type == "CE" else "🔴" if option_type == "PE" else "⚪"
        entry, target, sl = data.get("entry_price"), data.get("target"), data.get("stop_loss")
        pcr = data.get("pcr")
        pcr_text = f"{float(pcr):.2f}" if pcr is not None else "N/A"
        context = " · ".join(x for x in (
            f"bias {data.get('bias', 'N/A')}",
            f"volume {data.get('volume', 'N/A')} ({_ratio(data.get('volume_ratio'))})",
            f"PCR {pcr_text}",
            f"{data.get('quality', 'N/A')} / {data.get('confidence', 'N/A')}",
        ))
        message = _join(
            _hdr(dot, ("Scalp trade" if str(data.get("entry_mode", "NORMAL")).upper() == "SCALP" else "New trade")
                 + f" · NIFTY {_strike(data.get('strike'))} {option_type}",
                 f"{format_time_12h(data.get('entry_time'))} · expiry {data.get('expiry', 'N/A')} · #{data.get('trade_id', 'N/A')}"),
            RULE,
            _ladder(entry, [("Target", target)], sl, buy_label="BUY"),
            f"📍 Spot <b>{tg_index(data.get('nifty_ltp'))}</b> · 🧱 {tg_index(data.get('support'))} · 🚧 {tg_index(data.get('resistance'))}",
            f"<i>{html_escape(context)}</i>",
            f"💡 {html_escape(str(data.get('entry_reason', 'V14.9 confirmation')))}",
            RULE,
            f"<i>Paper trade · {html_escape(str(data.get('entry_mode', 'NORMAL')).upper())} entry · stop checked by polling</i>",
        )
        return self.send(message)

    def paper_rejection(self, data: dict):
        pcr = data.get("pcr")
        try:
            pcr_text = f"{float(pcr):.2f}"
        except (TypeError, ValueError):
            pcr_text = "N/A"
        message = _join(
            _hdr("🛡️", "Entry filtered", f"{format_time_12h(data.get('rejection_time'))}"),
            RULE,
            _kv("Reason", data.get("reason", "FILTERED")),
            f"<i>{html_escape(str(data.get('detail', '')))}</i>" if data.get("detail") else "",
            f"📍 Spot <b>{tg_index(data.get('nifty_ltp'))}</b> · bias {html_escape(str(data.get('bias', 'N/A')))} · "
            f"vol {_ratio(data.get('volume_ratio'))} · PCR {pcr_text}",
        )
        return self.send(message)

    def hero_zero_status(self, data: dict):
        message = _join(
            _hdr("🟡", "Hero-Zero monitor", f"{format_time_12h(data.get('time'))} · {data.get('status', 'ARMED')}"),
            RULE,
            _kv("Window", "2:00 PM – 3:15 PM"), _kv("Premium band", "₹5.00 – ₹25.00"),
        )
        return self.send(message)

    def trailing_sl_update(self, data: dict):
        old_sl = data.get("old_stop_loss")
        new_sl = data.get("new_stop_loss", data.get("stop_loss"))
        entry = data.get("entry_price")
        ltp = data.get("ltp", data.get("option_ltp"))
        locked = data.get("locked_points")
        reason = data.get("reason", "TRAILING_SL")
        icon, title = {"PROFIT_LOCK": ("🔒", "Profit lock on"),
                       "TRAILING_ACTIVATED": ("📈", "Trailing stop on")}.get(reason, ("🔒", "Stop raised"))
        rows = [("⚡", ltp, "LTP"), ("🛑", new_sl, "NEW SL"), ("🔵", entry, "BUY"), ("▫️", old_sl, "old SL")]
        message = _join(
            _hdr(icon, f"{title} · NIFTY {_strike(data.get('strike'))} {data.get('option_type', '')}",
                 f"{datetime.now().strftime('%H:%M')} · #{data.get('trade_id', 'N/A')}"),
            RULE,
            _ladder_rows(rows, entry),
            _kv("Stop above entry", f"+{float(locked):.2f} pts") if locked is not None else "",
            f"📍 Spot <b>{tg_index(data.get('nifty_ltp'))}</b>" if data.get("nifty_ltp") is not None else "",
            "<i>Protective stop; the exit price can differ.</i>",
        )
        return self.send(message)

    def target_reached(self, data: dict):
        entry, ltp, target, peak = data.get("entry_price"), data.get("ltp"), data.get("target"), data.get("peak")
        rows = [("🏔️", peak, "peak"), ("⚡", ltp, "LTP"), ("🎯", target, "Target"), ("🔵", entry, "BUY")]
        message = _join(
            _hdr("🎉", f"Target reached · NIFTY {_strike(data.get('strike'))} {data.get('option_type', '')}",
                 f"{datetime.now().strftime('%H:%M')} · #{data.get('trade_id', 'N/A')}"),
            RULE,
            _ladder_rows(rows, entry),
            _kv("Profit", f"+{tg_points(data.get('profit'))} pts"),
            f"<i>Running as {html_escape(str(data.get('mode', 'RUNNER')).lower())} with a trailing stop.</i>",
        )
        return self.send(message)

    def trade_exit(self, data: dict):
        reason = str(data.get("reason", "EXIT")).upper()
        if "TARGET" in reason:
            icon, title = "🎉", "Target hit"
        elif "STOP_LOSS" in reason or "EMERGENCY" in reason or reason == "V16_STOP":
            icon, title = "🛑", "Stop loss hit"
        elif "PROFIT_LOCK" in reason or "TRAILING" in reason:
            icon, title = "🔒", "Protective stop exit"
        elif "STAGNATION" in reason:
            icon, title = "⏱️", "Stagnation exit"
        elif "REVERSAL" in reason:
            icon, title = "🔄", "Reversal exit"
        elif "CUTOFF" in reason or "CLOSE" in reason:
            icon, title = "🔔", "15:25 square-off"
        else:
            icon, title = "📌", "Trade closed"
        entry, exit_price = data.get("entry_price"), data.get("exit_price")
        position = str(data.get("position", "LONG")).upper()
        point_pnl = None
        if entry is not None and exit_price is not None:
            point_pnl = float(exit_price) - float(entry) if position == "LONG" else float(entry) - float(exit_price)
        pnl_val = float(data.get("pnl") or 0.0)
        dot = "🟢" if pnl_val > 0 else "🔴" if pnl_val < 0 else "⚪"
        rows = [("🏁", exit_price, "EXIT"), ("🔵", entry, "BUY")]
        if data.get("target") is not None:
            rows.append(("🎯", data.get("target"), "planned target"))
        if data.get("stop_loss") is not None:
            rows.append(("🛑", data.get("stop_loss"), "planned SL"))
        strike = data.get("strike")
        name = f" · NIFTY {_strike(strike)} {data.get('option_type', '')}" if strike is not None else ""
        message = _join(
            _hdr(icon, f"{title}{name}",
                 f"{format_time_12h(data.get('exit_time'))} · held {tg_duration(data.get('duration_seconds'))}"
                 + (f" · #{data.get('trade_id')}" if data.get("trade_id") else "")),
            RULE,
            _ladder_rows(rows, entry),
            f"{dot} NET P&L: <b>{tg_money_signed(data.get('pnl'))}</b> · Points: <b>{tg_points(point_pnl, signed=True)} pts</b>",
            _kv("Charges", f"{tg_money(data.get('charges'))} · qty {data.get('quantity')}") if data.get("charges") else "",
            _kv("Cooldown", "none, ready" if pnl_val >= 0 else "15 min"),
            f"<i>Exit reason: {html_escape(reason)} · paper trade</i>",
        )
        return self.send(message)

    def pre_spike(self, data: dict):
        if os.getenv("ENABLE_PRE_SPIKE_ALERTS", "false").lower() not in ("true", "1", "yes"):
            return False
        direction = str(data.get("direction", "N/A")).upper()
        move_points = data.get("spike_points")
        try:
            move_points = float(move_points)
            move_points = -abs(move_points) if direction == "DOWN" else abs(move_points) if direction == "UP" else move_points
        except (TypeError, ValueError):
            pass
        watch = data.get("watch_type") or ("CE" if direction == "UP" else "PE")
        pcr = data.get("pcr")
        pcr_text = f"{float(pcr):.2f}" if pcr is not None else "N/A"
        message = _join(
            _hdr("⚡", f"NIFTY pre-spike · {direction}", f"{datetime.now().strftime('%H:%M')} · watch NIFTY {watch}"),
            RULE,
            _kv("Move", data.get("nifty_move", "N/A")), _kv("Spike", f"{tg_points(move_points, signed=True)} pts"),
            f"<i>bias {html_escape(str(data.get('bias', 'N/A')))} · volume {html_escape(str(data.get('volume', 'N/A')))} · PCR {pcr_text}</i>",
            "⚠️ <i>Watch only: waiting for a breakout.</i>",
        )
        return self.send(message, max_age_seconds=3.0)

    def spike(self, data: dict):
        if os.getenv("ENABLE_SPIKE_ALERTS", "false").lower() not in ("true", "1", "yes"):
            return False
        pcr = data.get("pcr")
        pcr_text = f"{float(pcr):.2f}" if pcr is not None else "N/A"
        message = _join(
            _hdr("🚨", f"NIFTY spike · {data.get('direction', 'N/A')}", datetime.now().strftime("%H:%M")),
            RULE,
            _kv("Move", data.get("nifty_move", "N/A")), _kv("Spike", f"{tg_points(data.get('spike_points'), signed=True)} pts"),
            _kv("ATM", data.get("strike", "N/A")),
            f"<i>bias {html_escape(str(data.get('bias', 'N/A')))} · PCR {pcr_text} · information only, no order</i>",
        )
        return self.send(message)

    def breakout_watch(self, data: dict):
        direction = str(data.get("direction", "N/A")).upper()
        label = "breakout watch" if direction == "UP" else "breakdown watch"
        pcr = data.get("pcr")
        pcr_text = f"{float(pcr):.2f}" if pcr is not None else "N/A"
        message = _join(
            _hdr("⏳", f"NIFTY {label} {'🚀' if direction == 'UP' else '🔻'}", datetime.now().strftime("%a %d %b · %H:%M")),
            RULE,
            _levels([("🚧", data.get("resistance", "N/A"), "resistance"), ("📍", data.get("nifty_move", "N/A"), "NIFTY"),
                     ("🧱", data.get("support", "N/A"), "support")]),
            _kv("Move", f"{tg_points(data.get('spike_points'), signed=True)} pts · range {tg_points(data.get('range_points'))} pts"),
            f"<i>bias {html_escape(str(data.get('bias', 'N/A')))} · PCR {pcr_text} · wait for confirmation</i>",
        )
        return self.send(message)

    def breakout_confirmed(self, data: dict):
        direction = str(data.get("direction", "N/A")).upper()
        label = "breakout confirmed" if direction == "UP" else "breakdown confirmed"
        pcr = data.get("pcr")
        pcr_text = f"{float(pcr):.2f}" if pcr is not None else "N/A"
        message = _join(
            _hdr("🚀" if direction == "UP" else "🔻", f"NIFTY {label}", datetime.now().strftime("%a %d %b · %H:%M")),
            RULE,
            _levels([("🚧", data.get("resistance", "N/A"), "resistance"), ("📍", data.get("nifty", "N/A"), "spot"),
                     ("🧱", data.get("support", "N/A"), "support")]),
            f"<i>bias {html_escape(str(data.get('bias', 'N/A')))} · volume {html_escape(str(data.get('volume', 'N/A')))} · "
            f"PCR {pcr_text} · {html_escape(str(data.get('quality', 'N/A')))}</i>",
            f"🎯 {'CE' if direction == 'UP' else 'PE'} candidates allowed",
        )
        return self.send(message)

    def session_summary(self, data: dict):
        return self.send(_build_eod_text(data))

    def market_status(self, data: dict):
        message = _join(
            _hdr("🌙", str(data.get("greeting", "Market status")).strip("🌙 "), str(data.get("time", ""))),
            RULE, _kv("Status", data.get("status", "MARKET CLOSED")),
            f"<i>{html_escape(str(data.get('description', 'Market is closed.')))} Monitor is standing by.</i>",
        )
        return self.send(message)

    def market_opened(self, data: dict):
        message = _join(
            _hdr("🟢", "Market open", f"{datetime.now().strftime('%a %d %b')} · {data.get('time', 'N/A')}"),
            RULE, _kv("Symbol", data.get("symbol", "NIFTY")), _kv("Mode", "paper trading"),
            "<i>Analysing market signals…</i>",
        )
        return self.send(message)

    def market_out_of_hours(self, data: dict):
        message = _join(
            _hdr("⏹️", "Market closed", f"{data.get('day', 'N/A')} · {data.get('time', 'N/A')}"),
            RULE, _kv("Symbol", data.get("symbol", "NIFTY")),
            "<i>System running. Opens 09:15 IST, Mon–Fri.</i>",
        )
        return self.send(message)

    def market_closed(self, data: dict):
        payload = dict(data)
        active_position = payload.get("active_position")
        if "position_open" not in payload:
            payload["position_open"] = bool(active_position and "OPEN" in str(active_position).upper())
        payload["market_closed"] = True
        return self.session_summary(payload)

    def stopped(self, data: dict):
        return self.session_summary(data)


def _build_eod_text(data: dict) -> str:
    trades = data.get("trades") or []
    values = []
    for trade in trades:
        try:
            values.append(float(trade.get("pnl") or 0.0))
        except (TypeError, ValueError):
            pass

    total = len(trades) if trades else int(data.get("total_trades", data.get("closed_trades", 0)) or 0)
    winners = sum(1 for value in values if value > 0) if trades else int(data.get("winners", 0) or 0)
    losers = sum(1 for value in values if value < 0) if trades else int(data.get("losers", 0) or 0)
    gross_profit = sum(value for value in values if value > 0) if trades else float(data.get("gross_profit", 0) or 0)
    gross_loss = sum(value for value in values if value < 0) if trades else -abs(float(data.get("gross_loss", 0) or 0))
    closed = sum(values) if trades else float(data.get("closed_pnl", data.get("daily_pnl", 0)) or 0)
    open_pnl = float(data.get("open_pnl", 0) or 0)
    net = closed + open_pnl
    win_rate = (winners / total * 100.0) if total else 0.0

    def clean(value, default="N/A"):
        text = str(value or "").strip()
        return text if text else default

    def short_time(value):
        text = clean(value, "")
        if not text:
            return "N/A"
        if isinstance(value, datetime):
            return value.strftime("%H:%M")
        for parser in (
            lambda raw: datetime.fromisoformat(raw.replace("Z", "+00:00")),
            lambda raw: datetime.strptime(raw, "%Y-%m-%d %H:%M:%S"),
            lambda raw: datetime.strptime(raw, "%I:%M:%S %p"),
            lambda raw: datetime.strptime(raw, "%H:%M:%S"),
        ):
            try:
                return parser(text).strftime("%H:%M")
            except (TypeError, ValueError):
                continue
        if " " in text:
            text = text.split(" ", 1)[1]
        return text[:5] if len(text) >= 5 else text

    net_dot = "🟢" if net > 0 else "🔴" if net < 0 else "⚪"
    lines = [
        _hdr("🏆", "V16 day summary", f"{data.get('trade_date', datetime.now().strftime('%Y-%m-%d'))} · closed"),
        RULE,
        f"{net_dot} NET P&L: <b>{tg_money_signed(net)}</b>",
        _kv("Trades", f"{total} · {winners}W / {losers}L · win {win_rate:.0f}%"),
        _kv("Gross +:", tg_money_signed(gross_profit)),
        _kv("Gross -:", tg_money_signed(gross_loss)),
        _kv("Closed:", tg_money_signed(closed)) + (f"  · open {tg_money_signed(open_pnl)}" if open_pnl else ""),
    ]
    if trades:
        lines.append("")
        for index, trade in enumerate(trades, 1):
            option_type = clean(trade.get("option_type"), "N/A").upper()
            pnl_value = float(trade.get("pnl") or 0.0)
            dot = "🟢" if pnl_value > 0 else "🔴" if pnl_value < 0 else "⚪"
            key = KEYCAPS[index - 1] if index <= len(KEYCAPS) else f"{index}."
            reason = clean(trade.get("exit_reason"), "")
            lines.append(f"{key} {dot} <b>{_strike(clean(trade.get('strike')))} {option_type}</b> · "
                         f"{short_time(trade.get('entry_time'))}"
                         + (f" · {html_escape(reason.lower())}" if reason else "")
                         + f" · <code>{tg_money_signed(pnl_value)}</code>")
    best = max(values) if values else 0.0
    worst = min(values) if values else 0.0
    average = (closed / total) if total else 0.0
    lines += ["", _kv("Best / worst", f"{tg_money_signed(best)} / {tg_money_signed(worst)}"),
              _kv("Average", tg_money_signed(average)), RULE, "<i>Paper trading · standing by for the next session.</i>"]
    return "\n".join(lines)


_default_gui = TelegramGUI()


def get_telegram_gui() -> TelegramGUI:
    return _default_gui
