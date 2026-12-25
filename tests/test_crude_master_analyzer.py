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
    assert len(sent) == 1 and "BUY" in sent[0] and "day summary" not in sent[0].lower()
    assert p["mode"] == "signal" and p["last_trade_age_min"] == pytest.approx(1.0, abs=0.1)


def test_stale_quote_sends_nothing(run, capsys):
    _, sent = run(FakeKite(NOW.date(), NOW, last_trade_age_min=240), NOW, send_tg=True)
    assert sent == []
    assert "market closed or MCX holiday" in capsys.readouterr().out


def test_close_mode_has_levels_but_no_buy_cards(run, tmp_path):
    late = NOW.replace(hour=23, minute=58)
    p, sent = run(FakeKite(late.date(), late, last_trade_age_min=4), late, send_tg=True, save_json=True, close=True)
    assert len(sent) == 1 and "day summary" in sent[0].lower() and "BUY" not in sent[0]
    assert "not a trade signal" in sent[0] and "NEXT SESSION LEVELS" in sent[0]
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


class ReviewKite(FakeKite):
    """Option minute bars after the alert: rises to T2 (300 -> 450) for calls, falls to the stop for puts."""

    def historical_data(self, token, frm, to, interval):
        if interval != "minute":
            return super().historical_data(token, frm, to, interval)
        self.historical_calls.append(token)
        sym = next(i["tradingsymbol"] for i in self.inst if i["instrument_token"] == token)
        start = frm if isinstance(frm, datetime) else datetime.fromisoformat(str(frm))
        rows, px = [], 300.0
        for i in range(1, 120):
            px += 2.0 if sym.endswith("CE") else -1.0
            rows.append({"date": start + timedelta(minutes=i), "open": px, "high": px + 1, "low": px - 1, "close": px})
        return rows


def test_signal_is_logged_and_reviewed_at_session_close(run, tmp_path):
    kite = ReviewKite(NOW.date(), NOW, last_trade_age_min=1)
    p, sent = run(kite, NOW, send_tg=True)
    log = tmp_path / "logs" / "crude_alerts_20261216.jsonl"
    assert log.exists() and len(log.read_text().splitlines()) == 1
    cards = cma.load_alerts("2026-12-16")[0]["cards"]
    assert len(cards) == 1 and cards[0]["role"].startswith("PRIMARY ATM") and cards[0]["instrument_token"]

    late = NOW.replace(hour=23, minute=58)
    kite2 = ReviewKite(late.date(), late, last_trade_age_min=4)
    p2, sent2 = run(kite2, late, send_tg=True, close=True)
    msg = sent2[-1]
    assert "BUY" not in msg and "TARGET" in msg
    assert "19:30  buy" in msg and "20:45  exit" in msg            # 300 + 2/min, high +1: T2 450 after 75 min
    assert [r["outcome"] for r in p2["alert_review"]] == ["target"]
    assert p2["alert_review"][0]["pnl"] == pytest.approx((cards[0]["t2"] - cards[0]["ltp"]) * 100)


def test_close_review_says_when_there_were_no_alerts(run):
    late = NOW.replace(hour=23, minute=58)
    _, sent = run(FakeKite(late.date(), late, last_trade_age_min=4), late, send_tg=True, close=True)
    assert "No crude trade alerts today" in sent[-1]


def test_levels_only_run_sends_no_cards_and_logs_nothing(run, tmp_path):
    p, sent = run(FakeKite(NOW.date(), NOW, last_trade_age_min=1), NOW, send_tg=True, levels_only=True)
    assert len(sent) == 1 and "BUY" not in sent[0] and "LEVELS" in sent[0] and "17:30 and 19:30" in sent[0]
    assert p["mode"] == "levels" and not (tmp_path / "logs" / "crude_alerts_20261216.jsonl").exists()


