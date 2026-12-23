"""No swing position may cost more than MAX_POSITION_FRACTION (35%) of capital (23-Dec-2026)."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from configuration import swing_trade_settings as cfg  # noqa: E402
from telegram_alerts.swing_trade_alert_sender import render_swing_card, render_swing_scan  # noqa: E402
from trade_selection.position_size_calculator import calculate_position_size  # noqa: E402
from trade_selection.swing_candidate_ranker import rank_trade_candidates  # noqa: E402


def rank(entry, stop, **settings):
    st = SimpleNamespace(**{"minimum_candidate_score": 0, "initial_capital": 100000, "risk_per_trade": 0.01,
                            "minimum_stock_price": 0, "maximum_stock_price": 1e9, **settings})
    return rank_trade_candidates([{"symbol": "X", "setup": "TREND PULLBACK", "score": 90, "entry": entry,
                                   "stop_loss": stop, "atr": 2.0, "high_20d": entry, "reasons": []}], st)


def test_tight_stop_is_capped_and_the_numbers_agree():
    c = rank(1088.0, 1076.45)[0]                       # BAJFINANCE 21-Dec: was 86 shares, Rs93,568
    assert c["quantity"] == 32 and c["capital_required"] == 34816.0
    assert c["risk_amount"] == pytest.approx(32 * 11.55) and c["size_capped"] is True
    card = render_swing_card(1, c)
    assert "32 shares" in card and "size capped" in card


def test_normal_trade_is_unchanged():
    c = rank(1015.45, 972.57)[0]                       # INDUSINDBK 21-Dec
    assert c["quantity"] == 23 and c["size_capped"] is False
    assert "size capped" not in render_swing_card(1, c)


def test_position_exactly_at_the_cap_is_not_marked():
    assert rank(100.0, 97.145)[0]["quantity"] == 350
    assert rank(100.0, 97.145)[0]["size_capped"] is False


def test_share_dearer_than_the_cap_is_skipped_not_shown_as_one_share(capsys):
    assert rank(36000.0, 35100.0) == []
    assert "X" in capsys.readouterr().out


def test_cap_follows_the_setting():
    assert rank(1088.0, 1076.45, max_position_fraction=0.5)[0]["quantity"] == 45


def test_calculator_without_a_cap_is_unchanged():
    assert calculate_position_size(100000, 0.01, 1088.0, 1076.45) == 86


def test_scan_header_says_up_to():
    st = SimpleNamespace(initial_capital=100000, risk_per_trade=0.01)
    assert "up to 1% risk each" in render_swing_scan(rank(1088.0, 1076.45), st)


@pytest.mark.parametrize("env,want", [(None, 0.35), ("0.25", 0.25), ("1", 1.0)])
def test_setting_is_read_from_env(monkeypatch, env, want):
    monkeypatch.delenv("MAX_POSITION_FRACTION", raising=False)
    if env:
        monkeypatch.setenv("MAX_POSITION_FRACTION", env)
    assert cfg.load_settings().max_position_fraction == want


@pytest.mark.parametrize("env", ["35", "0", "-0.1"])
def test_wrong_setting_stops_the_scan_instead_of_removing_the_cap(monkeypatch, env):
    monkeypatch.setenv("MAX_POSITION_FRACTION", env)
    with pytest.raises(ValueError, match="MAX_POSITION_FRACTION"):
        cfg.load_settings()
