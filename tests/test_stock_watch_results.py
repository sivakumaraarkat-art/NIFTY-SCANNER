"""15:45 results of the hourly stock watch: each stock once, graded from its alert price, with an honest running score."""
import json
from datetime import datetime

from src.scanners import stock_watch_results as R

NOW = datetime(2026, 12, 31, 15, 45)


def run(t, *picks):
    return {"time": f"2026-12-31T{t}:05", "picks": [{"symbol": s, "side": side, "score": 90, "ltp": p} for s, side, p in picks]}


def bar(h, m, close, high=None, low=None, day=31):
    return {"date": datetime(2026, 12, day, h, m), "open": close, "high": high or close, "low": low or close, "close": close}


def test_a_stock_counts_once_from_its_first_alert():
    got = R.first_picks([run("11:52", ("AAA", "UP", 105)), run("10:52", ("AAA", "UP", 100), ("BBB", "DOWN", 50))])
    assert [(p["symbol"], p["price"]) for p in got] == [("AAA", 100), ("BBB", 50)]


def test_grading_uses_only_prices_after_the_alert_and_before_1525():
    c = [bar(9, 30, 150, high=150), bar(10, 52, 140, high=140), bar(10, 53, 101, high=103), bar(15, 24, 102), bar(15, 25, 200, high=200)]
    up, down = (R.first_picks([run("10:52", ("AAA", s, 100))])[0] for s in ("UP", "DOWN"))
    assert (R.grade(up, c)["result_pct"], R.grade(up, c)["best_pct"]) == (2.0, 3.0)
    assert (R.grade(down, c)["result_pct"], R.grade(down, c)["best_pct"]) == (-2.0, 0.0)
    assert R.grade(up, [bar(9, 30, 150)]) is None and R.grade(up, []) is None


class Kite:
    def quote(self, keys):
        return {k: {"instrument_token": k[4:]} for k in keys if k != "NSE:CCC"}

    def historical_data(self, token, *_):
        return [bar(10, 53, 101), bar(15, 24, {"AAA": 102, "BBB": 51}[token])]


def go(monkeypatch, tmp_path, *argv, runs=(), kite=None, now=NOW):
    from telegram_alerts import options_alert_sender as T
    sent, logs = [], tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    if runs:
        (logs / "watch_only_20261231.jsonl").write_text("\n".join(map(json.dumps, runs)))
    for obj, name, f in ((R, "ROOT", tmp_path), (T, "_send_tg", lambda t: sent.append(t) or True), (R.scan, "now_ist", lambda: now),
                         (R.scan, "is_trading_day", lambda: True), (R.provider, "get_kite_client", lambda: kite),
                         (R.time, "sleep", lambda s: None), (R.sys, "argv", ["results", *argv])):
        monkeypatch.setattr(obj, name, f)
    assert R.main() == 0
    store = tmp_path / "data" / "stock_watch_score.jsonl"
    return sent, (store.read_text().splitlines() if store.exists() else [])


RUNS = [run("10:52", ("AAA", "UP", 100), ("BBB", "DOWN", 50)), run("11:52", ("CCC", "UP", 70))]


def test_message_and_running_score_and_rerun_does_not_double_count(monkeypatch, tmp_path):
    (tmp_path / "data").mkdir()
    old = {"symbol": "OLD", "side": "UP", "score": 90, "time": "2026-12-30T10:52:05", "price": 1, "last": 1, "result_pct": 1.0, "best_pct": 1}
    (tmp_path / "data" / "stock_watch_score.jsonl").write_text(json.dumps(old) + "\n")
    for _ in range(2):
        sent, saved = go(monkeypatch, tmp_path, runs=RUNS, kite=Kite())
        assert len(saved) == 3
    assert "1 of 2 right (50%), average +0.00%" in sent[0] and "2 days:</b> 2 of 3 right (67%)" in sent[0]
    assert "No prices for: CCC" in sent[0] and "3 of 40 picks" in sent[0] and "2 of 6 scans ran" in sent[0]


def test_no_picks_no_scan_and_no_login_are_said_plainly(monkeypatch, tmp_path):
    assert "No hourly scan ran" in go(monkeypatch, tmp_path)[0][0]
    assert "No stock was picked" in go(monkeypatch, tmp_path, runs=[run("10:52")])[0][0]
    sent, saved = go(monkeypatch, tmp_path, runs=RUNS)
    assert "not graded" in sent[0] and saved == []


def test_dry_run_and_early_run_send_and_save_nothing(monkeypatch, tmp_path):
    assert go(monkeypatch, tmp_path, "--dry-run", runs=RUNS, kite=Kite()) == ([], [])
    assert go(monkeypatch, tmp_path, runs=RUNS, kite=Kite(), now=NOW.replace(hour=14)) == ([], [])
