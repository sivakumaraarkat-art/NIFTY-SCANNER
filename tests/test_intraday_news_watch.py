"""The hourly stock watch: 2 stocks at most, score 85+, fresh news, price agreeing, never a paper trade."""
from datetime import date, datetime, timedelta

from src.scanners import intraday_news_watch as W

FO = {"AAA", "BBB", "CCC", "DDD", "EEE", "NIFTY"}


def news(sym, side="BULLISH", score=90, age=1.0):
    return (sym, side, score, {"age_hours": age, "headline": f"{sym} <news> & more", "sources": "x"})


def quote(ltp, vwap=None, high=110.0, low=90.0):
    return {"last_price": ltp, "average_price": ltp * 0.995 if vwap is None and ltp > 100 else ltp * 1.005 if vwap is None else vwap,
            "ohlc": {"close": 100.0, "high": high, "low": low}}


def test_score_85_passes_and_84_does_not():
    got, _ = W.pick([news("AAA", score=85), news("BBB", score=84)], {"NSE:AAA": quote(102), "NSE:BBB": quote(102)}, FO)
    assert [c["symbol"] for c in got] == ["AAA"]


def test_best_two_by_score_then_fresher_news():
    q = {f"NSE:{s}": quote(102) for s in ("AAA", "BBB", "CCC")}
    got, _ = W.pick([news("AAA", score=88), news("BBB", score=93, age=5), news("CCC", score=93, age=0.5)], q, FO)
    assert [c["symbol"] for c in got] == ["CCC", "BBB"]


def test_price_must_agree_with_the_news():
    n = [news("AAA"), news("BBB", "BEARISH"), news("CCC"), news("DDD", "BEARISH"), news("EEE", age=13)]
    q = {"NSE:AAA": quote(98), "NSE:BBB": quote(97), "NSE:CCC": quote(101, vwap=102), "NSE:EEE": quote(105)}
    got, out = W.pick(n, q, FO)
    assert [(c["symbol"], c["side"]) for c in got] == [("BBB", "DOWN")]
    assert [s for s, _ in out] == ["AAA", "CCC", "DDD", "EEE"]


def test_stocks_without_options_and_indexes_are_ignored():
    assert W.pick([news("ZZZ"), news("NIFTY")], {"NSE:ZZZ": quote(105), "NSE:NIFTY": quote(105)}, FO) == ([], [])


def test_missing_average_price_is_worked_out_from_candles():
    q = {"NSE:AAA": quote(102, vwap=0)}
    assert W.pick([news("AAA")], q, FO, vwap_of=lambda _: 103)[0] == []
    assert W.pick([news("AAA")], q, FO, vwap_of=lambda _: 101)[0][0]["vwap"] == 101


def test_message_says_watch_only_and_escapes_headlines():
    got, _ = W.pick([news("AAA")], {"NSE:AAA": quote(102)}, FO)
    got[0]["option_note"] = "no good option found"
    text = W.render(got, [], datetime(2026, 12, 31, 13, 22))
    assert "NOT A TRADE" in text and "Watch only" in text and "&lt;news&gt; &amp; more" in text
    assert "No stock passed" in W.render([], [("BBB", "no live price")], datetime(2026, 12, 31, 13, 22))


def _run(monkeypatch, tmp_path, argv, kite):
    sent = []
    from telegram_alerts import options_alert_sender as T
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "news_scan_x.json").write_text("{}")
    monkeypatch.setattr(W, "ROOT", tmp_path)
    monkeypatch.setattr(T, "_send_tg", lambda t: sent.append(t) or True)
    monkeypatch.setattr(W.scan, "is_trading_day", lambda: True)
    monkeypatch.setattr(W.scan, "is_market_hours", lambda: True)
    monkeypatch.setattr(W.scan, "ensure_fresh_news_scanner", lambda *a, **k: None)
    monkeypatch.setattr(W.scan, "get_latest_news_symbols", lambda d: [news("AAA")])
    monkeypatch.setattr(W.scan, "get_live_market_movers", lambda *a, **k: [])
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    monkeypatch.setattr(W.provider, "get_kite_client", lambda: kite)
    monkeypatch.setattr(W.provider, "get_nfo_instruments", lambda k: [{"name": "AAA", "segment": "NFO-FUT"}])
    monkeypatch.setattr(W.provider, "resolve_option_candidate", lambda *a, **k: None)
    monkeypatch.setattr(W.sys, "argv", ["watch", *argv])
    return W.main(), sent, sorted(p.name for p in (tmp_path / "logs").iterdir())


