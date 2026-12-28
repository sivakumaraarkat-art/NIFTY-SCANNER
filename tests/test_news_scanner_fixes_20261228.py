"""News scanner fixes 28-Dec-2026. Headlines are real ones from the VM logs of 21-28 Dec 2026."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import src.scanners.news_scanner_with_twitter as n

NOW = datetime(2026, 12, 28, 5, 0, tzinfo=timezone.utc)


def item(symbol, title, sentiment=None, hours=1.0):
    s = sentiment or n.symbol_sentiment(title, symbol)
    return n.NewsItem("t", title, "", datetime.now(timezone.utc) - timedelta(hours=hours), s, symbol,
                      n.calculate_news_score(s, hours))


@pytest.mark.parametrize("headline", [
    "Vedanta Aluminium Metal share buyback: Last day to buy for eligibility today; record date on December 29",
    "Vedanta Oil and Gas shares: Anil Agarwal-owned stock crashes 6%; opportunity to buy or wait for more dip? Experts' views",
    "Vedanta Iron And Steel Merger Timeline: Key Dates, Approvals and What Happens Next",
    "South Indian Bank share price crash: Bank stock down 5% - Buying opportunity or value trap? Check technical targets",
])
def test_other_companies_are_not_given_to_vedl_or_indianb(headline):
    assert n.match_symbols(headline) == []


def test_the_real_companies_still_match():
    assert n.match_symbols("Vedanta In Talks With Odisha To Buy Bauxite At Current Rates") == ["VEDL"]
    assert n.match_symbols("Indian Bank restores internet banking after bot-based attacks target platform") == ["INDIANB"]


def test_vi_news_goes_to_idea_not_airtel():
    t = "Vi stock down for 4th month; Airtel at 100-day EMA; what changed on charts?"
    assert set(n.match_symbols(t)) == {"IDEA", "BHARTIARTL"}
    assert n.symbol_sentiment(t, "IDEA") == "bearish"
    assert n.symbol_sentiment(t, "BHARTIARTL") == "neutral"
    assert n.match_symbols("Vi Nguyen joins the board") == []


@pytest.mark.parametrize("headline, expected", [
    ("KEI Industries (BSE:517569) Shares Slid Even Though Profit Rose - Yahoo Finance", "bearish"),
    ("Dr Reddy's shares rise nearly 3% despite CEO's exit; Nomura remains bullish", "bullish"),
    ("BPCL shares fall over 1% despite clarification on Rs 3,306 crore proposed tax penalty", "bearish"),
    ("HDFC Bank shares slip after flat opening", "neutral"),
])
def test_price_move_before_even_though_decides(headline, expected):
    assert n.extract_sentiment(headline) == expected


REAL = ["Dr. Reddy's Shares Fall Over 4% After USFDA Delays Approval For Arthritis Drug",
        "DRL falls 4% as USFDA issues CRL for Abatacept; Emkay sees 'minor setback'"]
LISTS = ["Stocks to watch today: HAL, Alembic Pharma, Dr Reddy's, Lenskart, Lupin",
         "Stock Picks Today: Dr. Reddy's, HAL, Reliance Industries, Premier Energies, And More On Brokerages' Radar"]


def test_list_headlines_do_not_outvote_two_real_ones():
    r = n.aggregate_results({"DRREDDY": [item("DRREDDY", t) for t in REAL + LISTS]}, {})
    assert r["DRREDDY"]["sentiment"] == "BEARISH"


def test_one_headline_alone_gets_no_extra_weight():
    r = n.aggregate_results({"DRREDDY": [item("DRREDDY", t) for t in REAL[:1] + LISTS]}, {})
    assert r["DRREDDY"]["sentiment"] == "NEUTRAL"


def write_log(folder, day, data):
    (folder / f"news_scan_twitter_{day}_094500_000000.json").write_text(
        data if isinstance(data, str) else json.dumps({"data": data}), encoding="utf-8")


def test_headline_from_an_earlier_day_gets_no_second_vote(tmp_path):
    old = "Buy Karur Vysya Bank; target of Rs 420: Emkay Global Financial"
    write_log(tmp_path, "20261224", {"KARURVYSYA": {"articles": [{"title": old + " - Moneycontrol.com"}]}})
    seen = n.headlines_seen_on_earlier_days(tmp_path, NOW)
    r = n.aggregate_results({"KARURVYSYA": [item("KARURVYSYA", old)]}, {}, seen)["KARURVYSYA"]
    assert r["sentiment"] == "NEUTRAL" and len(r["repeated_headline_keys"]) == 1
    assert n.aggregate_results({"KARURVYSYA": [item("KARURVYSYA", old)]}, {})["KARURVYSYA"]["sentiment"] == "BULLISH"


def test_same_day_headlines_count_and_bad_logs_are_ignored(tmp_path):
    write_log(tmp_path, "20261228", {"KEI": {"articles": [{"title": "KEI wins order"}]}})
    write_log(tmp_path, "20261227", "not json")
    write_log(tmp_path, "20261226", "[]")
    write_log(tmp_path, "20261220", {"KEI": {"articles": [{"title": "too old"}]}})
    assert n.headlines_seen_on_earlier_days(tmp_path, NOW) == set()
    assert n.headlines_seen_on_earlier_days(tmp_path / "missing", NOW) == set()
