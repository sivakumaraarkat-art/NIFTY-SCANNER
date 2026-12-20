import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import guard_core as gc


def bars(prices, vol=1000):
    d0 = datetime(2026, 1, 1)
    return [{"date": d0 + timedelta(days=i), "open": p, "high": p * 1.01, "low": p * 0.99, "close": p, "volume": vol}
            for i, p in enumerate(prices)]


def ind_for(prices):
    return gc.compute_indicators(bars(prices))


# ── indicators ──────────────────────────────────────────────
def test_needs_30_bars_and_200_for_ema200():
    assert gc.compute_indicators(bars([100] * 29)) is None
    i = ind_for([100] * 150)
    assert i is not None and i["ema200"] != i["ema200"]          # NaN with < 200 bars
    assert ind_for([100] * 250)["ema200"] == pytest.approx(100)


# ── classification ──────────────────────────────────────────
def test_long_downtrend_with_big_loss_is_deep_loss_not_peak_sell():
    prices = [100 - i * 0.3 for i in range(300)]                 # 100 -> 10
    i = ind_for(prices)
    s = gc.update_stop(i, None)
    assert gc.classify(i, s, pnl_pct=-85) == "DEEP_LOSS"
    assert gc.classify(i, s, pnl_pct=-10) == "DOWNTREND"


def test_steady_uptrend_is_hold():
    i = ind_for([100 + i * 0.1 for i in range(300)])
    assert gc.classify(i, gc.update_stop(i, None), pnl_pct=5) == "HOLD"


def test_near_peak_only_when_close_to_52w_high_and_stretched():
    prices = [100] * 250 + [100 + 3 * k for k in range(1, 26)]   # sharp run to 175
    i = ind_for(prices)
    assert gc.classify(i, gc.update_stop(i, None), 40) == "NEAR_PEAK"


def test_below_50dma_but_above_200dma_is_weak():
    prices = [50 + i * 0.25 for i in range(260)] + [113 - k for k in range(1, 15)]
    i = ind_for(prices)
    assert i["close"] < i["ema50"] and i["close"] > i["ema200"]
    assert gc.classify(i, gc.update_stop(i, None), 0) == "WEAK"


# ── stop ledger ─────────────────────────────────────────────
def test_stop_only_moves_up_while_above():
    i = {"high_close_60d": 120.0, "atr": 4.0, "close": 118.0}
    first = gc.update_stop(i, None)
    assert first["stop"] == 110.0 and not first["fresh_break"]
    lower = gc.update_stop({"high_close_60d": 115.0, "atr": 4.0, "close": 112.0}, first)
    assert lower["stop"] == 110.0                                # candidate 105 ignored
    higher = gc.update_stop({"high_close_60d": 130.0, "atr": 4.0, "close": 128.0}, lower)
    assert higher["stop"] == 120.0


def test_fresh_break_reported_once_then_rearmed():
    prev = {"stop": 110.0, "last_close": 115.0}
    br = gc.update_stop({"high_close_60d": 120.0, "atr": 6.0, "close": 105.0}, prev)
    assert br["fresh_break"] and br["broken_stop"] == 110.0 and br["stop"] == 90.0   # 105 - 2.5*6
    again = gc.update_stop({"high_close_60d": 120.0, "atr": 6.0, "close": 100.0}, {**br, "last_close": 105.0})
    assert again["fresh_break"] is False                         # already below the re-armed stop


def test_new_holding_already_below_level_gets_stop_below_price():
    s = gc.update_stop({"high_close_60d": 600.0, "atr": 10.0, "close": 531.0}, None)   # VTL-like case
    assert s["stop"] == 506.0 and s["stop"] < 531.0


def test_falling_stock_does_not_break_every_day():
    led, breaks, price = None, 0, 100.0
    for day in range(40):
        price *= 0.99
        led = gc.update_stop({"high_close_60d": 100.0, "atr": 2.0, "close": price}, led)
        breaks += led["fresh_break"]
    assert breaks <= 3                                          # one per 2.5 x ATR fall, not daily


def test_stop_hit_wins_over_trend():
    i = ind_for([100 + i * 0.1 for i in range(300)])
    assert gc.classify(i, {"fresh_break": True}, 10) == "STOP_HIT"


# ── what-if (info only) ─────────────────────────────────────
def test_what_if_respects_cap():
    w = gc.what_if_add(held_qty=100, avg_price=50, ltp=20, portfolio_value=100_000)
    assert w["position_pct"] == 2.0 and w["room_qty"] == 150 and w["room_value"] == 3000
    assert w["new_avg"] == pytest.approx((100 * 50 + 150 * 20) / 250)
    full = gc.what_if_add(held_qty=500, avg_price=50, ltp=20, portfolio_value=100_000)
    assert full["room_qty"] == 0 and full["new_avg"] == 50


# ── news ────────────────────────────────────────────────────
TODAY = date(2026, 12, 20)


