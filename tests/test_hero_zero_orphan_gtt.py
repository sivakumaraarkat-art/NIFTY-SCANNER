"""After a manual exit the sentinel removes its own Hero-Zero sell GTT, and never any other GTT (23-Dec-2026)."""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "scanners"))

import gtt_fill_sentinel as sentinel  # noqa: E402

SYM = "NIFTY26D2225450PE"
OURS = 350166736


class Kite:
    TRANSACTION_TYPE_SELL, ORDER_TYPE_LIMIT, GTT_TYPE_OCO, GTT_TYPE_SINGLE = "SELL", "LIMIT", "two-leg", "single"

    def __init__(self, positions, gtts, delete_error=None):
        self.pos, self.gtts, self.delete_error = positions, gtts, delete_error
        self.deleted, self.placed = [], []

    def positions(self):
        return {"net": self.pos}

    def get_gtts(self):
        return self.gtts

    def place_gtt(self, **kw):
        self.placed.append(kw)
        return {"trigger_id": 999}

    def delete_gtt(self, trigger_id):
        if self.delete_error:
            raise self.delete_error
        self.deleted.append(trigger_id)
        self.gtts = [g for g in self.gtts if g["id"] != trigger_id]


def pos(qty, sym=SYM, product="NRML"):
    return {"tradingsymbol": sym, "quantity": qty, "product": product, "exchange": "NFO",
            "average_price": 30.9 if qty else 0, "last_price": 23.0}


def gtt(gid=OURS, sym=SYM, status="active", side="SELL", product="NRML", kind="single"):
    return {"id": gid, "type": kind, "status": status, "condition": {"tradingsymbol": sym},
            "orders": [{"transaction_type": side, "quantity": 130, "price": 61.8, "product": product}]}


@pytest.fixture
def env(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(sentinel, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(sentinel, "SWING_FILE", tmp_path / "swing.json")
    monkeypatch.setattr(sentinel, "LOG_DIR", tmp_path)
    monkeypatch.setattr(sentinel, "send_telegram", sent.append)

    def record(sym=SYM, **changes):
        rec = {"trigger_id": OURS, "qty": 130, "avg_price": 30.9, "target": 61.8, "sl": None, "t2": 123.6,
               "timestamp": datetime.now().isoformat(), **changes}
        (tmp_path / "state.json").write_text(json.dumps({"attached_ocos": {sym: rec}}), encoding="utf-8")

    record()
    return record, sent


def run(kite, times=1):
    for _ in range(times):
        sentinel.check_and_attach_oco(kite, hero_zero_only=True)
    return kite


def test_manual_exit_cancels_our_target_once_and_says_so(env):
    kite = run(Kite([pos(0)], [gtt()]), times=3)
    assert kite.deleted == [OURS] and kite.placed == []
    assert len(env[1]) == 1 and str(OURS) in env[1][0]


def test_sensex_two_leg_exit_is_cancelled_too(env):
    sym = "SENSEX26D2484000PE"
    env[0](sym, sl=6.0, t2=48.0, source="Hero-Zero")
    assert run(Kite([pos(0, sym)], [gtt(sym=sym, kind="two-leg")])).deleted == [OURS]


def test_already_short_position_also_cancels(env):
    assert run(Kite([pos(-130)], [gtt()])).deleted == [OURS]


def test_gtt_the_trader_placed_is_never_touched(env):
    own = gtt(gid=777)
    kite = run(Kite([pos(0)], [own, gtt()]))
    assert kite.deleted == [OURS] and kite.gtts == [own]
    assert run(Kite([pos(0)], [own])).deleted == []


@pytest.mark.parametrize("positions", [
    [pos(130)],                          # still open
    [pos(65)],                           # half sold: not closed
    [],                                  # Kite returned nothing: not proof of an exit
    [pos(0, "NIFTY26D2225400PE")],       # another strike closed
    [pos(0, product="MIS")],             # another product closed
    [pos(0, product="MIS"), pos(130)],   # MIS closed, NRML still open
])
def test_kept_unless_this_position_is_shown_closed(env, positions):
    kite = run(Kite(positions, [gtt()]))
    assert kite.deleted == [] and kite.placed == []


@pytest.mark.parametrize("bad", [
    gtt(status="triggered"), gtt(status="cancelled"), gtt(side="BUY"), gtt(sym="NIFTY26D2225400PE")])
def test_only_an_active_sell_gtt_on_the_same_contract(env, bad):
    assert run(Kite([pos(0)], [bad])).deleted == []


def test_btst_and_stock_exits_are_out_of_scope(env):
    env[0](t2=None, sl=23.95, source="BTST")
    assert run(Kite([pos(0)], [gtt()])).deleted == []
    env[0]("VTL", t2=None, sl=497.5)
    assert run(Kite([pos(0, "VTL", "CNC")], [gtt(sym="VTL", product="CNC")])).deleted == []


def test_failed_cancel_warns_once_and_keeps_retrying(env):
    kite = run(Kite([pos(0)], [gtt()], delete_error=RuntimeError("Too many requests")), times=3)
    assert len(env[1]) == 1 and "by hand" in env[1][0]
    kite.delete_error = None
    assert run(kite).deleted == [OURS] and len(env[1]) == 2


def test_buying_back_after_the_cancel_gets_a_fresh_target(env, monkeypatch):
    monkeypatch.setattr(sentinel, "find_system_alert", lambda sym, now=None: {"source": "Hero-Zero"})
    kite = run(Kite([pos(0)], [gtt()]))
    kite.pos = [pos(130)]
    run(kite, times=1)
    assert len(kite.placed) == 1 and kite.placed[0]["orders"][0]["quantity"] == 130
