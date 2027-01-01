"""Expiry afternoons, 12:00 to 15:15: a Telegram alert when the index makes a big, fast move. ALERT ONLY.

There is no order code here. Runs on NIFTY and SENSEX expiry days and looks at every finished minute:
  alert    the index moved 0.45% or more in 10 minutes. The option is the strike nearest the index, on the side of the
           move (CE up, PE down), with a premium of Rs8 to Rs15. At most 2 alerts a day for each index, 30 minutes apart.
  follow   one more message when that option doubles, falls to half, or is still open at 15:20.
Real 1-minute option prices, 2x target and 50% stop, after costs: 52 alerts in 5 years. SENSEX 27 since Aug-2023, 44% made
money, Rs1.41 won per Rs1 lost; NIFTY 25 since Dec-2021, 64%, 2.98. The limit was 0.35% until 31-Dec-2026 (1.20 for both
together). 0.45% is partly a lucky number: 0.40% gave 1.24 and 0.50% gave 1.44, so it is NOT a proven edge. Volume is shown but is no filter: it usually peaks after the price.

    python src/scanners/hero_zero_big_move_watch.py                        # watch until 15:24 (cron restarts it if it stops)
    python src/scanners/hero_zero_big_move_watch.py --dry-run              # one look now: print only
    python src/scanners/hero_zero_big_move_watch.py --replay 2026-12-31    # a past day minute by minute: print only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_alerts import tg_ui as ui  # noqa: E402

MOVE_PCT = 0.45
LOOKBACK = 10                  # minutes
MIN_PREM, MAX_PREM = 8.0, 15.0
MAX_ALERTS = 2                 # a day, for each index
GAP_MINUTES = 30
START, LAST_SIGNAL, CLOSE_AT, STOP_AT = "12:00", "15:15", "15:20", "15:24"
MAX_SPREAD = 0.15              # an ask more than 15% above the last price is not a price to buy at
ERRORS_BEFORE_WARNING = 5
INDEXES = {"NIFTY": {"exchange": "NFO", "token": 256265, "reach": 600},
           "SENSEX": {"exchange": "BFO", "token": 265, "reach": 1500}}


def hm(t: datetime) -> str:
    return t.strftime("%H:%M")


def move_pct(closes: dict[str, float], minute: datetime) -> Optional[float]:
    """Index move over the 10 minutes that ended with this minute's close; None when a price is missing."""
    now, then = closes.get(hm(minute)), closes.get(hm(minute - timedelta(minutes=LOOKBACK)))
    return (now / then - 1) * 100 if now and then else None


def signal(closes: dict[str, float], minute: datetime, alerts: list[dict]) -> Optional[tuple[str, float]]:
    """('CE' or 'PE', move) when a new alert is due at this minute."""
    if not START <= hm(minute) <= LAST_SIGNAL or len(alerts) >= MAX_ALERTS:
        return None
    if alerts and minute - datetime.fromisoformat(alerts[-1]["minute"]) < timedelta(minutes=GAP_MINUTES):
        return None
    m = move_pct(closes, minute)
    return None if m is None or abs(m) < MOVE_PCT else ("CE" if m > 0 else "PE", m)


def pick(prices: list[dict], spot: float) -> Optional[dict]:
    """The strike nearest the index with a premium of Rs8 to Rs15 that is really trading."""
    fit = [p for p in prices if MIN_PREM <= p["ltp"] <= MAX_PREM and p["volume"] > 0]
    return min(fit, key=lambda p: abs(p["strike"] - spot)) if fit else None


def volume_x(volumes: list[float]) -> Optional[float]:
    """Average volume of the last 5 minutes against the 30 minutes before them."""
    before = volumes[-35:-5]
    return (sum(volumes[-5:]) / 5) / (sum(before) / len(before)) if len(before) >= 10 and sum(before) > 0 else None


def outcome(alert: dict, candles: list[dict], now: datetime) -> Optional[dict]:
    """How the alert ended, or None while it is open. Stop first when one minute touched both levels."""
    # The alert goes out a few seconds into the next minute, so counting starts with the minute after that one.
    first = datetime.fromisoformat(alert["minute"]) + timedelta(minutes=2)
    last = None
    for c in candles:
        if c["time"] < first or hm(c["time"]) >= CLOSE_AT:
            continue
        last = c
        if c["low"] <= alert["stop"]:
            return {"result": "stop", "time": hm(c["time"]), "price": alert["stop"]}
        if c["high"] >= alert["target"]:
            return {"result": "doubled", "time": hm(c["time"]), "price": alert["target"]}
    if hm(now) >= CLOSE_AT:
        return {"result": "time", "time": CLOSE_AT, "price": last["close"] if last else None}
    return None