def test_review_card_stop_first_and_open_at_close():
    sent_at = datetime(2026, 12, 16, 17, 30, tzinfo=IST)
    end = sent_at.replace(hour=23, minute=59)
    card = {"tradingsymbol": "X", "instrument_token": 1, "type": "PE", "strike": 7500, "ltp": 300.0,
            "sl": 246.0, "t1": 375.0, "t2": 450.0, "barrels_per_lot": 100}

    class K:
        def __init__(self, bars): self.bars = bars
        def historical_data(self, *a): return self.bars

    b = lambda m, lo, hi, c: {"date": datetime(2026, 12, 16, 17, 30) + timedelta(minutes=m), "low": lo, "high": hi, "close": c}
    r = cma.review_card(K([b(1, 240, 460, 300)]), card, sent_at, end)          # both touched in one bar: stop counts
    assert r["outcome"] == "stop" and r["pnl"] == pytest.approx(-5400) and r["exit_time"].strftime("%H:%M") == "17:31"
    r = cma.review_card(K([b(1, 290, 380, 370), b(2, 330, 340, 335)]), card, sent_at, end)
    assert r["outcome"] == "close" and r["t1_hit"] and r["pnl"] == pytest.approx(3500)
    text = cma.render_close_review([r])
    assert "SESSION CLOSE" in text and "17:31  T1 touched" in text and "17:32  exit" in text and "+₹3,500" in text


PLANS = [{"role": "PRIMARY ATM (BULLISH)", "tradingsymbol": "CRUDEOIL27JAN7500CE", "type": "CE", "ltp": 300.0, "sl": 246.0,
          "t1": 375.0, "t2": 450.0, "spread_pct": 0.3, "oi": 1000, "capital_1lot": 30000, "risk_1lot": 5400},
         {"role": "HIGH-DELTA ITM (BULLISH)", "tradingsymbol": "CRUDEOIL27JAN7450CE", "type": "CE", "ltp": 330.0, "sl": 283.8,
          "t1": 412.5, "t2": 495.0, "spread_pct": 0.3, "oi": 900, "capital_1lot": 33000, "risk_1lot": 4620},
         {"role": "REVERSAL HEDGE (ONLY ON VWAP BREAK)", "tradingsymbol": "CRUDEOIL27JAN7500PE", "type": "PE", "ltp": 290.0,
          "sl": 237.8, "t1": 362.5, "t2": 435.0, "spread_pct": 0.3, "oi": 1000, "capital_1lot": 29000, "risk_1lot": 5220}]
BASE = {"bias": "BULLISH", "future_ltp": 7510, "vwap": 7480, "rsi14": 60, "pcr": 1.0, "max_pain": 7500,
        "major_support": 7400, "major_resistance": 7600, "conviction": 90,
        "pivots": {"s2": 7300, "s1": 7400, "pivot": 7500, "r1": 7600, "r2": 7700}}


def test_strong_signal_sends_one_atm_card_only():
    text = cma.render_crude_signal(dict(BASE, tech_gap=85), "CRUDEOIL27JANFUT", 0.4, PLANS)
    assert "1️⃣" in text and "2️⃣" not in text and "7500CE" in text.replace(" ", "") and "7450" not in text


def test_weak_signal_sends_levels_and_says_why():
    text = cma.render_crude_signal(dict(BASE, tech_gap=60), "CRUDEOIL27JANFUT", 0.4, PLANS)
    assert "BUY" not in text and "NO NEW TRADE" in text and "weak signal" in text and "60 of 85" in text
    assert cma.card_plans(PLANS, "BULLISH", 60) == [] and len(cma.card_plans(PLANS, "BULLISH", 65)) == 1


def test_weak_signal_is_not_logged(tmp_path, monkeypatch):
    monkeypatch.setattr(cma, "ROOT", tmp_path)
    cma.record_alert("2026-12-16", NOW, "BULLISH", PLANS, tech_gap=40)
    assert cma.load_alerts("2026-12-16") == []
    cma.record_alert("2026-12-16", NOW, "BULLISH", PLANS, tech_gap=75)
    assert [c["tradingsymbol"] for c in cma.load_alerts("2026-12-16")[0]["cards"]] == ["CRUDEOIL27JAN7500CE"]


def test_payload_reports_tech_gap_without_pcr(run):
    p, _ = run(FakeKite(NOW.date(), NOW), NOW)
    assert 0 <= p["tech_gap"] <= 85 and p["strong_signal"] == (p["tech_gap"] > 60)


