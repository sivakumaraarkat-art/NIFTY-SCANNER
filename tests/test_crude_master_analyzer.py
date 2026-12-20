"""crude_master_analyzer review fixes (20-Dec-2026): lot size, underlying future, expiry roll, VWAP,
stale-quote guard, session-close mode."""
from datetime import date, datetime, timedelta

import pytest

import src.scanners.crude_master_analyzer as cma

IST = cma.IST


class FakeKite:
    """DEC future still trading (expires 18-Dec), DEC options expiring 'today', JAN options + JAN future."""

    def __init__(self, today: date, now: datetime, last_trade_age_min=1.0, avg_price=7480.0, trend=1.0):
        self.today, self.now = today, now
        self.age, self.avg, self.trend = last_trade_age_min, avg_price, trend
        self.fut = {"CRUDEOIL26DECFUT": (date(2026, 12, 18), 7400.0, 101),
                    "CRUDEOIL27JANFUT": (date(2027, 1, 19), 7500.0, 102),
                    "CRUDEOIL27FEBFUT": (date(2027, 2, 19), 7520.0, 103)}
        self.inst = [{"name": "CRUDEOIL", "instrument_type": "FUT", "tradingsymbol": s, "expiry": e,
                      "instrument_token": t, "lot_size": 1, "strike": 0} for s, (e, _, t) in self.fut.items()]
        tok = 1000
        for exp, code in ((today, "26DEC"), (date(2027, 1, 15), "27JAN")):
            for k in range(7000, 8001, 50):
                for t in ("CE", "PE"):
                    tok += 1
                    self.inst.append({"name": "CRUDEOIL", "instrument_type": t, "tradingsymbol": f"CRUDEOIL{code}{k}{t}",
                                      "expiry": exp, "instrument_token": tok, "lot_size": 1, "strike": float(k)})
        self.historical_calls = []

    def instruments(self, exch):
        return self.inst

    def quote(self, syms):
        out = {}
        ltt = self.now - timedelta(minutes=self.age)
        for s in syms:
            sym = s.split(":", 1)[1]
            if sym in self.fut:
                px = self.fut[sym][1]
                out[s] = {"last_price": px, "ohlc": {"open": px - 30 * self.trend, "high": px + 40, "low": px - 60,
                                                     "close": px - 20 * self.trend},
                          "average_price": self.avg if sym == "CRUDEOIL27JANFUT" else 7390.0,
                          "last_trade_time": ltt, "timestamp": self.now}
            else:
                k = float(sym[-6:-2])
                out[s] = {"last_price": 300.0, "oi": int(10000 - abs(k - 7500) * 10), "volume": 5000,
                          "ohlc": {"close": 290.0}, "depth": {"buy": [{"price": 299.5}], "sell": [{"price": 300.5}]}}
        return out

    def historical_data(self, token, frm, to, interval):
        self.historical_calls.append(token)
        step = 5 if interval == "5minute" else 15
        start = datetime.combine(self.today - timedelta(days=2), datetime.min.time()).replace(hour=9, tzinfo=IST)
        rows, px = [], 7300.0
        for i in range(200):
            px += self.trend * 1.0
            rows.append({"date": start + timedelta(minutes=step * i), "open": px - 1, "high": px + 2,
                         "low": px - 2, "close": px, "volume": 100})
        return rows


