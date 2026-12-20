"""Render the alert types that need market-day data, from saved files, into the sandbox capture folder.

Run inside a sandbox copy of the repo with TG_CAPTURE_DIR set (see tools/tg_preview). Nothing is sent.
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
LOGS = ROOT / "logs"
CAP = Path(os.environ.get("TG_CAPTURE_DIR", "/tmp/tgsandbox/capture"))
CAP.mkdir(parents=True, exist_ok=True)


def save(label, text):
    (CAP / f"{label}__{int(time.time() * 1000)}.json").write_text(
        json.dumps({"label": label, "method": "sendMessage", "payload": {"text": text, "parse_mode": "HTML"}},
                   ensure_ascii=False), encoding="utf-8")
    print(f"{label}: {len(text)} chars")


def latest(pattern):
    files = sorted(LOGS.glob(pattern))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def run(label, fn):
    try:
        fn()
    except Exception as exc:  # keep going: one broken renderer must not hide the others
        print(f"{label}: FAILED {type(exc).__name__}: {exc}")


from telegram_alerts import options_alert_sender as oas  # noqa: E402
from telegram_alerts import hero_zero_cards as hz  # noqa: E402


def btst_scan():
    b = latest("btst_alert_batch_*.json")
    sel = [c for c in b["selected_candidates"] if c.get("option_type") == "CE" or "NIFTY" in c["symbol"]]
    n_index = sum(1 for c in sel if c["symbol"] in ("NIFTY", "SENSEX", "BANKNIFTY"))
    save("20_btst_scan", oas.render_options_scan(sel, is_btst=True, batch_id=b.get("batch_id"),
                                                 n_stock=len(sel) - n_index, n_index=n_index))


def intraday_scan():
    files = sorted(LOGS.glob("intraday_scan_powerful_sl_*.json"))
    for f in reversed(files):
        d = json.loads(f.read_text(encoding="utf-8"))
        cands = d.get("candidates") or []
        if cands:
            save("21_intraday_scan", oas.render_options_scan(cands[:2], is_btst=False, n_stock=len(cands[:2])))
            return
    print("21_intraday_scan: no saved candidates")


def btst_exit():
    b = latest("btst_alert_batch_*.json")
    c = b["selected_candidates"][0]
    r = {"symbol": c["symbol"], "option_symbol": c["option_symbol"], "entry_price": c["entry_price"],
         "current_price": round(c["entry_price"] * 1.06, 2), "powerful_sl": c["powerful_sl"], "gap_pct": 6.0,
         "market_condition": "gap_up", "t1": c["t1"], "t2": c["t2"], "action": "EXIT_100", "lots": c["recommended_qty"],
         "lot_size": c["lot_size"]}
    save("22_btst_exit_SAMPLE", oas.render_btst_exit(r))


def hero_scan():
    d = latest("sensex_hero_zero_*.json") or latest("nifty_hero_zero_*.json")
    save("23_hero_zero_scan", hz.render_scan("SENSEX", d["candidates"][:2], "02:30 PM", budget=1500))
    c = d["candidates"][0]
    save("24_hero_gtt_placed_SAMPLE", hz.render_gtt_placed("SENSEX", 123456789, c.get("option_symbol", "SENSEX"),
                                                           float(c["ltp"]) + 0.5, float(c["ltp"]) + 1.0,
                                                           int(c.get("total_shares", 80)), c.get("recommended_qty", 4),
                                                           loss_at_stop=float(c.get("max_risk", 0))))


def sentinel():
    from src.scanners import gtt_fill_sentinel as g
    save("25_gtt_oco_attached_SAMPLE", g.render_oco_attached("SUNPHARMA26DEC2160CE", "NFO", 1050, 28.2, "NRML",
                                                             23.97, 34.55, 38.78, 987654, False))
    save("26_gtt_target_attached_SAMPLE", g.render_target_attached("NIFTY26D2225750CE", "NFO", 130, 12.5, "NRML",
                                                                   25.0, 50.0, 987655))


def crude():
    from src.scanners import crude_master_analyzer as cma
    p = {"bias": "BULLISH", "future_ltp": 7512.0, "vwap": 7488.0, "rsi14": 58, "pcr": 1.12, "max_pain": 7500,
         "major_support": 7400, "major_resistance": 7650, "conviction": 72,
         "pivots": {"s2": 7350, "s1": 7420, "pivot": 7480, "r1": 7560, "r2": 7640}}
    plan = {"role": "PRIMARY ATM", "tradingsymbol": "CRUDEOIL27JAN7500CE", "type": "CE", "ltp": 300.0,
            "sl": 246.0, "t1": 375.0, "t2": 450.0, "spread_pct": 0.3, "oi": 1000, "capital_1lot": 30000,
            "risk_1lot": 5400, "barrels_per_lot": 100, "lot_size": 1}
    save("27_crude_signal_SAMPLE", cma.render_crude_signal(p, "CRUDEOIL27JANFUT", 0.4, [plan]))


def intraday_4pm():
    from src.scanners import daily_4pm_intraday_summary as s
    state = json.loads((LOGS / "intraday_trade_state.json").read_text(encoding="utf-8"))
    days = sorted({t.get("trade_date") for t in state.get("trades", {}).values() if t.get("trade_date")})
    day = days[-1] if days else None

    def load_trades():
        tr = [t for t in state["trades"].values() if t.get("trade_date") == day]
        tr.sort(key=lambda t: t.get("signal_time", ""))
        return tr, len(list(LOGS.glob(f"intraday_scan_powerful_sl_{day}_*.json")))
    s.load_trades = load_trades
    s.reconcile_final_eod_trades = lambda: None
    text = s.render_report()
    save("28_intraday_4pm", text) if text else print("28_intraday_4pm: no trades on", day)


for name, fn in [("btst_scan", btst_scan), ("intraday_scan", intraday_scan), ("btst_exit", btst_exit),
                 ("hero_scan", hero_scan), ("sentinel", sentinel), ("crude", crude), ("intraday_4pm", intraday_4pm)]:
    run(name, fn)