# ── 23-Dec-2026: a run without a buy card says so clearly and shows the earlier card ──
BEAR = dict(BASE, bias="BEARISH", future_ltp=7610, vwap=7673.6, ema9=7615.3, ema21=7630.4, ema50=7674.6, rsi14=60.4, tech_gap=55)
CARD = {"tradingsymbol": "CRUDEOIL27JAN7600PE", "instrument_token": 9, "type": "PE", "strike": 7600.0, "ltp": 297.5,
        "sl": 244.0, "t1": 371.9, "t2": 446.2, "barrels_per_lot": 100}


class BarKite:
    def __init__(self, bars):
        self.bars = bars

    def historical_data(self, *a):
        if self.bars is None:
            raise RuntimeError("down")
        t = datetime(2026, 12, 23, 17, 31)
        return [{"date": t + timedelta(minutes=i), "open": c, "high": h, "low": l, "close": c, "volume": 1}
                for i, (h, l, c) in enumerate(self.bars)]


def _open(bars):
    sent = datetime(2026, 12, 23, 17, 30, 3, tzinfo=IST)
    r = cma.review_card(BarKite(bars), CARD, sent, sent + timedelta(hours=2))
    return cma.render_crude_signal(BEAR, "CRUDEOIL27JANFUT", -3.03, PLANS, open_cards=[r])


def test_no_trade_names_the_disagreeing_indicator():
    assert cma.against_signal(BEAR) == ["RSI 60"]
    assert cma.against_signal(dict(BEAR, rsi14=50)) == ["RSI 50 (neutral)"]
    assert cma.against_signal(dict(BEAR, rsi14=30)) == []
    assert cma.against_signal(BASE) == []


def test_no_trade_shows_earlier_card_still_open():
    text = _open([(300, 290, 295), (299, 288, 291)])
    assert "still open" in text and "₹291.0" in text and "₹650" in text and "SL ₹244.0" in text and "BUY" not in text


def test_no_trade_shows_earlier_card_stopped_or_target_or_no_data():
    assert "STOP LOSS at 17:31" in _open([(300, 240, 250)])
    assert "TARGET at 17:32" in _open([(380, 290, 370), (450, 360, 440)])
    assert "price not available" in _open(None)


def test_neutral_says_no_new_trade():
    assert "NO NEW TRADE" in cma.render_crude_signal(dict(BEAR, bias="NEUTRAL", tech_gap=0), "CRUDEOIL27JANFUT", 0, PLANS)


def test_strong_and_levels_messages_have_no_no_trade_block():
    assert "NO NEW TRADE" not in cma.render_crude_signal(dict(BASE, tech_gap=85), "CRUDEOIL27JANFUT", 0.4, PLANS)
    assert "NO NEW TRADE" not in cma.render_crude_signal(BEAR, "CRUDEOIL27JANFUT", 0.4, PLANS, levels_only=True)


def test_earlier_cards_never_breaks_the_alert(monkeypatch):
    monkeypatch.setattr(cma, "load_alerts", lambda d: [{"sent_at": "bad", "cards": [CARD]}])
    assert cma.earlier_cards(BarKite([]), "2026-12-23", NOW) == []


class DayBarKite(FakeKite):
    """22-Dec closed at 7848; 23-Dec ran 7513-7843. Near midnight Kite already reports 23-Dec's own close."""

    def historical_data(self, token, frm, to, interval):
        if interval != "day":
            return super().historical_data(token, frm, to, interval)
        return [{"date": datetime(2026, 12, 15, tzinfo=IST), "open": 7566, "high": 7928.0, "low": 7544.0, "close": 7848.0},
                {"date": datetime(2026, 12, 16, tzinfo=IST), "open": 7836, "high": 7540.0, "low": 7440.0, "close": 7500.0}]


def test_change_is_measured_from_the_previous_session(run):
    p, _ = run(DayBarKite(NOW.date(), NOW), NOW, close=True)
    assert p["future_change_pct"] == pytest.approx((7500 - 7848) / 7848 * 100, abs=0.01)


def test_daytime_pivots_use_the_previous_session_and_close_mode_uses_today(run):
    p, _ = run(DayBarKite(NOW.date(), NOW), NOW)
    assert p["pivots"]["pivot"] == pytest.approx((7928 + 7544 + 7848) / 3, abs=0.1)
    p, _ = run(DayBarKite(NOW.date(), NOW), NOW, close=True)
    assert p["pivots"]["pivot"] == pytest.approx((7540 + 7440 + 7500) / 3, abs=0.1)