@pytest.fixture
def run(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(cma, "_send_telegram", lambda txt: sent.append(txt) or True)
    monkeypatch.setattr(cma, "ROOT", tmp_path)

    def _run(kite, now, **kw):
        class _DT(datetime):
            @classmethod
            def now(cls, tz=None):
                return now
        monkeypatch.setattr(cma, "_get_kite", lambda: kite)
        monkeypatch.setattr(cma, "datetime", _DT)
        return cma.run_analysis(**kw), sent
    return _run


NOW = datetime(2026, 12, 16, 19, 30, tzinfo=IST)      # DEC options expire today; DEC future still trades


def test_capital_and_risk_use_100_barrels_per_lot(run):
    p, _ = run(FakeKite(NOW.date(), NOW), NOW)
    plan = p["recommended_strikes"][0]
    assert plan["barrels_per_lot"] == 100 and plan["lot_size"] == 1
    assert plan["capital_1lot"] == pytest.approx(300.0 * 100)
    assert plan["risk_1lot"] == pytest.approx((300.0 - plan["sl"]) * 100)


def test_expiry_day_options_roll_to_next_series_and_use_its_future(run):
    kite = FakeKite(NOW.date(), NOW)
    p, _ = run(kite, NOW)
    assert p["option_expiry"] == "2027-01-15"                          # not today's expiring DEC series
    assert p["active_future"] == "CRUDEOIL27JANFUT"                     # the JAN options' own future
    assert kite.historical_calls and set(kite.historical_calls) == {102}
    assert p["atm_strike"] == 7500.0                                    # ATM of the JAN future (7500), not DEC (7400)
    assert all("27JAN" in pl["tradingsymbol"] for pl in p["recommended_strikes"])


def test_vwap_is_the_exchange_session_vwap(run):
    p, _ = run(FakeKite(NOW.date(), NOW, avg_price=7480.0), NOW)
    assert p["vwap"] == 7480.0


def test_vwap_falls_back_to_candles_when_quote_has_none(run):
    p, _ = run(FakeKite(NOW.date(), NOW, avg_price=0.0), NOW)
    assert p["vwap"] != 7480.0 and p["vwap"] > 0


def test_fresh_quote_sends_signal_with_trade_cards(run):
    p, sent = run(FakeKite(NOW.date(), NOW, last_trade_age_min=1), NOW, send_tg=True)
    assert len(sent) == 1 and "BUY" in sent[0] and "session close" not in sent[0]
    assert p["mode"] == "signal" and p["last_trade_age_min"] == pytest.approx(1.0, abs=0.1)


def test_stale_quote_sends_nothing(run, capsys):
    _, sent = run(FakeKite(NOW.date(), NOW, last_trade_age_min=240), NOW, send_tg=True)
    assert sent == []
    assert "market closed or MCX holiday" in capsys.readouterr().out


def test_close_mode_has_levels_but_no_buy_cards(run, tmp_path):
    late = NOW.replace(hour=23, minute=58)
    p, sent = run(FakeKite(late.date(), late, last_trade_age_min=4), late, send_tg=True, save_json=True, close=True)
    assert len(sent) == 1 and "session close" in sent[0].lower() and "BUY" not in sent[0]
    assert "not a trade signal" in sent[0]
    assert p["mode"] == "close" and p["session_date"] == "2026-12-16"
    assert list((tmp_path / "logs").glob("crude_master_*.json"))


def test_close_mode_on_a_holiday_sends_nothing(run):
    late = NOW.replace(hour=23, minute=58)
    _, sent = run(FakeKite(late.date(), late, last_trade_age_min=24 * 60), late, send_tg=True, close=True)
    assert sent == []


def test_neutral_bias_sends_no_trade_cards():
    p = {"bias": "NEUTRAL", "future_ltp": 7500, "vwap": 7500, "rsi14": 50, "pcr": 1.0, "max_pain": 7500,
         "major_support": 7400, "major_resistance": 7600, "conviction": 55,
         "pivots": {"s2": 7300, "s1": 7400, "pivot": 7500, "r1": 7600, "r2": 7700}}
    plan = {"role": "PRIMARY ATM (NEUTRAL)", "tradingsymbol": "CRUDEOIL27JAN7500CE", "type": "CE", "ltp": 300.0,
            "sl": 246.0, "t1": 375.0, "t2": 450.0, "spread_pct": 0.3, "oi": 1000, "capital_1lot": 30000,
            "risk_1lot": 5400}
    text = cma.render_crude_signal(p, "CRUDEOIL27JANFUT", 0.1, [plan])
    assert "BUY" not in text and "No clear side" in text


def test_helpers():
    assert cma.contract_multiplier("CRUDEOIL") == 100 and cma.contract_multiplier("CRUDEOILM") == 10
    today = date(2026, 12, 16)
    assert cma.pick_option_expiry([today, date(2027, 1, 15)], today) == date(2027, 1, 15)
    assert cma.pick_option_expiry([today], today) == today                  # nothing later: keep it
    futs = [{"_exp": date(2026, 12, 18), "n": "DEC"}, {"_exp": date(2027, 1, 19), "n": "JAN"}]
    assert cma.pick_underlying_future(futs, date(2027, 1, 15))["n"] == "JAN"
    assert cma.pick_underlying_future(futs, date(2026, 12, 16))["n"] == "DEC"
    now = datetime(2026, 12, 18, 23, 58, tzinfo=IST)
    assert cma.last_trade_age_minutes({"last_trade_time": datetime(2026, 12, 18, 23, 54, 50)}, now) == pytest.approx(3.17, abs=0.01)
    assert cma.last_trade_age_minutes({}, now) is None
