import json
from datetime import date, datetime

import pytest

import src.scanners.old_plan_paper as m
import src.scanners.rejected_trade_record as rec

DAY = date(2026, 12, 28)


def bars(rows):
    return [dict(date=datetime.combine(DAY, datetime.strptime(t, "%H:%M").time()), open=o, high=h, low=lo, close=c, volume=v)
            for t, o, h, lo, c, v in rows]


def test_movers_use_only_candles_before_the_scan():
    up = bars([("09:49", 100, 102, 99, 102, 9), ("09:50", 102, 102, 80, 80, 9)])        # falls after the scan
    small = bars([("09:49", 100, 100.5, 99, 100.5, 9)])
    down = bars([("09:49", 100, 100, 97, 97, 9)])
    cheap = bars([("09:49", 30, 33, 30, 33, 9)])
    got = m.movers({"UP": (up, 100), "SMALL": (small, 100), "DOWN": (down, 100), "CHEAP": (cheap, 30)}, datetime(2026, 12, 28, 9, 50))
    assert got == [("UP", "CE", 80, "mover"), ("DOWN", "PE", 85, "mover")]


def test_news_comes_first_and_three_of_each_side():
    c = [(f"N{i}", "CE", 60, "news") for i in range(2)] + [(f"M{i}", "CE", 85, "mover") for i in range(3)] + [("P", "PE", 95, "mover"), ("Q", "PE", 80, "mover")]
    assert [x[0] for x in m.choose(c)] == ["N0", "N1", "M0", "P", "Q"]
    assert len(m.choose([(f"M{i}", "CE", 80, "mover") for i in range(9)])) == 6      # only one side: filled up to 6


def test_news_file_before_the_scan(tmp_path):
    def news(stamp, data):
        (tmp_path / f"news_scan_twitter_{stamp}_1.json").write_text(json.dumps({"data": data}), encoding="utf-8")
    news("20261228_094524", {"A": {"sentiment": "BULLISH", "avg_score": 75}, "B": {"sentiment": "BEARISH", "avg_score": 10}, "C": {"sentiment": "NEUTRAL"}})
    news("20261228_104524", {"Z": {"sentiment": "BULLISH"}})
    assert m.news_picks(tmp_path, datetime(2026, 12, 28, 9, 50)) == [("B", "PE", 90, "news"), ("A", "CE", 75, "news")]


def test_stop_is_never_more_than_20_percent():
    assert m.old_stop(10, 0.5, 0.45, 1, 1) == 8.0
    assert m.old_stop(100, 0.5, 0.15, 0, 0) == 91.0


@pytest.mark.parametrize("rows, why, price", [
    ([("09:51", 10, 11, 7, 9, 5)], "stop", 8), ([("09:51", 10, 10.9, 9, 10.5, 5)], "target", 10.8),
    ([("09:51", 10, 10.1, 9, 10, 5), ("15:25", 9.5, 9.6, 9.4, 9.5, 5)], "15:25 exit", 9.5)])
def test_exit(rows, why, price):
    got = m.follow(bars(rows), 0, 8, 10.8)
    assert (got[2], got[1]) == (why, price)


class Prices:
    def __init__(self, data):
        self.data = data

    def minutes(self, key, day):
        if key not in self.data:
            raise RuntimeError("no price")
        return self.data[key]

    def previous_close(self, key, day):
        return 100.0


INS = [dict(name="UP", tradingsymbol=f"UP26DEC{k}CE", instrument_type="CE", expiry=date(2026, 12, 29), strike=float(k), lot_size=100, segment="NFO-OPT")
       for k in (100, 105)] + [dict(name="UP", tradingsymbol="UP26DECFUT", instrument_type="FUT", expiry=date(2026, 12, 29), strike=0.0, lot_size=100, segment="NFO-FUT")]


def test_a_full_day_buys_an_option_once_and_counts_costs(tmp_path):
    stock = bars([("09:49", 100, 104, 100, 104, 9)] + [(f"{h}:49", 104, 104, 104, 104, 9) for h in range(10, 15)])
    option = bars([("09:51", 10, 10.2, 9.9, 10, 9), ("09:52", 10, 11, 10, 11, 9), ("10:51", 11, 11, 11, 11, 9)])
    rows = m.run_day(DAY, INS, Prices({"NSE:UP": stock, "NFO:UP26DEC105CE": option}), tmp_path)
    assert len(rows) == 1
    r = rows[0]
    assert (r["contract"], r["entry"], r["exit"], r["exit_reason"]) == ("UP26DEC105CE", 10.05, 10.75, "target")
    assert 0 < r["net"] < (10.75 - 10.05) * r["lots"] * 100        # charges taken off
    rec.save(tmp_path / "o.csv", rows, m.FIELDS)
    assert "+" in m.report(rec.load(tmp_path / "o.csv"), {}).splitlines()[2]


def test_a_day_with_many_missing_prices_is_not_recorded(tmp_path):
    with pytest.raises(RuntimeError):
        m.run_day(DAY, INS, Prices({}), tmp_path)
