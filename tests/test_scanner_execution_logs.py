import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "scanners"))
from src.scanners.run_btst_options_scan_powerful_sl import save_execution_log as save_btst_execution_log
from src.scanners.run_options_intraday_scan_powerful_sl import save_execution_log as save_intraday_execution_log
from src.scanners.options_data_provider import get_sector_group


def test_sector_group_lookup_uses_known_correlation_groups():
    assert get_sector_group("hdfcbank") == "BANK_PVT"
    assert get_sector_group("unknownxyz") is None


def test_intraday_empty_scan_writes_json_log(tmp_path):
    args = SimpleNamespace(min_score=90, symbols="RELIANCE,TCS")

    log_file = save_intraday_execution_log(args, [], tmp_path)

    data = json.loads(log_file.read_text(encoding="utf-8"))
    assert log_file.name.startswith("intraday_scan_powerful_sl_")
    assert data["status"] == "no_qualified_candidates"
    assert data["candidates"] == []
    assert data["execution"]["qualified_candidates"] == 0
    assert data["summary"]["total_candidates"] == 0


def test_btst_empty_scan_writes_json_log(tmp_path):
    args = SimpleNamespace(
        dry_run=True,
        include_nifty=True,
        min_score=90,
        symbols="RELIANCE,TCS",
    )

    log_file = save_btst_execution_log(args, [], [], [], tmp_path)

    data = json.loads(log_file.read_text(encoding="utf-8"))
    assert log_file.name.startswith("btst_options_scan_powerful_sl_")
    assert data["status"] == "no_qualified_candidates"
    assert data["selected_candidates"] == []
    assert data["all_candidates"] == {"stocks": [], "index": []}
    assert data["execution"]["qualified_candidates"] == 0
    assert data["summary"]["total_candidates"] == 0