# ── messages ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def alert_text(a: dict) -> str:
    up = a["side"] == "CE"
    vol = f"\n📊 Volume: {a['volume_x']:.1f}x the last half hour" if a.get("volume_x") else ""
    return ui.join(
        ui.header("⚡", f"{a['index']} big move · alert only", a["sent_at"]),
        f"{'🟢 ▲' if up else '🔴 ▼'} <b>{a['index']} {ui.indian(a['spot'])}</b>, {ui.pct(a['move'], 2)} in {LOOKBACK} minutes",
        f"\n🎫 <b>{a['index']} {a['strike']:.0f} {a['side']}</b>",
        ui.ladder(a["entry"], a["stop"], [("Sell", a["target"])]),
        f"💼 1 lot = {a['lot']} qty = {ui.rupees(a['entry'] * a['lot'], 0)}{vol}",
        "\n" + ui.note("No order was placed. In the 5-year test about half of these made money (52 alerts). Not proven yet: paper trade first."))


def result_text(a: dict) -> str:
    r = a["outcome"]
    head = {"doubled": ("🎯", "doubled: take the profit"), "stop": ("🛑", "stop hit: get out"),
            "time": ("⏰", "15:20: close it now")}[r["result"]]
    price = "no trade price" if r["price"] is None else (
        f"{ui.rupees(a['entry'])} → {ui.rupees(r['price'])} · 1 lot {ui.rupees((r['price'] - a['entry']) * a['lot'], 0, signed=True)} before charges")
    return ui.join(ui.header(head[0], f"{a['index']} {a['strike']:.0f} {a['side']} {head[1]}", r["time"]),
                   price, ui.note("Alert only. This is a paper result, not a real trade."))


def quiet_text(index: str, biggest: Optional[float], when: str) -> str:
    seen = "" if biggest is None else f" The biggest move was {ui.pct(biggest, 2)}."
    return ui.join(ui.header("😴", f"{index} expiry: no big-move alert", when),
                   f"An alert needs a {MOVE_PCT}% index move in {LOOKBACK} minutes and a ₹{MIN_PREM:.0f}-{MAX_PREM:.0f} option. "
                   f"That did not happen from 12:00 to 15:15.{seen}")


# ── prices ────────────────────────────────────────────────────────────────────────────────────────────────────────────
class Feed:
    """Prices for one index on one expiry day. Reads only."""

    def __init__(self, kite: Any, index: str, day: date):
        self.kite, self.index, self.day, self.cfg = kite, index, day, INDEXES[index]
        self.options = [{"symbol": i["tradingsymbol"], "token": i["instrument_token"], "strike": float(i["strike"]),
                         "side": i["instrument_type"], "lot": int(i["lot_size"])}
                        for i in kite.instruments(self.cfg["exchange"])
                        if i["name"] == index and i["instrument_type"] in ("CE", "PE") and str(i["expiry"])[:10] == str(day)]

    def candles(self, token: int, start: str = "11:20") -> list[dict]:
        rows = self.kite.historical_data(token, f"{self.day} {start}:00", f"{self.day} 15:30:00", "minute")
        return [{**r, "time": r["date"].replace(tzinfo=None)} for r in rows]

    def closes(self) -> dict[str, float]:
        return {hm(c["time"]): c["close"] for c in self.candles(self.cfg["token"])}

    def near(self, side: str, spot: float) -> list[dict]:
        return [o for o in self.options if o["side"] == side and abs(o["strike"] - spot) <= self.cfg["reach"]]

    def prices(self, side: str, spot: float, minute: datetime) -> list[dict]:
        rows = self.near(side, spot)
        if not rows:
            return []
        quotes = self.kite.quote([f"{self.cfg['exchange']}:{o['symbol']}" for o in rows])
        out = []
        for o in rows:
            q = quotes.get(f"{self.cfg['exchange']}:{o['symbol']}") or {}
            ltp = float(q.get("last_price") or 0)
            sells = (q.get("depth") or {}).get("sell") or [{}]
            ask = float(sells[0].get("price") or 0)
            out.append({**o, "ltp": ltp, "volume": int(q.get("volume") or 0), "entry": ask if 0 < ask <= ltp * (1 + MAX_SPREAD) else ltp})
        return out


class ReplayFeed(Feed):
    """The same day again from candles: the price to buy at is the next minute's opening price."""

    def __init__(self, *a):
        super().__init__(*a)
        self.saved: dict[int, list[dict]] = {}

    def candles(self, token: int, start: str = "11:20") -> list[dict]:
        if token not in self.saved:
            time.sleep(0.36)               # Kite allows 3 candle requests a second
            self.saved[token] = super().candles(token, start)
        return self.saved[token]

    def prices(self, side: str, spot: float, minute: datetime) -> list[dict]:
        out = []
        for o in self.near(side, spot):
            by = {hm(c["time"]): c for c in self.candles(o["token"])}
            c, nxt = by.get(hm(minute)), by.get(hm(minute + timedelta(minutes=1)))
            if c and nxt:
                out.append({**o, "ltp": c["close"], "volume": c["volume"], "entry": nxt["open"]})
        return out


