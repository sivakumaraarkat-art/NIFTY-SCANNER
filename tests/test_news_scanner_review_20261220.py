"""News scanner review 20-Dec-2026: universe = NSE F&O list, attribution fixes, direction patterns,
feed repair, log pruning. Headlines are real ones from the VM logs of 14-19 Dec 2026 unless noted."""
import os
import time
from pathlib import Path

import pytest

import src.scanners.news_scanner_with_twitter as n
from src.scanners.news_scanner_with_twitter import extract_sentiment, match_symbols, symbol_sentiment

ROOT = Path(__file__).resolve().parents[1]


# ── universe ────────────────────────────────────────────────────────────────
def test_every_key_is_an_nse_fo_stock_and_every_fo_stock_is_covered():
    fo = {l.strip() for l in (ROOT / "trader-in" / "fo_list.txt").read_text().splitlines()
          if l.strip() and not l.startswith("#")}
    assert set(n.FO_STOCKS) == fo


@pytest.mark.parametrize("old", ["TATAMOTORS", "ZOMATO", "PBFINTECH", "ACC", "CYIENT", "IRCTC", "IREDA"])
def test_symbols_that_no_longer_trade_in_fo_are_gone(old):
    assert old not in n.FO_STOCKS


def test_renamed_and_demerged_stocks_map_to_their_nfo_symbol():
    assert match_symbols("MCX, Lupin, Eternal shares: Top 3 stocks to buy on 18 Dec") == ["MCX", "LUPIN", "ETERNAL"]
    assert match_symbols("Zomato parent sees Blinkit orders double") == ["ETERNAL"]
    assert match_symbols("Stocks to watch: OYO, Tata Motors PV, IT sector, BSE & Adani Enterprises") == ["TMPV", "BSE", "ADANIENT"]
    assert match_symbols("Policybazaar parent PB Fintech posts record profit") == ["POLICYBZR"]
    assert match_symbols("eternal love for gold continues") == []           # lower-case word, not the stock


@pytest.mark.parametrize("headline, sym", [
    ("Kotak downgrades TVS Motor on valuations", "TVSMOTOR"),
    ("Bajaj Auto November sales rise 8%", "BAJAJ-AUTO"),
    ("IndiGo cancels 200 flights as crew shortage bites", "INDIGO"),
    ("Jio Financial Services shares jump 4%", "JIOFIN"),
    ("L&T Finance Q3 profit rises 20%", "LTF"),
    ("SBI Card spends grow 15% in November", "SBICARD"),
    ("Canara Bank cuts lending rates", "CANBK"),
    ("Asian Paints hikes prices by 2%", "ASIANPAINT"),
    ("Vodafone Idea raises Rs 2,000 crore", "IDEA"),
    ("LIC Housing Finance board approves NCD issue", "LICHSGFIN"),
    ("PNB Housing Finance gets rating upgrade", "PNBHOUSING"),
    ("Siemens Energy India wins grid order", "ENRIN"),
])
def test_newly_covered_fo_stocks(headline, sym):
    assert match_symbols(headline) == [sym]


# ── wrong attributions seen in the logs ─────────────────────────────────────
@pytest.mark.parametrize("headline", [
    "LT Foods launches new DAAWAT Super Basmati ad campaign",                       # 18-Dec: was LT
    "Reserve Bank of India keeps repo rate unchanged",                              # not BANKINDIA
    "Crude oil prices on MCX rise 2% as Brent climbs",                              # not MCX stock
    "MCX gold futures hit record high",
    "Nestle SA cuts 2026 sales outlook",                                            # global parent
    "Siemens AG shares fall in Frankfurt",
    "Hyundai and Kia recall 50,000 vehicles in US",
    "Sensex slumps 700 points; 25 BSE 500 stocks hit 52-week lows",
    "Shares listed on BSE and NSE: what changes for investors",
    "Waaree Renewable Technologies bags solar EPC order",
    "RDRL Stock Price and Chart — BSE:RDRL - TradingView",                          # 20-Dec live run
    "Stock market holiday next week: Check MCX holiday schedule",                   # 20-Dec live run
])
def test_not_attributed_to_the_listed_stock(headline):
    assert match_symbols(headline) == []


def test_broker_quoted_as_the_source_is_not_news_on_the_broker():
    assert match_symbols("BSE share price can go up to ₹5,100 after latest price revision, Motilal Oswal says - CNBC TV18") == ["BSE"]
    assert match_symbols("Rentomojo, UltraTech Cement among 5 stocks on Motilal Oswal's radar. Check target price") == ["ULTRACEMCO"]
    assert match_symbols("Anand Rathi recommends buying Lupin with target of Rs 2,400") == ["LUPIN"]
    assert match_symbols("SBI Securities picks Coforge as top bet") == ["COFORGE"]
    # their own news still counts
    assert match_symbols("Motilal Oswal Financial Services Q3 results: profit jumps 30%") == ["MOTILALOFS"]
    assert match_symbols("Angel One shares fall 5% after client additions slow") == ["ANGELONE"]
    assert match_symbols("Anand Rathi Wealth board approves bonus issue") == ["ANANDRATHI"]


