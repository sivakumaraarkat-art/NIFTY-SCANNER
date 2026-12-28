from datetime import date, datetime, timedelta

import pytest

import src.scanners.rejected_trade_record as m

DAY = date(2026, 12, 28)
LOG = """📊 [DAILY TRADING DISCIPLINE STATUS]
🛡️  [ANTI-FAKE NEWS] Rejected KALYANKJIL: Single unverified source (feeds.feedburner.com). Requires Tier-1 media or 2+ independent sources.
🛡️ [MIN MOVE] Skipped, moved less than 4% in the trade's direction: VEDL, M&M, BAJAJ-AUTO
   🟢 BULLISH (Targeting CE): YESBANK, HAL
   🔴 BEARISH (Targeting PE): SYRMA, KEI
⚠️ SKIPPED: YESBANK spot price too low (₹20.60 < ₹60.00). High volatility/trap risk.
⚠️ SKIPPED: SYRMA SYRMA26DEC1580PE bid-ask spread too wide (4.6% > 2.5%). Slippage risk.
🛡️ EXTREME IV FILTER: Skipping KEI PE - IV 52.0% exceeds 45% hard cap
✅ Execution log saved: /home/ubuntu/logs/intraday_scan_powerful_sl_20261228_105012.json
   ⏭️ Stock BTST is CE only (10-year test: stock PE lost money). Skipped bearish: BANKINDIA, MCX
🛡️ Index Filter: Skipping NIFTY BTST - no clear trend into the close.
⚠️ SKIPPED: BIOCON BIOCON27JAN430CE one lot risks ₹13,650 on a 40% overnight gap (> ₹10,000 budget).
✅ Execution log saved: /home/ubuntu/logs/btst_options_scan_powerful_sl_20261228_150015.json
"""


def bars(day, rows):
    """rows: (HH:MM, open, high, low, close, volume)"""
    return [dict(date=datetime.combine(day, datetime.strptime(t, "%H:%M").time()), open=o, high=h, low=lo, close=c, volume=v)
            for t, o, h, lo, c, v in rows]


class Prices:
    def __init__(self, data):
        self.data = data

    def minutes(self, key, day):
        return self.data.get((key, day), [])

    def previous_close(self, key, day):
        return 420.0


def test_log_gives_rule_side_and_contract_for_every_stock():
    a, b = m.read_log(LOG)
    r = a["rejected"]
    assert (a["kind"], a["when"]) == ("intraday", datetime(2026, 12, 28, 10, 50, 12))
    assert {s: x["rule"] for s, x in r.items()} == {
        "KALYANKJIL": "news not confirmed", "VEDL": "stock moved too little", "M&M": "stock moved too little",
        "BAJAJ-AUTO": "stock moved too little", "YESBANK": "share price too low", "SYRMA": "price gap too wide",
        "KEI": "volatility too high", "HAL": "low score or trade limit"}
    assert r["SYRMA"]["contract"] == "SYRMA26DEC1580PE" and r["SYRMA"]["side"] == "PE" and r["YESBANK"]["side"] == "CE"
    assert b["kind"] == "btst" and set(b["rejected"]) == {"BANKINDIA", "MCX", "BIOCON"}      # index left out


def test_an_unfinished_scan_does_not_leak_into_the_next_one():
    broken = "📊 [DAILY TRADING DISCIPLINE STATUS]\n⚠️ SKIPPED: OLD spot price too low (₹1 < ₹60)\n"
    assert "OLD" not in m.read_log(broken + LOG)[0]["rejected"]


def test_a_stock_that_became_a_trade_is_not_a_rejection(tmp_path):
    scans = m.read_log(LOG)[:1]
    f = tmp_path / scans[0]["file"]
    f.write_text('{"candidates": [{"symbol": "HAL"}]}', encoding="utf-8")
    assert "HAL" not in {r["symbol"] for r in m.new_rows(scans, tmp_path)}
    f.unlink()          # scan file missing: we cannot know, so leave it out
    assert "HAL" not in {r["symbol"] for r in m.new_rows(scans, tmp_path)}


@pytest.mark.parametrize("rows, why, price", [
    ([("10:51", 100, 101, 85, 90, 5)], "stop", 88),
    ([("10:51", 100, 160, 80, 90, 5)], "stop", 88),                                     # both touched: stop first
    ([("10:51", 100, 101, 99, 100, 5), ("10:52", 80, 81, 79, 80, 5)], "stop", 80),      # opened below the stop
    ([("10:51", 100, 160, 99, 150, 5)], "target", 150),
    ([("10:51", 100, 101, 99, 100, 5), ("12:21", 100, 102, 99, 101, 5), ("15:25", 140, 141, 139, 140, 5)], "90-minute stop", 101),
    ([("10:51", 100, 101, 99, 100, 5), ("12:21", 110, 112, 109, 111, 5), ("15:25", 140, 141, 139, 140, 5)], "15:25 exit", 140),
])
def test_intraday_exit_follows_the_live_rules(rows, why, price):
    got = m.follow_intraday(bars(DAY, rows), 0, 100.0, 88.0, 150.0)
    assert (got[2], got[1]) == (why, price)


