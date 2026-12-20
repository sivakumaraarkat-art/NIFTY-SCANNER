from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from index_oi_scanner_stage8 import option_chain_quality

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 22, 10, 30, tzinfo=IST)


def chain(ce=11, pe=11, oi=1000, age_s=5):
    t = (NOW - timedelta(seconds=age_s)).replace(tzinfo=None)
    rows = [{"type": "CE", "strike": 25500 + 50 * i, "oi": oi, "quote_time": t} for i in range(ce)]
    rows += [{"type": "PE", "strike": 25500 + 50 * i, "oi": oi, "quote_time": t} for i in range(pe)]
    return pd.DataFrame(rows)


def test_full_fresh_chain_is_accepted():
    assert option_chain_quality(chain(), now=NOW) == (True, "ok")


def test_empty_chain_rejected():
    assert option_chain_quality(pd.DataFrame(), now=NOW)[0] is False


def test_one_side_missing_rejected():
    ok, reason = option_chain_quality(chain(ce=0), now=NOW)
    assert not ok and reason.startswith("CE quotes 0/11")


def test_two_missing_strikes_still_ok_but_three_rejected():
    assert option_chain_quality(chain(pe=9), now=NOW)[0] is True      # 9/11 >= 80%
    assert option_chain_quality(chain(pe=8), now=NOW)[0] is False     # 8/11 < 80%


def test_zero_open_interest_rejected():
    ok, reason = option_chain_quality(chain(oi=0), now=NOW)
    assert not ok and "open interest is zero" in reason


def test_stale_quotes_rejected_in_market_hours():
    ok, reason = option_chain_quality(chain(age_s=600), now=NOW)
    assert not ok and "600s old" in reason
    assert option_chain_quality(chain(age_s=170), now=NOW)[0] is True


def test_stale_quotes_ignored_outside_market_hours():
    pre_open = datetime(2026, 12, 22, 9, 5, tzinfo=IST)
    old = chain(age_s=0)
    old["quote_time"] = datetime(2026, 12, 19, 15, 29)
    assert option_chain_quality(old, now=pre_open)[0] is True


def test_missing_timestamps_rejected_in_market_hours():
    df = chain()
    df["quote_time"] = None
    ok, reason = option_chain_quality(df, now=NOW)
    assert not ok and reason == "quote timestamps missing"
