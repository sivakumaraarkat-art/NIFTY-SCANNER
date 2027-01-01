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


# ── news message (21-Dec-2026: dates were missing, headlines cut mid-word) ──
NOW = datetime(2026, 12, 21, 8, 45, tzinfo=gc.IST)


def _item(title, hours_ago, source="Mint"):
    return {"title": title, "age_h": hours_ago, "tags": gc.news_tags(title), "source": source,
            "published": (NOW - timedelta(hours=hours_ago)).astimezone(gc.timezone.utc)}


def _holding(sym, name, *items):
    return {"symbol": sym, "news": {"items": list(items), "query": name}}


@pytest.mark.parametrize("title", [
    "Electrosteel Castings Share Price", "Suzlon Energy Share Price",
    "Stock to buy today: GAIL (India) (₹189.75)",
    "Stocks to buy under ₹100: Central Bank of India, Bajaj Housing Finance",
    "Suzlon Energy: Consensus price targets signal up to 52% upside",
    "InvestingPro called Cochin Shipyard’s 51% decline 30 months ago By Investing.com",
    "Tech Query: Suzlon Energy, Aarti Drugs — What is the outlook?",
    "Bajaj Housing Finance Corporate Actions: Latest Updates & Details",
])
def test_junk_seen_21_dec_is_dropped(title):
    assert gc.keep_headline(title, date(2026, 12, 21)) is False


def test_every_headline_has_date_time_and_source():
    msg = "\n".join(gc.news_messages([
        _holding("AAA", "Aaa Works", _item("Aaa Works opens Pune plant", 1), _item("Aaa Works hires finance chief", 20)),
        _holding("BBB", "Bbb Steel", _item("Bbb Steel exports climb", 50, "Economic Times"))], NOW))
    assert "Today, 21 Dec · 07:45 · Mint" in msg
    assert "Yesterday, 20 Dec · 12:45 · Mint" in msg
    assert "Sat, 19 Dec · 06:45 · Economic Times" in msg
    assert msg.count("▫️ Aaa") + msg.count("▫️ Bbb") == msg.count("     🕒") == 3


def test_utc_publish_time_is_shown_in_ist_date():
    late = datetime(2026, 12, 20, 20, 0, tzinfo=gc.timezone.utc)      # 01:30 IST next day
    assert gc.news_time(late, NOW) == "Today, 21 Dec · 01:30"


def test_clip_never_cuts_a_word():
    title = "Quant Mid Cap Fund exits Cochin Shipyard and Persistent Systems, adds Mahanadi Coalfields and 1 more in November"
    out = gc.clip(title, 60)
    assert len(out) <= 61 and out.endswith("…") and out[:-1].split()[-1] in title.replace(",", "").split()
    assert gc.clip("short title") == "short title"


def test_same_story_kept_once_and_max_two():
    items = [_item("Alok Industries ALOKINDS: RTA Changed to KFinTech Dec 2026", 30),
             _item("Alok Industries (NSE:ALOKINDS) Switches Share Transfer Agent to KFin Technologies: Key Details", 31),
             _item("Alok Industries (NSE:ALOKINDS) Appoints KFinTech as New Share Transfer Agent: Key Details", 32),
             _item("Alok Industries shuts Silvassa unit", 33), _item("Alok Industries wins textile order", 34)]
    got = gc.pick_news(items, "Alok Industries ALOKINDS")
    assert len(got) == 2
    assert sum("Transfer Agent" in g["title"] for g in got) <= 1


def test_sections_put_risk_then_events_first():
    msg = "\n".join(gc.news_messages([
        _holding("AAA", "Aaa Works", _item("Aaa Works opens Pune plant", 1)),
        _holding("GAIL", "GAIL India", _item("GAIL dividend record date December 22", 5)),
        _holding("IOC", "Indian Oil", _item("Indian Oil board to consider interim payout on 23 December", 6)),
        _holding("COALINDIA", "Coal India", _item("Coal India faces probe after mine disaster", 9))], NOW))
    pos = [msg.index(x) for x in ("RISK", "COALINDIA", "BOARD MEETING", "IOC", "DIVIDEND", "GAIL", "OTHER", "AAA")]
    assert pos == sorted(pos)