# ── one look ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def look(feed: Feed, state: dict, now: datetime, say, save) -> None:
    """Check one index once: follow open alerts, then look for a new one at the last finished minute."""
    index, alerts = feed.index, state["alerts"]
    minute = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
    for a in alerts:
        if not a.get("outcome"):
            done = outcome(a, [c for c in feed.candles(a["token"]) if c["time"] <= now], now)
            if done:
                a["outcome"] = done
                save()
                say(result_text(a))
    closes = {t: v for t, v in feed.closes().items() if t <= hm(minute)}
    due = signal(closes, minute, alerts)
    if due:
        side, move = due
        spot = closes[hm(minute)]
        best = pick(feed.prices(side, spot, minute), spot)
        if best is None:
            print(f"{hm(now)} {index} moved {move:+.2f}%, but no {side} at Rs{MIN_PREM:.0f}-{MAX_PREM:.0f}.")
        else:
            entry = round(best["entry"], 2)
            volumes = [c["volume"] for c in feed.candles(best["token"]) if c["time"] <= minute]
            a = {"index": index, "side": side, "strike": best["strike"], "symbol": best["symbol"], "token": best["token"],
                 "lot": best["lot"], "minute": minute.isoformat(), "sent_at": now.strftime("%d %b %H:%M"), "spot": spot,
                 "move": round(move, 3), "entry": entry, "stop": round(entry / 2, 2), "target": round(entry * 2, 2),
                 "volume_x": volume_x(volumes)}
            alerts.append(a)
            save()                          # saved before sending, so a restart can never send it twice
            say(alert_text(a))
    if hm(now) >= CLOSE_AT and not alerts and not state.get("closed"):
        state["closed"] = True
        save()
        moves = [m for t in closes if START <= t <= LAST_SIGNAL
                 and (m := move_pct(closes, datetime.combine(feed.day, datetime.strptime(t, "%H:%M").time()))) is not None]
        say(quiet_text(index, max(moves, key=abs) if moves else None, now.strftime("%d %b %H:%M")))


def load_state(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def expiry_today(now: datetime) -> list[str]:
    from src.scanners import run_hero_zero_smart as smart
    return [n for n, check in (("NIFTY", smart.is_nifty_expiry_day), ("SENSEX", smart.is_sensex_expiry_day)) if check(now)[0]]


def replay(kite: Any, day: date) -> int:
    for index in INDEXES:
        feed = ReplayFeed(kite, index, day)
        if not feed.options:
            print(f"{index}: no options expiring on {day} (Kite drops them after the expiry day).")
            continue
        state: dict = {"alerts": []}
        now = datetime.combine(day, datetime.strptime("12:01", "%H:%M").time())
        while hm(now) <= STOP_AT:
            look(feed, state, now, lambda text: print(ui.strip_html(text), "\n"), lambda: None)
            now += timedelta(minutes=1)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="one look now; send and save nothing")
    ap.add_argument("--replay", metavar="YYYY-MM-DD", help="run a past day from candles; send and save nothing")
    args = ap.parse_args()
    now = ui.now_ist().replace(tzinfo=None)
    names = [] if args.replay else expiry_today(now)
    if not args.replay and (not names or (not args.dry_run and not "11:55" <= hm(now) < STOP_AT)):
        print(f"{now:%d %b %H:%M} nothing to watch.")
        return 0

    from src.scanners.sensex_hero_zero_expiry_scanner import _send_hero_zero_tg, connect_kite
    kite = connect_kite()
    if args.replay:
        return replay(kite, date.fromisoformat(args.replay)) if kite else 1

    path = ROOT / "logs" / f"big_move_watch_{now:%Y%m%d}.json"
    state = load_state(path)
    save = (lambda: None) if args.dry_run else (lambda: save_state(path, state))
    say = (lambda text: print(ui.strip_html(text))) if args.dry_run else _send_hero_zero_tg
    feeds: dict[str, Feed] = {}
    errors = 0
    print(f"{now:%d %b %H:%M} watching {', '.join(names)}.")
    while True:
        now = ui.now_ist().replace(tzinfo=None)
        if hm(now) >= STOP_AT and not args.dry_run:
            return 0
        try:
            if kite is None:
                kite = connect_kite()
                if kite is None:
                    raise ConnectionError("no Kite login")
            for index in names:
                if index not in feeds:
                    feeds[index] = Feed(kite, index, now.date())
                if feeds[index].options:
                    look(feeds[index], state.setdefault(index, {"alerts": []}), now, say, save)
                else:
                    print(f"{hm(now)} {index}: no options expire today.")
            errors = 0
        except Exception as e:  # noqa: BLE001 - one bad minute must not end the watch
            errors += 1
            print(f"{hm(now)} check failed ({errors}): {type(e).__name__}: {e}")
            if errors == ERRORS_BEFORE_WARNING and not state.get("warned"):
                state["warned"] = True
                save()
                say(ui.join(ui.header("⚠️", "Big-move watch has no prices", now.strftime("%d %b %H:%M")),
                            "The last 5 checks failed, so an alert may be missed. It keeps trying."))
        if args.dry_run:
            return 0
        sys.stdout.flush()
        time.sleep(max(1.0, 64 - ui.now_ist().second))          # 4 seconds into the next minute


if __name__ == "__main__":
    sys.exit(main())
