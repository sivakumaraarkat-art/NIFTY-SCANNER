import json
from datetime import date

from src.scanners import nse_holidays as nh


def test_reads_india_entry_dict_format(tmp_path):
    p = tmp_path / "holidays.json"
    p.write_text(json.dumps({"holidays": {"2027-08-02": "Test Holiday"}}), encoding="utf-8")
    days = nh.load_nse_holidays([p])
    assert date(2027, 8, 2) in days


def test_reads_nse_cm_and_list_formats(tmp_path):
    a = tmp_path / "a.json"
    a.write_text(json.dumps({"CM": [{"tradingDate": "03-Aug-2027", "description": "X"}]}), encoding="utf-8")
    b = tmp_path / "b.json"
    b.write_text(json.dumps({"holidays": [{"date": "2027-08-04", "name": "Y"}]}), encoding="utf-8")
    days = nh.load_nse_holidays([a, b])
    assert {date(2027, 8, 3), date(2027, 8, 4)} <= days


def test_missing_or_broken_file_keeps_built_in_2026_and_2027(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    days = nh.load_nse_holidays([bad, tmp_path / "missing.json"])
    assert date(2026, 12, 25) in days
    assert date(2027, 1, 26) in days and date(2027, 10, 29) in days
    assert all(d.weekday() < 5 for d in nh.NSE_HOLIDAYS_2027_TENTATIVE)


def test_real_file_and_scanner_loaders_see_2027():
    from src.scanners import btst_batch, run_hero_zero_smart
    assert date(2027, 3, 22) in nh.load_nse_holidays()
    assert date(2027, 3, 22) in run_hero_zero_smart.load_nse_holidays()
    assert date(2027, 3, 22) in btst_batch._load_nse_holidays()


def test_nifty_expiry_moves_to_monday_on_republic_day_2027():
    from datetime import datetime
    from src.scanners import run_hero_zero_smart as smart
    is_exp_mon, _ = smart.is_nifty_expiry_day(datetime(2027, 1, 25, 14, 0))
    is_exp_tue, _ = smart.is_nifty_expiry_day(datetime(2027, 1, 26, 14, 0))
    assert is_exp_mon and not is_exp_tue