def test_long_news_is_split_without_losing_dates():
    rs = [_holding(f"SYM{i}", f"Sym{i} Works", _item(f"Sym{i} opens plant number {i} & <more>", i)) for i in range(1, 60)]
    msgs = gc.news_messages(rs, NOW, limit=1500)
    assert len(msgs) > 1 and all(len(m) <= 1500 for m in msgs)
    assert sum(m.count("     🕒") for m in msgs) == 59
    assert "&lt;more&gt;" in msgs[0] and all(m.count("<b>") == m.count("</b>") for m in msgs)


def test_no_news_still_sends_a_clear_message():
    assert "No fresh company headlines" in gc.news_messages([_holding("AAA", "Aaa Works")], NOW)[0]


def test_stock_without_news_since_last_close_is_skipped():
    old = _item("Old Works opens plant", 70)                 # Fri 18 Dec 10:45, before the 15:30 close
    msg = gc.news_messages([_holding("OLD", "Old Works", old),
                            _holding("NEWCO", "Newco Works", _item("Newco Works opens plant", 60))], NOW)[0]
    assert "NEWCO" in msg and "OLD" not in msg
    assert "<b>1</b> of 2 holdings" in msg and "Fri 18 Dec · 15:30" in msg


def test_last_close_uses_real_sessions_so_holidays_work():
    monday = datetime(2026, 12, 28, 8, 45, tzinfo=gc.IST)     # Fri 25 Dec is a market holiday
    assert gc.last_market_close([{"last_session": date(2026, 12, 24)}], monday).date() == date(2026, 12, 24)
    assert gc.last_market_close([], monday).date() == date(2026, 12, 25)
    tuesday = datetime(2026, 12, 22, 8, 45, tzinfo=gc.IST)
    assert gc.last_market_close([{"last_session": date(2026, 12, 21)}], tuesday).isoformat() == "2026-12-21T15:30:00+05:30"


@pytest.mark.parametrize("title,today,keep", [
    ("ITC Hotels Q2 results: Profit rises 51% YoY to ₹201 crore", date(2026, 12, 21), False),   # re-posted 20-Dec
    ("Q3 results preview: what to expect from Coal India", date(2026, 12, 21), True),
    ("GAIL Q3 results: profit rises 12%", date(2027, 1, 28), True),
    ("GAIL Q4 results: profit rises 12%", date(2027, 5, 20), True),
    ("Buy, Sell Or Hold: SAIL, Suzlon, HDFC Life — Ask Profit", date(2026, 12, 21), False),
])
def test_quarter_without_year(title, today, keep):
    assert gc.keep_headline(title, today) is keep


def test_source_name_and_cut_title_repair():
    assert gc.clean_source("https://www.engine.online/") == "engine.online"
    assert gc.clean_source("NDTV Profit") == "NDTV Profit"
    cut = "Indian Oil shares down 12% in a year: Check dividend yield and payout history ahead of December 23 board m"
    assert gc.repair_title(cut, "The Economic Times").endswith("December 23 board…")
    assert gc.repair_title(cut, "Mint") == cut


def test_board_meeting_beats_newer_dividend_articles():
    got = gc.pick_news([_item("Indian Oil dividend yield explained", 2), _item("Indian Oil payout record date trends", 3),
                        _item("Indian Oil board to consider interim payout on 23 December", 40)], "Indian Oil IOC")
    assert "board to consider" in got[0]["title"]


# ── old stories re-dated as new, and repeats (30-Dec-2026) ──
WED = datetime(2026, 12, 30, 8, 45, tzinfo=gc.IST)
COCHIN = "Defence Ministry signs Rs 498.58-crore contract with Cochin Shipyard for INS Betwa refit and re-powering"


def _news(sym, name, *titles, at=datetime(2026, 12, 29, 19, 0, tzinfo=gc.IST)):
    return {"symbol": sym, "last_session": date(2026, 12, 29),
            "news": {"query": name, "items": [{"title": t, "age_h": i, "tags": gc.news_tags(t), "source": "X",
                                                "published": at} for i, t in enumerate(titles)]}}


def _left(r, sent=None, found=()):
    gc.keep_new_stories([r], sent or {}, lambda q: found if found is None else list(found), WED)
    return [it["title"] for it in r["news"]["items"]]


def test_november_contract_with_a_new_date_is_dropped():
    old = [(datetime(2026, 11, 11, 8, tzinfo=gc.IST), "Defence Ministry inks ₹500-cr pact with Cochin Shipyard for refit and re-powering of INS Betwa")]
    assert _left(_news("COCHINSHIP", "Cochin Shipyard", COCHIN), found=old) == []


