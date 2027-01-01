"""Swing keeps its own (30-Dec-2026) sector list: the options scanners' longer list must not change its picks."""
import run_swing_trade_system as S


def test_old_list_is_kept():
    assert len(S.SWING_SECTOR_OF) == sum(len(v.split()) for v in S.SWING_SECTORS.values())      # no stock twice
    assert S.SWING_SECTOR_OF["TCS"] == "IT" and S.SWING_SECTOR_OF["NMDC"] == "METALS"
    assert not {"HAL", "BEL", "DLF", "POLYCAB", "TITAN"} & set(S.SWING_SECTOR_OF)               # only in the options list


def test_swing_does_not_read_the_options_list():
    assert "get_stock_sector" not in open(S.__file__, encoding="utf-8").read()