def test_entry_waits_for_a_real_trade_but_not_long():
    b = bars(DAY, [("10:50", 1, 1, 1, 1, 9), ("10:51", 1, 1, 1, 1, 0), ("10:52", 1, 1, 1, 1, 7)])
    assert m.first_trade_after(b, datetime(2026, 12, 28, 10, 50, 12)) == 2
    assert m.first_trade_after(bars(DAY, [("10:57", 1, 1, 1, 1, 9)]), datetime(2026, 12, 28, 10, 50, 12)) is None


def test_btst_waits_for_the_next_open_and_a_second_run_changes_nothing(tmp_path):
    nxt = DAY + timedelta(days=1)
    c = dict(name="BIOCON", tradingsymbol="BIOCON27JAN430CE", instrument_type="CE", expiry=date(2027, 1, 27), strike=430.0, lot_size=2500)
    data = {("NSE:BIOCON", DAY): bars(DAY, [("15:00", 430, 430, 430, 430, 9)]),
            ("NFO:BIOCON27JAN430CE", DAY): bars(DAY, [("15:01", 10, 10, 10, 10, 9)])}
    scans = [s for s in m.read_log(LOG) if s["kind"] == "btst"]
    scans[0]["rejected"] = {"BIOCON": scans[0]["rejected"]["BIOCON"]}
    out = tmp_path / "r.csv"
    m.update(out, scans, tmp_path, [c], Prices(data), datetime(2026, 12, 28, 16, 10))
    assert m.load(out)[0]["status"] == "waiting"
    data["NFO:BIOCON27JAN430CE", nxt] = bars(nxt, [("09:15", 12, 13, 11, 12, 9)])
    m.update(out, scans, tmp_path, [c], Prices(data), datetime(2026, 12, 29, 16, 10))
    r = m.load(out)
    assert len(r) == 1 and r[0]["status"] == "done" and r[0]["exit_reason"] == "next open"
    assert (float(r[0]["entry"]), float(r[0]["exit"])) == (10.05, 11.94)
    first = out.read_text(encoding="utf-8")
    m.update(out, scans, tmp_path, [c], Prices({}), datetime(2026, 12, 30, 16, 10))
    assert out.read_text(encoding="utf-8") == first


def test_nothing_is_priced_before_the_market_closes(tmp_path):
    m.update(tmp_path / "r.csv", m.read_log(LOG), tmp_path, [], Prices({}), datetime(2026, 12, 28, 12, 0))
    assert {r["status"] for r in m.load(tmp_path / "r.csv")} == {""}


def test_report_counts_a_stock_once_a_day_and_says_when_cases_are_too_few():
    row = dict(status="done", kind="intraday", rule="price gap too wide", symbol="SYRMA", side="PE", date="2026-12-28")
    text = m.report([{**row, "net_1_lot": "100"}, {**row, "net_1_lot": "999"}])
    assert "too few" in text and " 1     1" in text and "999" not in text


def test_direction_comes_from_the_news_file_the_scan_used(tmp_path):
    def news(stamp, sentiment):
        (tmp_path / f"news_scan_twitter_{stamp}_000001.json").write_text(
            '{"data": {"VEDL": {"sentiment": "%s"}}}' % sentiment, encoding="utf-8")
    news("20261228_094524", "🟢 BULLISH")
    news("20261228_114545", "🔴 BEARISH")       # written after the scan
    rows = {r["symbol"]: r["side"] for r in m.new_rows(m.read_log(LOG)[:1], tmp_path)}
    assert rows["VEDL"] == "CE" and rows["M&M"] == "" and rows["SYRMA"] == "PE"


def test_a_refused_price_request_is_tried_again(monkeypatch):
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    calls = []

    class Kite:
        def ltp(self, keys):
            return {keys[0]: {"instrument_token": 7}}

        def historical_data(self, *args):
            calls.append(args)
            if len(calls) < 3:
                raise RuntimeError("Too many requests")
            return [{"close": 2900.0}]

    prices = m.KitePrices(Kite())
    assert prices.previous_close("NSE:BOSCHLTD", DAY) == 2900.0 and len(calls) == 3
    prices.previous_close("NSE:BOSCHLTD", DAY)
    assert len(calls) == 3          # remembered, not asked again
