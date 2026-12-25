"""One warning when a stop GTT placed by the sentinel disappears while the shares are still held (24-Dec-2026)."""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "scanners"))
import gtt_fill_sentinel as sentinel  # noqa: E402


class Kite:
    def __init__(self, held, active=True):
        self.held, self.active, self.net, self.fail = held, active, 0, False

    def positions(self):
        return {"net": [{"tradingsymbol": "GROWW", "quantity": self.net, "product": "CNC"}] if self.net else []}

    def get_gtts(self):
        return [{"id": 7, "status": "active" if self.active else "triggered", "type": "two-leg",
                 "condition": {"tradingsymbol": "GROWW"}, "orders": [{"transaction_type": "SELL"}]}]

    def holdings(self):
        if self.fail:
            raise RuntimeError("timeout")
        return [{"tradingsymbol": "GROWW", "quantity": self.held, "t1_quantity": 0}]


@pytest.fixture
def sent(monkeypatch, tmp_path):
    out, state = [], tmp_path / "state.json"
    state.write_text(json.dumps({"attached_ocos": {"GROWW": {
        "trigger_id": 7, "qty": 105, "avg_price": 240.3, "sl": 231.9, "target": 264.3, "t2": None,
        "timestamp": datetime.now().isoformat()}}}))
    monkeypatch.setattr(sentinel, "STATE_FILE", state)
    monkeypatch.setattr(sentinel, "send_telegram", lambda m: out.append(m) or True)
    return out


def runs(kite, n=1):
    for _ in range(n):
        sentinel.check_and_attach_oco(kite)


def test_warns_once_when_stop_is_gone_and_shares_remain(sent):
    k = Kite(150)
    runs(k, 2)
    k.active = False
    runs(k)
    assert sent == []                      # first miss: the order may just be filling
    runs(k, 4)
    assert len(sent) == 1 and "STOP NO LONGER ACTIVE" in sent[0] and "231.9" in sent[0]


@pytest.mark.parametrize("held,net", [(45, 0), (0, 0), (150, -105)])
def test_silent_when_the_stop_sold_the_shares(sent, held, net):
    k = Kite(150)
    runs(k)
    k.active, k.held, k.net = False, held, net
    runs(k, 4)
    assert sent == []


def test_silent_for_a_gtt_never_seen_active(sent):
    runs(Kite(388, active=False), 4)       # e.g. ASHOKLEY, removed before this check existed
    assert sent == []


def test_holdings_error_does_not_warn(sent):
    k = Kite(150)
    runs(k)
    k.active, k.fail = False, True
    runs(k, 4)
    assert sent == []
