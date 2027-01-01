"""1-Jan-2027 message fixes: BTST card shows only what the plan uses, a day without BTST is announced,
the weekly audit tells the truth about Google Drive and keeps Hero-Zero apart."""
import re
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pandas  # noqa: F401  (before the platform patch below)
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "scanners"))
from telegram_alerts import options_alert_sender as sender  # noqa: E402
with mock.patch.object(sys, "platform", "linux"):
    from src.scanners import generate_weekly_audit as audit  # noqa: E402
    from src.scanners import run_btst_options_scan_powerful_sl as btst  # noqa: E402

C = dict(symbol="EICHERMOT", strike=8900, option_type="CE", ltp=214.8, powerful_sl=182.58, t1=263.13, t2=295.35, recommended_qty=1,
         lot_size=100, capital_needed=21480, max_risk=3222, gap_risk=8592, score=98, delta=.54, iv=21.9, dte=24)
plain = lambda m: re.sub(r"<[^>]+>", "", m)


def test_stock_btst_card_has_no_unused_stop_or_targets():
    m = plain(sender.render_option_card(1, C, True))
    assert "₹214.80 BUY" in m and "Sell all at the 09:15 open" in m and "loss if it opens 40% lower ₹8,592" in m and "1 lot × 100" in m
    assert not re.search(r"SL|T1|T2|R:R|182\.58|3,222", m)


def test_index_btst_and_intraday_cards_keep_their_levels():
    for m in (plain(sender.render_option_card(1, {**C, "symbol": "NIFTY"}, True)), plain(sender.render_option_card(1, C, False))):
        assert "₹182.58" in m and "₹263.13" in m and "risk ₹3,222" in m and "R:R" in m


def test_stock_card_shows_levels_again_if_the_open_exit_is_switched_off(monkeypatch):
    monkeypatch.setattr(sender.rules, "BTST_STOCK_EXIT_AT_OPEN", False)
    assert "₹182.58" in plain(sender.render_option_card(1, C, True))


@pytest.mark.parametrize("dry,kite,sent", [(False, object(), [True]), (False, None, [False]), (True, object(), [])])
def test_a_day_without_btst_sends_one_message(monkeypatch, tmp_path, dry, kite, sent):
    got = []
    args = SimpleNamespace(dry_run=dry, force=False, log_dir=str(tmp_path), ignore_holiday=True, use_news_candidates=False,
                           symbols="TCS", include_nifty=True, account_size=500000, min_score=86)
    for k, v in dict(parse_args=lambda: args, get_kite_client=lambda: kite, get_nfo_instruments=lambda k: [],
                     resolve_all_candidates=lambda *a, **k: [], save_execution_log=lambda *a: None, print=lambda *a, **k: None,
                     send_no_btst_message=lambda ok: got.append(ok) or True).items():
        monkeypatch.setattr(btst, k, v, raising=False)
    btst.main()
    assert got == sent


def test_no_btst_text():
    assert "passed all the rules" in sender.render_no_btst(True) and "nothing was checked" in sender.render_no_btst(False)


def row(strategy, net, capital=1000):
    return {"Strategy": strategy, "Net P&L (₹)": net, "Capital Needed (₹)": capital}


def test_weekly_summary_splits_hero_zero_and_reports_drive():
    rows = [row("INTRADAY OPTIONS", -4302), row("BTST OPTIONS", 800), row("BTST OPTIONS", None),
            row("HERO-ZERO (PAPER)", 1849), row("HERO-ZERO (REAL TRADE)", -387)]
    m = plain(audit.render_summary(rows, False, date(2027, 1, 1)))
    assert "options + BTST  -₹3,502" in m and "Setups  3  (1 not graded yet)" in m and "50%  1W / 1L" in m
    assert "Hero-Zero paper  +₹1,849" in m and "Hero-Zero real  -₹387" in m and "NOT saved to Google Drive" in m
    ok = plain(audit.render_summary(rows[:1], True, date(2027, 1, 1)))
    assert "also saved to Google Drive" in ok and "Hero-Zero paper" not in ok


@pytest.mark.parametrize("upload", [lambda f: False, lambda f: True, mock.Mock(side_effect=OSError("x"))])
def test_upload_runs_first_and_a_failed_upload_still_sends_the_report(monkeypatch, tmp_path, upload):
    from telegram_alerts import tg_ui
    full = {k: 1 for k in ("Trade Date", "Entry Time")}
    sent = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t"); monkeypatch.setenv("TELEGRAM_CHAT_ID", "c")
    for k, v in dict(get_kite_client=lambda: None, collect_rows=lambda *a: [{**full, **row("BTST OPTIONS", 5)}],
                     upload_to_google_drive=upload, print=lambda *a, **k: None).items():
        monkeypatch.setattr(audit, k, v, raising=False)
    monkeypatch.setattr(tg_ui, "send", lambda t, c, m: sent.append(m) or True)
    monkeypatch.setattr(tg_ui, "send_document", lambda *a: sent.append("doc") or True)
    audit.generate_weekly_audit_excel()
    good = not isinstance(upload, mock.Mock) and upload("x")
    assert len(sent) == 2 and ("NOT saved" not in sent[0]) == good
