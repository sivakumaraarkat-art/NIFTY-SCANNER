"""Big-move watch: when it alerts, which strike, how an alert ends, and that it can never place an order."""
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from src.scanners import hero_zero_big_move_watch as w

DAY = date(2026, 12, 31)


def at(t):
    return datetime.combine(DAY, datetime.strptime(t, "%H:%M").time())


def closes(start="11:50", n=30, first=82000.0, jump_at=20, pct=0.5):
    t0 = at(start)
    return {w.hm(t0 + timedelta(minutes=i)): first * (1 + pct / 100 if i >= jump_at else 1) for i in range(n)}


def candle(t, o=10, h=11, lo=9, c=10):
    return {"time": at(t), "open": o, "high": h, "low": lo, "close": c, "volume": 100}


ALERT = {"minute": at("13:00").isoformat(), "entry": 10.0, "stop": 5.0, "target": 20.0}


def test_signal_side_and_size():
    assert w.signal(closes(), at("12:10"), [])[0] == "CE"
    assert w.signal(closes(pct=-0.5), at("12:10"), [])[0] == "PE"
    assert w.signal(closes(pct=0.44), at("12:10"), []) is None


def test_signal_only_in_the_window_and_with_both_prices():
    assert w.signal(closes(start="11:30"), at("11:50"), []) is None
    assert w.signal(closes(start="15:00"), at("15:20"), []) is None
    c = closes()
    del c["12:00"]
    assert w.signal(c, at("12:10"), []) is None


def test_signal_gap_and_daily_limit():
    old = [{"minute": at("12:00").isoformat()}]
    assert w.signal(closes(), at("12:10"), old) is None
    c = closes(start="12:20")
    assert w.signal(c, at("12:40"), old)
    assert w.signal(c, at("12:40"), old * 2) is None


def test_pick_nearest_strike_in_band():
    p = [{"strike": s, "ltp": ltp, "volume": v} for s, ltp, v in ((82100, 40, 9), (82300, 14, 0), (82400, 12, 9), (82500, 9, 9), (82600, 5, 9))]
    assert w.pick(p, 82050)["strike"] == 82400
    assert w.pick(p[:2], 82050) is None


def test_outcome():
    # 13:01 is the minute the alert goes out: its candle may hold prices from before the alert
    assert w.outcome(ALERT, [candle("13:01", lo=4, h=30)], at("13:03")) is None
    assert w.outcome(ALERT, [candle("13:02", h=20)], at("13:03"))["result"] == "doubled"
    assert w.outcome(ALERT, [candle("13:02", h=20, lo=5)], at("13:03"))["result"] == "stop"
    end = w.outcome(ALERT, [candle("15:19", c=7), candle("15:20", c=1)], at("15:20"))
    assert (end["result"], end["price"]) == ("time", 7)


class FakeFeed:
    index, day = "SENSEX", DAY

    def __init__(self, c):
        self.c, self.option = c, []

    def closes(self):
        return self.c

    def candles(self, token):
        return self.option

    def prices(self, side, spot, minute):
        return [{"strike": 82700.0, "symbol": "SENSEX26DEC82700CE", "token": 1, "lot": 20, "side": side, "ltp": 10.0, "volume": 5, "entry": 10.8}]


def test_look_alerts_once_then_reports_result_after_restart(tmp_path):
    feed, sent, path = FakeFeed(closes()), [], tmp_path / "s.json"
    state = {"alerts": []}
    save = lambda: w.save_state(path, state)  # noqa: E731
    w.look(feed, state, at("12:11"), sent.append, save)
    assert len(sent) == 1 and "82700 CE" in sent[0] and "No order was placed" in sent[0]
    state = w.load_state(path)
    w.look(feed, state, at("12:12"), sent.append, save)
    assert len(sent) == 1
    feed.option = [candle("12:12", h=22)]
    w.look(feed, state, at("12:13"), sent.append, save)
    w.look(feed, state, at("12:14"), sent.append, save)
    assert len(sent) == 2 and "DOUBLED" in sent[1].upper()
    assert json.loads(path.read_text())["alerts"][0]["outcome"]["result"] == "doubled"


def test_quiet_day_message_once():
    sent, state = [], {"alerts": []}
    c = closes(start="11:50", n=215, pct=0.1)
    for t in ("15:19", "15:20", "15:21"):
        w.look(FakeFeed(c), state, at(t), sent.append, lambda: None)
    assert len(sent) == 1 and "0.10%" in sent[0]


def test_no_order_code():
    text = Path(w.__file__).read_text(encoding="utf-8")
    assert not any(word in text for word in ("place_order", "place_gtt", "modify_", "deploy_"))


def test_live_loop_survives_errors_and_stops_at_the_end(tmp_path, monkeypatch):
    """The real main() on a fake clock: 5 failed minutes give one warning, then the alert, the result, and a clean end."""
    import src.scanners.sensex_hero_zero_expiry_scanner as sensex
    clock, sent = [at("12:01")], []
    feed = FakeFeed(closes(n=220))
    feed.options, feed.option = [1], [candle("12:20", lo=4)]
    real = feed.closes
    feed.closes = lambda: real() if w.hm(clock[0]) >= "12:07" else 1 / 0
    monkeypatch.setattr(w, "ROOT", tmp_path)
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(w.ui, "now_ist", lambda: clock[0].replace(tzinfo=w.ui.IST))
    monkeypatch.setattr(w.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + timedelta(minutes=1)))
    monkeypatch.setattr(w, "expiry_today", lambda now: ["SENSEX"])
    monkeypatch.setattr(w, "Feed", lambda *a: feed)
    monkeypatch.setattr(sensex, "connect_kite", lambda: object())
    monkeypatch.setattr(sensex, "_send_hero_zero_tg", sent.append)
    monkeypatch.setattr(w.sys, "argv", ["x"])
    assert w.main() == 0
    assert w.hm(clock[0]) == w.STOP_AT
    assert ["NO PRICES" in sent[0].upper(), "BIG MOVE" in sent[1].upper(), "STOP HIT" in sent[2].upper(), len(sent)] == [True, True, True, 3]