@pytest.mark.parametrize("title", [
    "Electrosteel Castings Q1FY27 PAT drops 46% as margins expand to 9.5%",        # seen 19-Dec
    "Suzlon Energy net profit falls 6% in Q1 FY27 despite record deliveries",
    "Suzlon Energy to attend investor conferences from Aug 19 to Sep 1",
    "ITC Hotels plans Hong Kong investor meeting on September 24",
    "PCBL Chemical Q2FY27 results: EBITDA up 12% to ₹310 crore",
    "ASHOKLEY Share Price Today - Ashok Leyland on NSE/BSE",
    "GTL Infrastructure Limited Stock Price Prediction: Today, Tomorrow, Next Week",
    "Happiest Minds Trader Analysis | StockIQ",
    "SUZLON ENERGY LIMITED Option Chain - Live Data",
    "Gtl Infrastructure Stock Price Forecast. Should You Buy GTLINFRA.NS?",
    "87 Best Penny Stocks Under 5 Rs In India For December 2026",
    "Standard Capital Markets (BSE:511700) - Stock Analysis",
])
def test_stale_or_junk_headlines_dropped(title):
    assert gc.keep_headline(title, TODAY) is False


@pytest.mark.parametrize("title", [
    "Ashok Leyland sets up Indonesia subsidiary to expand commercial vehicle business",
    "Upcoming dividend this week, Dec 21-25: PSU GAIL to reward investors",
    "Indian Oil board meet next week on interim dividend",
    "Q3FY27 results preview: what to expect from Coal India",
])
def test_fresh_headlines_kept(title):
    assert gc.keep_headline(title, TODAY) is True


def test_news_tags():
    assert "results/board meeting" in gc.news_tags("Indian Oil board meeting on 23 December to consider results")
    assert "risk" in gc.news_tags("Hacktivist group claims 8 TB breach of Coal India")
    assert "corporate action" in gc.news_tags("GAIL dividend record date December 22")


def test_company_query_name():
    assert gc.company_query_name("GAIL", {"GAIL": "GAIL India"}) == "GAIL India"
    assert gc.company_query_name("GODFRYPHLP", {}, "GODFREY PHILLIPS INDIA LT") == "Godfrey Phillips India"
    assert gc.company_query_name("XYZ", {}, "") == "XYZ"


# ── telegram text ───────────────────────────────────────────
def test_summary_groups_by_status_and_lists_skipped():
    rs = [{"symbol": "AAA", "decision_type": "HOLD", "ltp": 100.0, "pnl_pct": 5.0, "stop": 90.0},
          {"symbol": "BBB", "decision_type": "DEEP_LOSS", "ltp": 10.0, "pnl_pct": -70.0, "stop": 14.0}]
    text = "\n".join(gc.summary_lines(rs, ["MAHACORP"]))
    assert text.index("DEEP LOSS") < text.index("HOLD")
    assert "🛑 ₹14.00 <i>(+40%)</i>" in text and "MAHACORP" in text


def test_chunking_keeps_every_line_under_limit():
    msgs = gc.chunk_message("HEADER\nsecond", [f"line {i} " + "x" * 80 for i in range(200)], limit=1000)
    assert len(msgs) > 1 and all(len(m) <= 1000 for m in msgs)
    assert sum(m.count("line ") for m in msgs) == 200


@pytest.mark.parametrize("title, name, sym, want", [
    ("Ashok Leyland sets up Indonesia subsidiary", "Ashok Leyland", "ASHOKLEY", True),
    ("Ashok Kumar named CEO of XYZ", "Ashok Leyland", "ASHOKLEY", False),
    ("Hacktivist group claims 8 TB breach of Coal India", "Coal India", "COALINDIA", True),
    ("Asansol coal mine blast: 50 dead", "Coal India", "COALINDIA", False),
    ("Happiest Minds gets CCI approval", "Happiest Minds", "HAPPSTMNDS", True),
    ("Kaustubh+kulkarni+head+of+asia+south | Tag | hr", "PCBL", "PCBL", False),
    ("PCBL Chemical shares rise 4%", "PCBL", "PCBL", True),
    ("METALIC TECHNOFORGE LTD Share Price", "Electrosteel Castings", "ELECTCAST", False),
    ("One Holiday, A Thousand Stories: Why Christmas Is Becoming About Experiences", "Imagicaaworld Entertainment", "IMAGICAA", False),
    ("Imagicaaworld Entertainment Q3 footfalls rise", "Imagicaaworld Entertainment", "IMAGICAA", True),
    ("Indian Oil board to consider interim dividend", "Indian Oil Corporation", "IOC", True),
    ("Indian stocks rally on FII buying", "Indian Oil Corporation", "IOC", False),
    ("IRB Infrastructure toll revenue rises 17%", "IRB Infra", "IRB", True),
    ("ECOS (India) Mobility shares fall", "ECOS", "ECOSMOBLTY", True),
    ("Startup ecosystem gets a boost", "ECOS", "ECOSMOBLTY", False),
    ("Lodha Developers pre-sales rise", "Lodha Developers", "LODHA", True),
    ("Zomato bikes may get yellow number plates in Maharashtra", "Maharashtra Corporation", "MAHACORP", False),
    ("BOK Expands Regional Statistics Service on ECOS", "ECOS (India)", "ECOSMOBLTY", False),
    ("ECOS (India) Mobility Q3 profit up", "ECOS (India)", "ECOSMOBLTY", True),
])
def test_headline_must_name_the_company(title, name, sym, want):
    assert gc.mentions_company(title, name, sym) is want