class Kite:
    def quote(self, keys):
        return {k: quote(102) for k in keys}


def test_run_sends_and_saves_only_a_watch_file(monkeypatch, tmp_path):
    code, sent, files = _run(monkeypatch, tmp_path, [], Kite())
    assert code == 0 and len(sent) == 1 and "AAA" in sent[0]
    assert len(files) == 2 and files[1].startswith("watch_only_")
    assert not any(f.startswith("intraday_scan") for f in files)


def test_dry_run_sends_and_saves_nothing(monkeypatch, tmp_path):
    code, sent, files = _run(monkeypatch, tmp_path, ["--dry-run"], Kite())
    assert code == 0 and sent == [] and files == ["news_scan_x.json"]


def test_no_login_is_reported_not_hidden(monkeypatch, tmp_path):
    _, sent, _ = _run(monkeypatch, tmp_path, [], None)
    assert "check failed" in sent[0]


def mover(sym, side="BULLISH", score=95):
    return (sym, side, score, {"move_pct": 5.0})


def test_heavy_volume_lets_a_strong_chart_in_without_news():
    q = {f"NSE:{s}": quote(105) for s in ("AAA", "BBB", "CCC")}
    got, out = W.combine([], [mover("AAA"), mover("BBB"), mover("CCC", score=84)], q, {"AAA": 2.0, "BBB": 1.9, "CCC": 9}, set())
    assert [(c["symbol"], c["reasons"]) for c in got] == [("AAA", ["chart", "volume"])]
    assert out == [("BBB", "strong chart, but volume is only 1.9x normal")]


def test_more_reasons_come_first_and_both_doors_add_five():
    q = {f"NSE:{s}": quote(105) for s in ("AAA", "BBB", "CCC")}
    on_news, _ = W.pick([news("AAA", score=98), news("BBB", score=86)], q, FO, max_picks=99)
    got, _ = W.combine(on_news, [mover("BBB", score=88), mover("CCC", score=96)], q, {"BBB": 3, "CCC": 4}, set())
    assert [(c["symbol"], c["score"]) for c in got] == [("BBB", 93), ("CCC", 96)]


def test_chart_pick_is_dropped_when_fresh_news_disagrees():
    assert W.combine([], [mover("AAA")], {"NSE:AAA": quote(105)}, {"AAA": 5}, {"AAA"}) == ([], [])


def test_volume_is_compared_with_the_same_time_of_day():
    t, rows = date(2026, 12, 31), []
    for back in range(1, 8):
        d = datetime(2026, 12, 31, 9, 15) - timedelta(days=back)
        rows += [{"date": d, "volume": 100}, {"date": d + timedelta(hours=4), "volume": 9000}]
    assert W.volume_x(rows + [{"date": datetime(2026, 12, 31, 9, 15), "volume": 250}], t) == 2.5
    assert W.volume_x(rows, t) == 0.0


def test_chart_door_needs_nifty_room_and_a_normal_price():
    up, down = mover("AAA"), mover("AAA", "BEARISH")
    assert W.chart_problem(up, quote(105), 0.4) == "" and W.chart_problem(down, quote(95), -0.4) == ""
    assert "NIFTY" in W.chart_problem(up, quote(105), -0.4) and "NIFTY" in W.chart_problem(down, quote(95), 0.4)
    assert "day's high" in W.chart_problem(up, quote(105, high=105.1), 0.4)
    assert "too far" in W.chart_problem(up, quote(105, vwap=102), 0.4)
    assert "under" in W.chart_problem(up, quote(55, vwap=55), 0.4)


def test_news_door_skips_stretched_and_cheap_stocks():
    n = [news("AAA"), news("BBB")]
    got, out = W.pick(n, {"NSE:AAA": quote(105, vwap=102), "NSE:BBB": {"last_price": 21, "ohlc": {"close": 20}}}, FO)
    assert got == [] and [s for s, _ in out] == ["AAA", "BBB"]


def test_old_news_does_not_stop_the_chart_door(monkeypatch, tmp_path):
    import os
    _, sent, _ = _run(monkeypatch, tmp_path, ["--dry-run"], Kite())
    os.utime(tmp_path / "logs" / "news_scan_x.json", (1, 1))
    monkeypatch.setattr(W.sys, "argv", ["watch"])
    assert W.main() == 0 and "only charts and volume" in sent[0]
