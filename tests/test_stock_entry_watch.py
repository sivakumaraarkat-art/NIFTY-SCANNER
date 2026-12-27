import json

import pytest

from src.scanners import stock_entry_watch as w

CFG = {s["id"]: s for s in json.loads(w.CONFIG.read_text(encoding="utf-8"))["stocks"]}
D = "2026-12-28"
q = lambda last, high=None, low=None: {"last": last, "high": high or last, "low": low or last}  # noqa: E731


def test_levels_are_in_order():
    for s in CFG.values():
        assert s["sl"] < s["entry"] < s["max_buy"] < s["t1"] < s["t2"]
        if s["type"] == "breakout":
            assert s["sl"] < s["level"] <= s["entry"]


@pytest.mark.parametrize("sid,quote,st,closing,want", [
    ("AETHER", q(2084), {}, False, None),
    ("AETHER", q(1749), {}, False, "entry"),
    ("AETHER", q(1790, 1800, 1745), {}, False, "entry"),       # touched between two checks
    ("AETHER", q(1740), {"entry": D}, False, None),            # only once
    ("AETHER", q(1590), {}, False, None),                      # already below the stop
    ("AETHER", q(1590), {"entry": D}, True, "cancelled"),
    ("AETHER", q(1590), {"done": "cancelled"}, True, None),
    ("VIYASH", q(238.5), {}, False, None),
    ("VIYASH", q(236, 239.5), {}, False, "touch"),
    ("VIYASH", q(240), {"touch": D}, False, None),             # once a day
    ("VIYASH", q(240), {"touch": "2026-12-27"}, False, "touch"),
    ("VIYASH", q(238), {}, True, None),                        # must close ABOVE
    ("VIYASH", q(238.1), {}, True, "confirmed"),
    ("VIYASH", q(236, 245), {"touch": D}, True, None),         # spike that faded
    ("VIYASH", q(250), {"done": "confirmed"}, False, None),
])
def test_decide(sid, quote, st, closing, want):
    assert w.decide(CFG[sid], quote, st, D, closing) == want


def test_messages_say_the_right_thing():
    assert "Do not buy yet" in w.render(CFG["VIYASH"], q(239), "touch")
    m = w.render(CFG["MVELECTRO"], q(790), "confirmed")
    assert "December results" in m and "₹801" in m
    assert "Do not chase" in w.render(CFG["AETHER"], q(1800, 1800, 1745), "entry")


@pytest.fixture
def run(monkeypatch, tmp_path):
    box = []
    monkeypatch.setattr(w, "STATE", tmp_path / "s.json")
    monkeypatch.setattr(w, "credentials", lambda: ("t", "c"))
    ok = {"v": True}
    monkeypatch.setattr(w.ui, "send", lambda t, c, text: box.append(text) or ok["v"])
    return box, ok


def test_failed_send_is_retried_and_good_send_is_not_repeated(run, monkeypatch):
    box, ok = run
    monkeypatch.setattr(w, "fetch", lambda s, t: {"AETHER": q(1745)})
    ok["v"] = False
    w.main([]); ok["v"] = True
    w.main([]); w.main([])
    assert len(box) == 2


def test_price_failure_warns_once_after_close_only(run, monkeypatch):
    box, _ = run
    def bad(s, t): raise RuntimeError("Kite quote HTTP 403")
    monkeypatch.setattr(w, "fetch", bad)
    assert w.main([]) == 1 and not box
    w.main(["--close"]); w.main(["--close"])
    assert len(box) == 1


def test_no_order_code():
    src = w.Path(w.__file__).read_text(encoding="utf-8")
    assert "requests.post" not in src and "place_" not in src
