"""The GTT sentinel protects buys that match a system alert and leaves the trader's own buys alone (21-Dec-2026)."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "scanners"))

import gtt_fill_sentinel as sentinel  # noqa: E402

NOW = datetime.now()


class Kite:
    TRANSACTION_TYPE_SELL, ORDER_TYPE_LIMIT, GTT_TYPE_OCO, GTT_TYPE_SINGLE = "SELL", "LIMIT", "two-leg", "single"

    def __init__(self, *positions):
        self.pos, self.placed = list(positions), []

    def positions(self):
        return {"net": self.pos}

    def get_gtts(self):
        return []

    def place_gtt(self, **kw):
        self.placed.append(kw)
        return {"trigger_id": len(self.placed)}


def pos(sym, qty, avg, product="CNC", exchange="NSE", ltp=None):
    return {"tradingsymbol": sym, "quantity": qty, "average_price": avg, "product": product, "exchange": exchange,
            "last_price": ltp or avg}


@pytest.fixture
def env(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(sentinel, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(sentinel, "SWING_FILE", tmp_path / "swing.json")
    monkeypatch.setattr(sentinel, "LOG_DIR", tmp_path)
    monkeypatch.setattr(sentinel, "send_telegram", sent.append)
    return tmp_path, sent


def swing(path, sym, days_ago=0, status="OPEN"):
    (path / "swing.json").write_text(json.dumps({"active_trades": [{
        "symbol": sym, "status": status, "entry_date": (NOW - timedelta(days=days_ago)).date().isoformat(),
        "entry_time": "09:32:00", "entry_price": 1000.0, "stop_loss": 950.0, "target_1": 1100.0}]}), encoding="utf-8")


def option_log(path, prefix, sym, days_ago=0, **extra):
    c = {"option_symbol": sym, "entry_price": 28.2, "powerful_sl": 23.97, "target_1": 34.55, "t1": 34.55, "t2": 38.78}
    day = NOW - timedelta(days=days_ago)
    data = {"created_at": day.isoformat(), "execution": {"timestamp": day.isoformat()}, "candidates": [c],
            "selected_candidates": [c], **extra}
    (path / f"{prefix}{day:%Y%m%d}{'_102000' if 'intraday' in prefix else ''}.json").write_text(json.dumps(data), encoding="utf-8")


def test_own_stock_buy_gets_no_gtt_and_one_message(env):
    _, sent = env
    kite = Kite(pos("ASHOKLEY", 50, 147.0))
    for _ in range(3):                                   # cron runs every 2 minutes
        sentinel.check_and_attach_oco(kite)
    assert kite.placed == [] and len(sent) == 1
    assert "NO GTT ADDED" in sent[0] and "Your own buy" in sent[0]


def test_buying_more_of_your_own_stock_the_same_day_stays_quiet(env):
    _, sent = env
    kite = Kite(pos("ASHOKLEY", 50, 147.0))
    sentinel.check_and_attach_oco(kite)
    kite.pos = [pos("ASHOKLEY", 120, 146.2)]
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == [] and len(sent) == 1


def test_formerly_hard_coded_stocks_are_own_buys_too(env):
    kite = Kite(pos("VTL", 10, 520.0), pos("GALLANTT", 10, 540.0), pos("CONCORDBIO", 5, 550.0))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == []


def test_swing_buy_uses_the_alerts_own_levels(env):
    path, sent = env
    swing(path, "BDL")
    kite = Kite(pos("BDL", 20, 1005.0))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed[0]["trigger_values"] == [950.0, 1100.0]
    assert [o["quantity"] for o in kite.placed[0]["orders"]] == [20, 20]
    assert "Swing" in sent[0]


@pytest.mark.parametrize("days_ago,status", [(30, "OPEN"), (1, "CLOSED")])
def test_old_or_closed_swing_alert_does_not_claim_a_new_buy(env, days_ago, status):
    swing(env[0], "ADANIPORTS", days_ago, status)
    kite = Kite(pos("ADANIPORTS", 10, 1000.0))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == []


def test_levels_are_scaled_when_the_fill_is_outside_the_alert_range(env):
    swing(env[0], "BDL")
    kite = Kite(pos("BDL", 20, 940.0))                   # filled below the alert's 950 stop
    sentinel.check_and_attach_oco(kite)
    assert kite.placed[0]["trigger_values"] == [893.0, 1034.0]


def test_btst_option_matches_only_a_delivered_alert(env):
    path, _ = env
    sym = "SUNPHARMA26DEC2160CE"
    option_log(path, "btst_alert_batch_", sym, 3, telegram_delivery={f"NFO:{sym}": "failed"})
    kite = Kite(pos(sym, 350, 28.2, "NRML", "NFO"))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == []
    option_log(path, "btst_alert_batch_", sym, 3, telegram_delivery={f"NFO:{sym}": "sent"})
    (path / "state.json").unlink()
    sentinel.check_and_attach_oco(kite)
    assert kite.placed[0]["trigger_values"] == [23.95, 34.55]
    assert kite.placed[0]["orders"][0]["price"] == 23.2


def test_btst_index_option_is_not_treated_as_hero_zero(env):
    path, _ = env
    sym = "NIFTY26D2225750CE"
    option_log(path, "btst_alert_batch_", sym, 1, telegram_delivery={f"NFO:{sym}": "sent"})
    kite = Kite(pos(sym, 130, 28.2, "NRML", "NFO"))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed[0]["trigger_type"] == "two-leg" and kite.placed[0]["trigger_values"] == [23.95, 34.55]


def test_intraday_alert_counts_today_only(env):
    path, _ = env
    option_log(path, "intraday_scan_powerful_sl_", "BSE26DEC4200CE", 1)
    kite = Kite(pos("BSE26DEC4200CE", 200, 28.2, "NRML", "NFO"))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == []
    option_log(path, "intraday_scan_powerful_sl_", "BSE26DEC4200CE", 0)
    (path / "state.json").unlink()
    sentinel.check_and_attach_oco(kite)
    assert kite.placed[0]["trigger_values"][0] == 23.95


def test_other_strike_of_an_alerted_stock_is_an_own_buy(env):
    option_log(env[0], "intraday_scan_powerful_sl_", "BSE26DEC4200CE")
    kite = Kite(pos("BSE26DEC4300CE", 200, 60.0, "NRML", "NFO"), pos("BSE", 5, 4300.0))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == []


def test_mis_never_gets_a_gtt(env):
    path, sent = env
    option_log(path, "intraday_scan_powerful_sl_", "BSE26DEC4200CE")
    kite = Kite(pos("BSE26DEC4200CE", 200, 28.2, "MIS", "NFO"))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == [] and "by hand" in sent[0]


def test_deleted_gtt_is_not_put_back_but_a_later_trade_is_protected(env):
    path, _ = env
    swing(path, "BDL")
    rec = {"trigger_id": 9, "avg_price": 1005.0, "timestamp": NOW.isoformat()}
    (path / "state.json").write_text(json.dumps({"attached_ocos": {"BDL": rec}}), encoding="utf-8")
    kite = Kite(pos("BDL", 20, 1005.0))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == []
    rec.update(avg_price=880.0, timestamp=(NOW - timedelta(days=20)).isoformat())
    (path / "state.json").write_text(json.dumps({"attached_ocos": {"BDL": rec}}), encoding="utf-8")
    sentinel.check_and_attach_oco(kite)
    assert len(kite.placed) == 1


def test_weekly_breakout_scan_records_what_the_sentinel_reads(env, monkeypatch):
    import run_weekly_10pct_breakout_scan as wb
    path, _ = env
    (path / "src" / "scanners").mkdir(parents=True)
    monkeypatch.setattr(wb, "__file__", str(path / "src" / "scanners" / "x.py"))
    saved = wb.save_alert([{"symbol": "KRN", "ltp": 1000.0, "sl": 970.0, "t10": 1100.0, "t15": 1150.0}], NOW)
    monkeypatch.setattr(sentinel, "LOG_DIR", saved.parent)
    kite = Kite(pos("KRN", 10, 1002.0))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed[0]["trigger_values"] == [970.0, 1100.0]


def test_broken_alert_file_never_crashes_or_invents_a_gtt(env):
    path, _ = env
    (path / "swing.json").write_text("{broken", encoding="utf-8")
    kite = Kite(pos("ITC", 10, 400.0))
    sentinel.check_and_attach_oco(kite)
    assert kite.placed == []


@pytest.mark.parametrize("alert_only,placed", [(True, 0), (False, 1)])
def test_own_buy_of_an_alert_only_hero_zero_gets_no_gtt(env, alert_only, placed):
    path, sent = env
    sym = "NIFTY26DEC25400CE"
    (path / f"nifty_hero_zero_{NOW:%Y%m%d}_150001.json").write_text(json.dumps({
        "scan_time": NOW.isoformat(), "gtt_deployed": False, "exit_plan": {"alert_only": True, "sell_at": "15:25"} if alert_only else None,
        "candidates": [{"option_symbol": sym}]}), encoding="utf-8")
    k = Kite(pos(sym, 130, 20.0, "NRML", "NFO"))
    sentinel.check_and_attach_oco(k)
    assert len(k.placed) == placed and len(sent) == 1
    assert ("Close it by 15:25" in sent[0]) == alert_only
