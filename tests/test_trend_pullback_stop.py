"""TREND PULLBACK stop is 1.5 x ATR; it no longer shrinks to 1% when price sits on the 20-day average (23-Dec-2026)."""
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from swing_strategies.trend_pullback_detector import detect_trend_pullback_setup  # noqa: E402
from trade_selection.position_size_calculator import calculate_position_size  # noqa: E402


def setup(close=1088.0, atr=26.0, sma20=1086.0):
    n = 70
    df = pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.98, "close": close, "volume": 1e6,
                       "sma20": sma20, "sma50": np.linspace(close * 0.8, close * 0.9, n), "rsi14": 50.0, "atr14": atr,
                       "avg_volume20": 1e6, "volume_ratio20": 1.5}, index=range(n))
    df.loc[n - 1, "open"] = close / 1.015
    df.loc[n - 3, "rsi14"] = 35.0
    return detect_trend_pullback_setup("X", df, SimpleNamespace(minimum_candidate_score=80))


def test_price_on_the_average_gets_a_normal_stop_and_size():
    s = setup()
    assert s["stop_loss"] == pytest.approx(1088.0 - 1.5 * 26.0)
    assert calculate_position_size(100000, 0.01, s["entry"], s["stop_loss"]) * s["entry"] < 30000


@pytest.mark.parametrize("sma20", [1070.0, 1088.0, 1100.0])
def test_stop_does_not_depend_on_the_average(sma20):
    assert setup(sma20=sma20)["stop_loss"] == pytest.approx(1049.0)


def test_one_and_ten_percent_limits_still_apply():
    assert setup(atr=2.0)["stop_loss"] == pytest.approx(1088.0 * 0.99)
    assert setup(atr=200.0)["stop_loss"] == pytest.approx(1088.0 * 0.90)