def test_new_story_and_story_from_yesterday_midday_are_kept():
    t = "Deepak C. S. ceases to be Company Secretary & Compliance Officer of NTPC Green Energy"
    same_day = [(datetime(2026, 12, 29, 11, tzinfo=gc.IST), t)]
    assert _left(_news("NTPCGREEN", "NTPC Green Energy", t), found=same_day) == [t]


def test_story_already_sent_is_not_sent_again():
    sent = {"COCHINSHIP": [{"date": "2026-12-28", "title": COCHIN}]}
    assert _left(_news("COCHINSHIP", "Cochin Shipyard", COCHIN), sent) == []


@pytest.mark.parametrize("a,b", [
    ("Cochin Shipyard wins Rs 320 crore navy vessel repair order", "Cochin Shipyard wins Rs 500 crore navy vessel repair order"),
    ("Coal India November production offtake rises sharply", "Coal India December production offtake rises sharply"),
    ("Suzlon Q3 net profit revenue margin rise", "Suzlon Q2 net profit revenue margin rise"),
])
def test_different_events_are_not_the_same_story(a, b):
    assert not gc.same_story(a, b, a.split()[0])


def test_new_amount_on_a_running_topic_is_an_update():
    assert not gc.same_story("SECL IPO: Coal India Subsidiary Eyes $800 Million Share Sale, Targets December 2026 DRHP Filing",
                             "SECL IPO: Inside details from the Coal India subsidiary's DRHP", "Coal India COALINDIA")


def test_passed_dividend_deadline():
    t = "Indian Oil's ₹3 Interim Dividend: Dec. 29 Is the Last Day to Buy for Payout"
    assert gc.deadline_passed(t, date(2026, 12, 30)) and not gc.deadline_passed(t, date(2026, 12, 29))
    assert not gc.deadline_passed("Board met Dec 28, record date Jan 5", date(2026, 12, 30))


def test_one_price_headline_per_stock_and_no_history_search_for_it():
    r = _news("COALINDIA", "Coal India", "Coal India hits 52-week low", "Tata Motors, Coal India among stocks at 52-week lows amid selling")
    assert len(_left(r, found=[(datetime(2026, 11, 10, 8, tzinfo=gc.IST), "Coal India hits 52-week low")])) == 1


def test_failed_history_search_keeps_the_story_and_says_so():
    r = _news("COCHINSHIP", "Cochin Shipyard", COCHIN)
    assert _left(r, found=None) == [COCHIN]
    assert "age not checked" in gc.news_messages([r], WED)[0]


def test_recaps_dropped_and_old_sent_records_pruned():
    assert not gc.keep_headline("2026 MCTech Scoop Rewind | Happiest Minds merger", date(2026, 12, 30))
    assert gc.prune_sent({"A": [{"date": "2026-10-01", "title": "x"}], "B": [{"date": "2026-12-28", "title": "y"}]},
                         date(2026, 12, 30)) == {"B": [{"date": "2026-12-28", "title": "y"}]}


@pytest.mark.parametrize("accepted,has_news", [(1, True), (0, True), (1, False)])
def test_briefing_sends_only_when_new_and_records_only_when_accepted(monkeypatch, tmp_path, accepted, has_news):
    import pandas, requests                                   # noqa: F401  (load before the platform is masked)
    with monkeypatch.context() as m:
        m.setattr(sys, "platform", "linux")                   # the script re-wraps stdout on Windows, which hides pytest output
        import portfolio_peak_exit_guard as pg
    calls = []
    monkeypatch.setattr(pg, "SENT_NEWS_FILE", tmp_path / "sent.json")
    monkeypatch.setattr(pg, "search_news_history", lambda q: [])
    monkeypatch.setattr(pg, "_send_text", lambda targets, text: calls.append(text) or accepted)
    now = datetime.now(gc.IST)
    r = _news("COCHINSHIP", "Cochin Shipyard", *([COCHIN] if has_news else []), at=now)
    r["last_session"] = now.date() - timedelta(days=1)
    pg.send_pre_market_news_briefing([r], targets=[{}])
    assert len(calls) == (1 if has_news else 0)
    assert (tmp_path / "sent.json").exists() == bool(accepted and has_news)
