"""NIFTY Hero-Zero sale by the clock, against a small pretend Zerodha."""
import json
from datetime import date, datetime, timedelta

import pytest

from src.scanners import gtt_fill_sentinel as sentinel
from src.scanners import hero_zero_350pm_summary as summary
from src.scanners import hero_zero_timed_exit as X
from src.scanners import nifty_hero_zero_expiry_scanner as N
from src.scanners import strategy_rules as rules
from telegram_alerts import hero_zero_cards

A, B = "NIFTY26DEC25400PE", "NIFTY26DEC25450PE"
NOW = datetime(2026, 12, 29, 15, 0, 3)


LIVE_SLOTS = dict(rules.HERO_ZERO_NIFTY_SLOTS)


@pytest.fixture(autouse=True)
def _both_slots(monkeypatch):
    """Most tests cover both possible slots; the live setting has its own tests."""
    monkeypatch.setattr(rules, "HERO_ZERO_NIFTY_SLOTS", {"14:30": {"lots": 1, "stop_rs": 1000.0}, "15:00": {"lots": 2, "stop_rs": 2000.0}})


class Kite:
    TRANSACTION_TYPE_SELL, ORDER_TYPE_LIMIT, GTT_TYPE_OCO, GTT_TYPE_SINGLE = "SELL", "LIMIT", "two-leg", "single"

    def __init__(self, bid=20.0, fill_at=1, place_error=None, lost_reply=False, book_down=False):
        self.o, self.pos, self.gtts, self.bid, self.fill_at = [], {}, [], {}, fill_at
        self.default_bid, self.place_error, self.lost_reply, self.book_down = bid, place_error, lost_reply, book_down
        self.placed, self.prices, self.deleted, self.down = 0, [], [], False

    def buy(self, sym, qty, px, product="NRML"):
        self.o.append(dict(order_id=f"b{len(self.o)}", tradingsymbol=sym, product=product, transaction_type="BUY", status="COMPLETE", filled_quantity=qty, average_price=px, tag=None))
        self.pos[sym, product] = self.pos.get((sym, product), 0) + qty

    def orders(self):
        if self.down:
            raise ConnectionError("down")
        return [dict(x) for x in self.o]

    def positions(self):
        return {"net": [dict(tradingsymbol=s, product=p, quantity=q, exchange="NFO", average_price=30.0, last_price=20.0) for (s, p), q in self.pos.items()]}

    def quote(self, keys):
        b = self.bid.get(keys[0][4:], self.default_bid)
        return {keys[0]: {"last_price": b, "depth": {"buy": [{"price": b}]}}} if b else {}

    def _try(self, o):
        self.prices.append(o["price"])
        if len(self.prices) >= self.fill_at:
            o.update(status="COMPLETE", filled_quantity=o["quantity"], average_price=o["price"])
            self.pos[o["tradingsymbol"], "NRML"] -= o["quantity"]

    def place_order(self, **k):
        assert k["product"] == "NRML" and k["transaction_type"] == "SELL" and k["order_type"] == "LIMIT"
        if self.place_error:
            raise RuntimeError(self.place_error)
        self.placed += 1
        o = dict(k, order_id=f"s{self.placed}", status="OPEN", filled_quantity=0, average_price=0)
        self.o.append(o)
        self._try(o)
        if self.lost_reply:
            self.down = self.book_down
            raise TimeoutError("no reply")
        return o["order_id"]

    def modify_order(self, order_id, price, **k):
        o = next(x for x in self.o if x["order_id"] == order_id)
        o["price"] = price
        self._try(o)

    def order_history(self, oid):
        return [dict(x) for x in self.o if x["order_id"] == oid]

    def get_gtts(self):
        return self.gtts

    def delete_gtt(self, gid):
        self.deleted.append(gid)

    def cancel_order(self, variety, order_id):
        next(x for x in self.o if x["order_id"] == order_id)["status"] = "CANCELLED"

    def place_gtt(self, **k):
        raise AssertionError("no exit GTT may be placed for a timed trade")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(X, "STATE_FILE", tmp_path / "exit.json"), monkeypatch.setattr(sentinel, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(rules, "HERO_ZERO_SELL_AT", "15:20")

    def scan(sym, at="143005", gid=1, qty=65, deployed=True, plan=True, day=NOW):
        when = datetime.strptime(day.strftime("%Y%m%d") + at, "%Y%m%d%H%M%S")
        (tmp_path / f"nifty_hero_zero_{day:%Y%m%d}_{at}.json").write_text(json.dumps({
            "scan_time": when.isoformat(), "gtt_deployed": deployed, "gtt_id": gid if deployed else None,
            "exit_plan": rules.hero_zero_exit_plan(when) if plan else None, "candidates": [{"option_symbol": sym, "total_shares": qty}]}))
    sent = []

    def go(kite, phase, now=NOW):
        return X.run(kite, phase, now=now, send=sent.append, sleep=lambda s: None, log_dir=tmp_path)
    return scan, go, sent, tmp_path


def test_check_sells_a_loser_and_final_has_nothing_left(env):
    scan, go, sent, _ = env
    scan(A)
    k = Kite(bid=20)
    k.buy(A, 65, 30)
    assert go(k, "check") == [(A, "sold 65 @ 19.4")]
    assert go(k, "check") == go(k, "final") == [(A, "nothing held")]
    assert k.placed == 1 and k.pos[A, "NRML"] == 0 and "below the buy price" in sent[0]


def test_check_keeps_a_winner_even_if_it_dips_later_and_final_sells(env):
    scan, go, sent, _ = env
    scan(A)
    k = Kite(bid=45)
    k.buy(A, 65, 30)
    assert go(k, "check") == [(A, "keep")]
    k.default_bid = 25
    assert go(k, "check", NOW + timedelta(minutes=2)) == [(A, "keep")] and k.placed == 0 and len(sent) == 1
    assert go(k, "final")[0][1].startswith("sold 65")


def test_1500_buy_is_not_checked_at_1500(env):
    scan, go, _, _ = env
    scan(B, "150004", 2)
    k = Kite(bid=5)
    k.buy(B, 65, 20)
    assert go(k, "check") == [] and go(k, "final")[0][1].startswith("sold 65")


def test_buy_that_fills_after_1500_waits_for_1520(env):
    scan, go, _, _ = env
    scan(A)
    k = Kite(bid=20)
    k.buy(A, 65, 30)
    k.o[0]["exchange_timestamp"] = datetime(2026, 12, 29, 15, 1)
    assert go(k, "check") == [(A, "bought after 15:00")] and k.placed == 0
    assert go(k, "final")[0][1].startswith("sold 65")
    k = Kite(bid=20)
    k.buy(A, 65, 30)
    k.o[0]["exchange_timestamp"] = datetime(2026, 12, 29, 14, 59, 59)
    assert go(k, "check")[0][1].startswith("sold 65")


def test_own_options_are_never_touched(env):
    scan, go, _, tmp = env
    scan(A)                                        # ours: 65
    scan(B, "150004", deployed=False)              # alert only, bought by hand
    scan("NIFTY26DEC25000PE", "142900", 9, day=NOW - timedelta(days=7))
    k = Kite()
    k.buy(A, 65, 30), k.buy(A, 130, 28), k.buy(A, 65, 30, "MIS"), k.buy(B, 65, 20), k.buy("NIFTY26DEC25000PE", 65, 9)
    go(k, "check"), go(k, "final")
    assert k.pos == {(A, "NRML"): 130, (A, "MIS"): 65, (B, "NRML"): 65, ("NIFTY26DEC25000PE", "NRML"): 65}


def test_position_already_sold_by_hand_is_not_sold_again(env):
    scan, go, _, _ = env
    scan(A)
    k = Kite()
    k.buy(A, 65, 30)
    k.o.append(dict(order_id="m", tradingsymbol=A, product="NRML", transaction_type="SELL", status="COMPLETE", filled_quantity=65, average_price=40, tag=None))
    assert go(k, "final") == [(A, "nothing held")] and k.placed == 0      # even while positions still show it


def test_price_steps_down_until_filled_without_a_second_order(env):
    scan, go, _, _ = env
    scan(A)
    k = Kite(fill_at=4)
    k.buy(A, 65, 30)
    assert go(k, "final")[0][1] == "sold 65 @ 17.6"
    assert k.placed == 1 and k.prices == [19.4, 18.8, 18.2, 17.6]


def test_unfilled_order_is_reused_on_the_next_run(env):
    scan, go, sent, _ = env
    scan(A)
    k = Kite(fill_at=8)
    k.buy(A, 65, 30)
    assert "FAILED" in go(k, "final")[0][1] and "NOT SOLD" in sent[-1]
    assert go(k, "final")[0][1].startswith("sold 65") and k.placed == 1


@pytest.mark.parametrize("book_down", [False, True])
def test_lost_reply_never_sends_a_second_order(env, book_down):
    scan, go, _, _ = env
    scan(A)
    k = Kite(lost_reply=True, book_down=book_down)
    k.buy(A, 65, 30)
    first = go(k, "final")
    k.down = False
    assert ("FAILED" in first[0][1]) == book_down
    assert go(k, "final") == [(A, "nothing held")] and k.placed == 1 and k.pos[A, "NRML"] == 0


def test_someone_elses_open_sell_order_blocks_ours(env):
    scan, go, sent, _ = env
    scan(A)
    k = Kite()
    k.buy(A, 65, 30)
    k.o.append(dict(order_id="m", tradingsymbol=A, product="NRML", transaction_type="SELL", status="OPEN", filled_quantity=0, average_price=0, tag=None))
    assert "already open" in go(k, "final")[0][1] and k.placed == 0 and "NOT SOLD" in sent[0]


def test_rejection_and_missing_price_are_reported(env):
    scan, go, sent, _ = env
    scan(A)
    k = Kite(place_error="margin")
    k.buy(A, 65, 30)
    assert "margin" in go(k, "final")[0][1]
    k = Kite(bid=0)
    k.buy(A, 65, 30)
    assert go(k, "final") == [(A, "no price")] and len(sent) == 2


def test_final_cancels_only_our_unfilled_buy(env):
    scan, go, _, _ = env
    scan(A, gid=11)
    k = Kite()
    k.gtts = [{"id": 11, "status": "active", "condition": {"tradingsymbol": A}, "orders": []},
              {"id": 12, "status": "active", "condition": {"tradingsymbol": A}, "orders": []},
              {"id": 13, "status": "active", "condition": {"tradingsymbol": "RELIANCE"}, "orders": []}]
    go(k, "check")
    assert k.deleted == []
    go(k, "final")
    assert k.deleted == [11]


def test_final_cancels_a_triggered_buy_that_waits(env):
    scan, go, _, _ = env
    scan(A, gid=11)
    k = Kite()
    k.o.append(dict(order_id="w", tradingsymbol=A, product="NRML", transaction_type="BUY", status="OPEN", filled_quantity=0, average_price=0, tag=None))
    k.gtts = [{"id": 11, "status": "triggered", "condition": {"tradingsymbol": A}, "orders": [{"result": {"order_result": {"order_id": "w"}}}]}]
    go(k, "final")
    assert k.o[0]["status"] == "CANCELLED" and k.deleted == []


def test_almost_worthless_option_is_left_and_told_once(env):
    scan, go, sent, _ = env
    scan(A)
    k = Kite(bid=0.05)
    k.buy(A, 65, 30)
    assert go(k, "final") == go(k, "final") == [(A, "left to expire")] and len(sent) == 1 and k.placed == 0


def test_dry_run_sends_nothing(env):
    scan, _, sent, tmp = env
    scan(A)
    k = Kite()
    k.buy(A, 65, 30)
    assert X.run(k, "final", now=NOW, send=sent.append, dry_run=True, log_dir=tmp) == [(A, "would sell 65")] and not sent and not k.placed


# ── stop/target GTT after the buy ──
class GKite(Kite):
    """Also keeps GTTs, and can trigger one the way Zerodha does."""
    refuse_delete = trigger_on_delete = False

    def place_gtt(self, **k):
        gid = 500 + len(self.gtts)
        self.gtts.append({"id": gid, "type": k["trigger_type"], "status": "active", "condition": {"tradingsymbol": k["tradingsymbol"], "trigger_values": k["trigger_values"]},
                          "orders": [dict(o) for o in k["orders"]]})
        return {"trigger_id": gid}

    def holdings(self):
        return []

    def fire(self, g, leg=0, fill=True):
        o = g["orders"][leg]
        g["status"], oid = "triggered", f"g{len(self.o)}"
        o["result"] = {"order_result": {"order_id": oid}}
        self.o.append(dict(order_id=oid, tradingsymbol=g["condition"]["tradingsymbol"], product="NRML", transaction_type="SELL", quantity=o["quantity"], price=o["price"],
                           status="COMPLETE" if fill else "OPEN", filled_quantity=o["quantity"] if fill else 0, average_price=o["price"] if fill else 0, tag=None))
        if fill:
            self.pos[g["condition"]["tradingsymbol"], "NRML"] -= o["quantity"]

    def delete_gtt(self, gid):
        g = next(x for x in self.gtts if x["id"] == gid)
        if self.trigger_on_delete:
            self.fire(g)
        if self.refuse_delete or g["status"] != "active":
            raise RuntimeError("cannot delete")
        g["status"] = "deleted"
        self.deleted.append(gid)


@pytest.fixture
def oco(env, monkeypatch):
    scan, go, sent, tmp = env
    monkeypatch.setattr(sentinel, "LOG_DIR", tmp), monkeypatch.setattr(sentinel, "SWING_FILE", tmp / "none.json"), monkeypatch.setattr(sentinel, "send_telegram", sent.append)
    monkeypatch.setattr(rules, "HERO_ZERO_SELL_AT", "24:00")            # the tests may run at any hour
    now = datetime.now()
    scan(A, at="150004", qty=130, day=now)

    def make(bid=40, qty=130, **kw):
        k = GKite(bid=bid, **kw)
        k.buy(A, qty, 30)
        return k
    return make, (lambda k: sentinel.check_and_attach_oco(k, hero_zero_only=True)), (lambda k, ph="final": go(k, ph, now)), sent


def test_fill_gets_one_stop_and_target_gtt(oco):
    make, guard, _, sent = oco
    k = make()
    guard(k), guard(k)
    assert len(k.gtts) == 1 and len(sent) == 1 and "STOP + TARGET SET" in sent[0].upper()
    g = k.gtts[0]
    assert g["type"] == "two-leg" and g["condition"]["trigger_values"] == [14.6, 183.85]
    assert [(o["transaction_type"], o["quantity"], o["price"], o["product"]) for o in g["orders"]] == [("SELL", 130, 10.95, "NRML"), ("SELL", 130, 183.85, "NRML")]


def test_cheap_option_needs_no_stop_only_a_target(oco):
    make, guard, clock, sent = oco
    k = GKite(bid=20)
    k.buy(A, 130, 15)                                  # Rs1,950 in all: cannot lose Rs2,000
    guard(k), guard(k)
    g = k.gtts[0]
    assert len(k.gtts) == 1 and g["type"] == "single" and g["condition"]["trigger_values"] == [168.85] and len(g["orders"]) == 1
    assert "not needed" in sent[0] and "1,950" in sent[0]
    assert clock(k)[0][1].startswith("sold 130") and k.deleted == [500] and k.pos[A, "NRML"] == 0


@pytest.mark.parametrize("px", [12.0, 23.0, 23.2, 26.0, 40.0, 58.0])
def test_stop_price_keeps_the_loss_near_the_limit(px):
    for at, qty, limit in ((datetime(2026, 12, 29, 14, 30), 65, 1000), (NOW, 130, 2000)):
        sl, target = rules.hero_zero_exit_prices(rules.hero_zero_exit_plan(at), px, qty)
        assert (px - (sl or 0)) * qty <= limit + 14 and 20000 <= (target - px) * qty < 20007


def test_gtt_covers_only_the_scan_lots(oco):
    make, guard, clock, _ = oco
    k = make(qty=130)
    k.buy(A, 65, 28)
    guard(k)
    assert k.gtts[0]["orders"][0]["quantity"] == 130
    clock(k)
    assert k.pos[A, "NRML"] == 65


def test_clock_sale_removes_the_gtt_first(oco):
    make, guard, clock, sent = oco
    k = make()
    guard(k)
    assert clock(k)[0][1].startswith("sold 130") and k.deleted == [500] and k.pos[A, "NRML"] == 0
    guard(k), guard(k)
    assert len(k.gtts) == 1 and k.placed == 1                          # nothing new afterwards


def test_1500_check_keeps_the_gtt_of_a_winner(oco):
    make, guard, clock, _ = oco
    k = make(bid=40)
    guard(k)
    X.planned_trades = (lambda f: lambda *a: {s: dict(t, check=True) for s, t in f(*a).items()})(X.planned_trades)
    try:
        assert clock(k, "check") == [(A, "keep")] and k.deleted == []
    finally:
        X.planned_trades = X.planned_trades.__closure__[0].cell_contents


@pytest.mark.parametrize("leg,px", [(0, 10.95), (1, 183.85)])
def test_after_stop_or_target_nothing_more_is_sold(oco, leg, px):
    make, guard, clock, sent = oco
    k = make()
    guard(k)
    k.fire(k.gtts[0], leg)
    assert clock(k) == clock(k) == [(A, "nothing held")] and k.placed == 0 and k.pos[A, "NRML"] == 0
    assert len(sent) == 2 and "stop/target GTT" in sent[1] and f"{px:,.2f}" in sent[1]


def test_gtt_triggers_in_the_same_second_as_the_clock_sale(oco):
    make, guard, clock, _ = oco
    k = make()
    guard(k)
    k.trigger_on_delete = True
    assert clock(k) == [(A, "sold by its GTT")] and k.placed == 0 and k.pos[A, "NRML"] == 0


def test_no_sale_while_the_gtt_cannot_be_removed(oco):
    make, guard, clock, sent = oco
    k = make()
    guard(k)
    k.refuse_delete = True
    assert "FAILED" in clock(k)[0][1] and k.placed == 0 and "NOT SOLD" in sent[-1]
    k.refuse_delete = False
    assert clock(k)[0][1].startswith("sold 130") and k.placed == 1


def test_stop_that_did_not_fill_is_changed_not_doubled(oco):
    make, guard, clock, _ = oco
    k = make()
    guard(k)
    k.default_bid = 5
    k.fire(k.gtts[0], 0, fill=False)
    assert clock(k)[0][1].startswith("sold 130") and k.placed == 0 and k.pos[A, "NRML"] == 0


def test_already_below_the_stop_is_sold_at_once(oco):
    make, guard, _, sent = oco
    k = make(bid=5)
    guard(k)
    assert k.gtts == [] and k.placed == 1 and k.pos[A, "NRML"] == 0 and "already below the stop" in sent[0]


def test_manual_sale_also_removes_the_gtt(oco):
    make, guard, _, _ = oco
    k = make()
    guard(k)
    k.pos[A, "NRML"] = 0
    guard(k)
    assert k.deleted == [500]


def test_no_new_gtt_once_the_final_sale_time_has_come(oco, monkeypatch):
    make, guard, _, _ = oco
    monkeypatch.setattr(rules, "HERO_ZERO_SELL_AT", "00:00")
    k = make()
    guard(k)
    assert k.gtts == []


# ── scanner ──
def _clock(monkeypatch, h, m):
    class T(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 29, h, m, 5)
    monkeypatch.setattr(N, "datetime", T)


@pytest.mark.parametrize("h,m,ok", [(14, 30, True), (14, 55, False), (15, 0, True), (15, 5, True), (15, 6, False), (15, 20, False)])
def test_order_slots(monkeypatch, h, m, ok):
    _clock(monkeypatch, h, m)
    assert N.should_deploy_gtt(type("A", (), {"no_gtt": False, "auto_gtt": False})()) is ok


class Q:
    def __init__(self, spot=True, options=True):
        self.spot, self.options = spot, options

    def quote(self, keys):
        if keys == ["NSE:NIFTY 50"]:
            if not self.spot:
                raise ConnectionError("x")
            return {keys[0]: {"last_price": 25450.0, "ohlc": {"open": 25500.0}}}
        return {k: {"last_price": 20.0, "oi": 5_000_000, "volume": 50_000_000} for k in keys} if self.options else {}


def _inst(expiry):
    return [{"name": "NIFTY", "tradingsymbol": f"N{s}{t}", "strike": s, "instrument_type": t, "expiry": expiry, "lot_size": 65} for s in (25400, 25450) for t in ("CE", "PE")]


@pytest.mark.parametrize("kite,days,text", [(Q(spot=False), 0, "NIFTY price"), (Q(), 7, "not in Kite's contract list"), (Q(options=False), 0, "only 0 of 4")])
def test_strict_scan_refuses_to_guess(monkeypatch, kite, days, text):
    monkeypatch.setattr(N, "get_nfo_instruments", lambda k: _inst(date.today() + timedelta(days=days)))
    with pytest.raises(N.ScanProblem, match=text):
        N.resolve_nifty_hero_zero_candidates(kite, strict=True)


@pytest.mark.parametrize("h,m,check,qty,stop", [(14, 30, "15:00", 65, 1000), (15, 0, None, 130, 2000)])
def test_main_orders_the_slot_lots_and_saves_the_plan(monkeypatch, tmp_path, h, m, check, qty, stop):
    _clock(monkeypatch, h, m)
    (tmp_path / "logs").mkdir()
    sent, orders = [], []
    monkeypatch.setattr(N, "ROOT", tmp_path), monkeypatch.setattr(N, "get_kite_client", lambda: Q())
    monkeypatch.setattr(N, "get_nfo_instruments", lambda k: _inst(date(2026, 12, 29)))
    monkeypatch.setattr(N, "_send_hero_zero_tg", sent.append)
    monkeypatch.setattr(N, "deploy_automated_nifty_gtt", lambda k, c: orders.append(c) or 77)
    monkeypatch.setattr("sys.argv", ["x", "--force"])
    N.main()
    assert orders[0]["total_shares"] == qty and orders[0]["option_type"] == "PE"
    plan = X.planned_trades(tmp_path / "logs", date(2026, 12, 29))
    assert plan == {orders[0]["option_symbol"]: {"qty": qty, "gtt_ids": ["77"], "check": check is not None, "stop_rs": stop, "target_rs": 20000}}
    assert f"₹{stop:,} loss limit" in sent[0] and "₹20,000 profit target" in sent[0] and ("Sold at 15:00" in sent[0]) == (check is not None)


def test_live_setting_is_two_lots_at_1430_only(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "HERO_ZERO_NIFTY_SLOTS", LIVE_SLOTS)
    args = type("A", (), {"no_gtt": False, "auto_gtt": False})()
    for h, m, ok in ((14, 30, True), (14, 55, False), (15, 0, False), (15, 5, False)):
        _clock(monkeypatch, h, m)
        assert N.should_deploy_gtt(args) is ok
    _clock(monkeypatch, 14, 30)
    (tmp_path / "logs").mkdir()
    sent, orders = [], []
    monkeypatch.setattr(N, "ROOT", tmp_path), monkeypatch.setattr(N, "get_kite_client", lambda: Q()), monkeypatch.setattr(N, "_send_hero_zero_tg", sent.append)
    monkeypatch.setattr(N, "get_nfo_instruments", lambda k: _inst(date(2026, 12, 29))), monkeypatch.setattr("sys.argv", ["x", "--force"])
    monkeypatch.setattr(N, "deploy_automated_nifty_gtt", lambda k, c: orders.append(c) or 77)
    N.main()
    assert orders[0]["total_shares"] == 130 and "₹3,000 loss limit" in sent[0]
    plan = X.planned_trades(tmp_path / "logs", date(2026, 12, 29))[orders[0]["option_symbol"]]
    assert plan["check"] and rules.hero_zero_exit_prices(plan, 26.0, plan["qty"]) == (2.9, 179.85)
    assert rules.hero_zero_exit_prices(plan, 40.0, 130) == (16.9, 193.85) and rules.hero_zero_exit_prices(plan, 22.0, 130)[0] is None


def test_whole_day_two_lots_buy_gtt_then_both_lots_sold(monkeypatch, tmp_path):
    """15:00 scan -> real GTT payload -> fill -> 15:20 sale of all 130."""
    _clock(monkeypatch, 15, 0)
    (tmp_path / "logs").mkdir()
    placed, sent = [], []

    class K(Q):
        TRANSACTION_TYPE_BUY, ORDER_TYPE_LIMIT, GTT_TYPE_SINGLE = "BUY", "LIMIT", "single"

        def get_gtts(self):
            return []

        def place_gtt(self, **kw):
            placed.append(kw)
            return {"trigger_id": 77}
    monkeypatch.setattr(N, "ROOT", tmp_path), monkeypatch.setattr(N, "get_kite_client", lambda: K())
    monkeypatch.setattr(N, "get_nfo_instruments", lambda k: _inst(date(2026, 12, 29)))
    monkeypatch.setattr(N, "_send_hero_zero_tg", sent.append), monkeypatch.setattr("sys.argv", ["x", "--force"])
    N.main()
    g, o = placed[0], placed[0]["orders"][0]
    assert len(placed) == 1 and g["exchange"] == "NFO" and g["trigger_values"] == [21.0] and g["last_price"] == 20.0
    assert (o["transaction_type"], o["quantity"], o["order_type"], o["product"], o["price"]) == ("BUY", 130, "LIMIT", "NRML", 22.7)
    assert any("130" in s for s in sent)
    monkeypatch.setattr(X, "STATE_FILE", tmp_path / "exit.json")
    k = Kite(bid=30)
    k.buy(g["tradingsymbol"], 130, 21)
    go = lambda ph: X.run(k, ph, now=NOW, send=sent.append, sleep=lambda s: None, log_dir=tmp_path / "logs")  # noqa: E731
    assert go("check") == [] and go("final")[0][1].startswith("sold 130") and k.placed == 1


def test_main_reports_a_failed_scan_and_a_quiet_market(monkeypatch, tmp_path):
    (tmp_path / "logs").mkdir()
    sent = []
    monkeypatch.setattr(N, "ROOT", tmp_path), monkeypatch.setattr(N, "_send_hero_zero_tg", sent.append), monkeypatch.setattr("sys.argv", ["x", "--force"])
    monkeypatch.setattr(N, "deploy_automated_nifty_gtt", lambda k, c: pytest.fail("must not order"))
    monkeypatch.setattr(N, "get_kite_client", lambda: None)
    N.main()
    monkeypatch.setattr(N, "get_kite_client", lambda: Q()), monkeypatch.setattr(N, "get_nfo_instruments", lambda k: _inst(date.today()))
    monkeypatch.setattr(Q, "quote", lambda self, keys: {k: {"last_price": 500.0, "ohlc": {"open": 490.0}, "oi": 1, "volume": 1} for k in keys})
    N.main()
    assert "SCAN PROBLEM" in sent[0].upper() and "NO SETUP" in sent[1].upper() and len(sent) == 2


# ── 15:50 grading ──
@pytest.mark.parametrize("p1500,p1520,sold,at", [(20, 60, 20, "15:00"), (40, 70, 70, "15:20")])
def test_summary_grades_the_timed_sale(monkeypatch, p1500, p1520, sold, at):
    def candles(kite, sym, token, day, start):
        out, t = [], datetime(2026, 12, 29, 14, 31)
        while t < datetime(2026, 12, 29, 15, 30):
            p = 30 if t.hour == 14 else p1500 if t.minute < 20 else p1520
            out.append({"date": t, "open": p, "high": p + 1, "low": p - 1, "close": p})
            t += timedelta(minutes=1)
        return out
    monkeypatch.setattr(summary, "kite_minute_candles", candles)
    c = {"symbol": "NIFTY", "option_symbol": A, "strike": 25400, "option_type": "PE", "entry_price": 28.0, "sl": None, "no_stop": True,
         "lot_size": 65, "recommended_qty": 1, "_gtt": True, "exit_plan": {"check_at": "15:00", "sell_at": "15:20"}}
    ev = summary.evaluate_candidate_performance(c, None, datetime(2026, 12, 29, 14, 30, 5), [])
    assert ev["sold_time"] == at and ev["pnl"] == pytest.approx((sold - ev["entry_price"]) * 65)
    assert f"sold {at}" in hero_zero_cards.render_summary("NIFTY", [dict(ev, source="PAPER", alert_time="14:30")], "Tue")


@pytest.mark.parametrize("move,code,px", [(6, "stop 14:41", 0), (400, "target 14:41", 400.0)])
def test_summary_grades_the_stop_and_target(monkeypatch, move, code, px):
    def candles(kite, sym, token, day, start):
        t0 = datetime(2026, 12, 29, 14, 31)
        out = [{"date": t0 + timedelta(minutes=i), "open": 30, "high": 31, "low": 29, "close": 30} for i in range(59)]
        out[10].update(open=30 if move < 30 else 400, low=min(29, move), high=max(31, move))
        return out
    monkeypatch.setattr(summary, "kite_minute_candles", candles)
    c = {"symbol": "NIFTY", "option_symbol": A, "strike": 25400, "option_type": "PE", "entry_price": 28.0, "sl": 14.0, "no_stop": False,
         "lot_size": 65, "recommended_qty": 2, "_gtt": True, "exit_plan": rules.hero_zero_exit_plan(NOW)}
    ev = summary.evaluate_candidate_performance(c, None, datetime(2026, 12, 29, 14, 30, 5), [])
    want = rules.hero_zero_exit_prices(rules.hero_zero_exit_plan(NOW), ev["entry_price"], 130)[0] if move < 30 else px
    assert ev["pnl"] == pytest.approx((want - ev["entry_price"]) * 130) and code in hero_zero_cards.render_summary("NIFTY", [dict(ev, source="PAPER", alert_time="14:30")], "Tue")


def test_1500_scan_is_alert_only(monkeypatch, tmp_path):
    """29-Dec-2026: the 15:00 cron runs with --no-gtt. Card says close by 15:25; no order, nothing for the exit script."""
    monkeypatch.setattr(rules, "HERO_ZERO_NIFTY_SLOTS", LIVE_SLOTS)
    _clock(monkeypatch, 15, 0)
    logs = tmp_path / "logs"
    logs.mkdir()
    sent, orders = [], []
    monkeypatch.setattr(N, "ROOT", tmp_path), monkeypatch.setattr(N, "get_kite_client", lambda: Q()), monkeypatch.setattr(N, "_send_hero_zero_tg", sent.append)
    monkeypatch.setattr(N, "get_nfo_instruments", lambda k: _inst(date(2026, 12, 29))), monkeypatch.setattr("sys.argv", ["x", "--force", "--no-gtt"])
    monkeypatch.setattr(N, "deploy_automated_nifty_gtt", lambda k, c: orders.append(c) or 77)
    N.main()
    assert orders == [] and len(sent) == 1
    assert "ALERT ONLY" in sent[0] and "close it by 15:25" in sent[0] and "automatically" not in sent[0] and "Sold at" not in sent[0]
    assert X.planned_trades(logs, date(2026, 12, 29)) == {}
    d = json.loads(next(logs.glob("nifty_hero_zero_*.json")).read_text(encoding="utf-8"))
    assert d["gtt_deployed"] is False and d["exit_plan"] == rules.HERO_ZERO_ALERT_PLAN


def test_alert_only_trade_is_graded_at_1525(monkeypatch):
    from src.scanners import hero_zero_350pm_summary as S
    day = datetime(2026, 12, 29)
    bars = [{"date": day.replace(hour=15, minute=m), "open": 20 + m, "high": 21 + m, "low": 19 + m, "close": 20 + m} for m in range(1, 30)]
    monkeypatch.setattr(S, "kite_minute_candles", lambda *a, **k: bars)
    c = {"symbol": "NIFTY", "option_symbol": A, "strike": 1, "option_type": "CE", "entry_price": 20.0, "sl": None, "lot_size": 65,
         "recommended_qty": 2, "_gtt": False, "exit_plan": dict(rules.HERO_ZERO_ALERT_PLAN)}
    r = S.evaluate_candidate_performance(c, None, day.replace(hour=15), [])
    assert r["sold_time"] == "15:25" and r["settlement_price"] == 45 and r["pnl"] == 25 * 130