def test_longest_name_wins_between_related_companies():
    assert match_symbols("State Bank of India raises Rs 10,000 crore") == ["SBIN"]
    assert match_symbols("Bank of India Q3 profit rises") == ["BANKINDIA"]
    assert match_symbols("Union Bank of India cuts MCLR") == ["UNIONBANK"]
    assert match_symbols("Indian Bank shares hit record high") == ["INDIANB"]
    assert match_symbols("Indian banks rally on rate cut hopes") == []
    assert match_symbols("Larsen & Toubro bags mega order") == ["LT"]


# ── direction ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("headline, want", [
    ("Glenmark hits new peak, soars 24% in 1 month; what's driving pharma stock?", "bullish"),
    ("Alkem Laboratories bets on global expansion under new leadership, Nomura retains 'Buy' with Rs...", "bullish"),
    ("Jefferies raises target price on Lupin", "bullish"),
    ("Kaynes Technology hits upper circuit", "bullish"),
    ("Trent Rises 3%", "bullish"),
    ("Brokerage retains 'Sell' on the stock", "bearish"),
    ("CLSA cuts target on Dabur", "bearish"),
    ("Ambuja Cements slides 6% after weak volumes", "bearish"),
    ("ONGC hits 52-week low", "bearish"),
    ("Bank of Baroda outage reported, netbanking and other services down for some users", "bearish"),
    ("Suzlon locked in lower circuit", "bearish"),
    # unchanged behaviour
    ("Stocks to watch: Coforge, Lupin, Dabur", "neutral"),
    ("Company denies data breach allegations", "neutral"),
    ("Net profit jumps 20% however guidance cut for Q3", "neutral"),
])
def test_direction_patterns(headline, want):
    assert extract_sentiment(headline) == want


def test_multi_company_headline_gives_each_name_its_own_clause():
    h = "Kotak downgrades TVS Motor, retains 'Sell' on Hero MotoCorp, Bajaj Auto despite raising FY27 estimates"
    assert match_symbols(h) == ["TVSMOTOR", "HEROMOTOCO", "BAJAJ-AUTO"]
    assert symbol_sentiment(h, "TVSMOTOR") == "bearish"
    assert symbol_sentiment(h, "HEROMOTOCO") == "bearish"
    assert symbol_sentiment(h, "BAJAJ-AUTO") == "neutral"
    h2 = "Stock Market Highlights: Sensex Ends Flat; Trent, ITC Gain, Infosys, Wipro Drag"
    assert {symbol_sentiment(h2, s) for s in match_symbols(h2)} == {"neutral"}


# ── feed repair ─────────────────────────────────────────────────────────────
BROKEN_FEED = (b'<?xml version="1.0"?><rss><channel>'
               b'<item><title>M&M Q3 profit rises 20% & beats estimates</title>'
               b'<pubDate>Fri, 18 Dec 2026 10:00:00 +0530</pubDate><link>https://x/1</link></item>'
               b'<item><title>Bad\x0bchar Lupin shares jump 5%</title>'
               b'<pubDate>Fri, 18 Dec 2026 11:00:00 +0530</pubDate><link>https://x/2</link></item>'
               b'</channel></rss>')


def test_feed_with_bare_ampersand_and_control_char_is_repaired(monkeypatch):
    class R:
        content = BROKEN_FEED
        def raise_for_status(self):
            pass
    monkeypatch.setattr(n.requests, "get", lambda *a, **k: R())
    n.FETCH_STATUS.clear()
    items = n.fetch_rss_feed("https://feed.example/rss")
    assert [i["title"] for i in items] == ["M&M Q3 profit rises 20% & beats estimates", "Badchar Lupin shares jump 5%"]
    assert n.FETCH_STATUS["https://feed.example/rss"]["ok"] is True


def test_valid_xml_is_parsed_unchanged():
    root = n.parse_feed_xml(b"<rss><channel><item><title>A &amp; B</title></item></channel></rss>")
    assert root.find(".//title").text == "A & B"


# ── log pruning ─────────────────────────────────────────────────────────────
def test_old_scan_logs_are_pruned_and_others_kept(tmp_path):
    old = tmp_path / "news_scan_twitter_20261101_083000_000000.json"
    new = tmp_path / "news_scan_twitter_20261218_083000_000000.json"
    other = tmp_path / "latest_news_sentiment.json"
    unrelated_old = tmp_path / "crude_master_20261101.json"
    for f in (old, new, other, unrelated_old):
        f.write_text("{}")
    past = time.time() - 40 * 86400
    for f in (old, other, unrelated_old):
        os.utime(f, (past, past))
    assert n.prune_old_logs(tmp_path) == 1
    assert not old.exists() and new.exists() and other.exists() and unrelated_old.exists()


def test_save_execution_log_still_writes_latest(tmp_path):
    path = n.save_execution_log({}, 12, tmp_path, False, feed_success=1)
    assert Path(path).exists() and (tmp_path / "latest_news_sentiment.json").exists()
