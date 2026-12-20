"""Download 1-minute Kite candles for the F&O stock universe + NIFTY + India VIX (resumable).

Run on the VM from ~/NiftyScanner/STOCK_SWING_V1_updated:
    python3 /path/fetch_intraday_1y.py --out ~/NiftyScanner/backtest_data/intraday_1y
"""
import argparse
import csv
import gzip
import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from src.scanners.options_data_provider import get_kite_client  # noqa: E402

INDEXES = {"NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "BANKEX"}


def chunks(start, end, days):
    d = start
    while d <= end:
        e = min(end, d + timedelta(days=days - 1))
        yield d, e
        d = e + timedelta(days=1)


def fetch(kite, token, start, end, interval):
    for attempt in range(5):
        try:
            time.sleep(0.36)
            data = kite._get("market.historical", url_args={"instrument_token": token, "interval": interval},
                             params={"from": f"{start:%Y-%m-%d} 00:00:00", "to": f"{end:%Y-%m-%d} 23:59:59",
                                     "interval": interval, "continuous": 0, "oi": 0})
            return data.get("candles", [])
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if "Too many" in msg or "429" in msg or "timed out" in msg.lower():
                time.sleep(2 + attempt * 3)
                continue
            print(f"  error {token} {start}: {type(exc).__name__}: {msg[:120]}", flush=True)
            return None
    return None


def write(path, rows):
    import os
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    with gzip.open(tmp, "wt", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "open", "high", "low", "close", "volume"])
        for r in rows:  # raw Kite rows: [ts, open, high, low, close, volume]
            w.writerow([str(r[0])[:16].replace("T", " "), *r[1:6]])
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", default="2025-12-01")
    ap.add_argument("--end", default="2026-12-18")
    ap.add_argument("--daily-start", default="2024-10-01")
    ap.add_argument("--offset", type=float, default=0.0, help="start this fraction into the list (parallel workers)")
    args = ap.parse_args()
    out = Path(args.out).expanduser()
    (out / "minute").mkdir(parents=True, exist_ok=True)
    (out / "day").mkdir(parents=True, exist_ok=True)
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)

    kite = get_kite_client()
    if kite is None:
        print("Kite session unavailable")
        return 1
    nfo = kite.instruments("NFO")
    nse = {i["tradingsymbol"]: i for i in kite.instruments("NSE")}
    names = sorted({i["name"] for i in nfo if i["segment"] == "NFO-FUT" and i["name"] not in INDEXES})
    lots = {}
    for i in nfo:
        if i["segment"] == "NFO-OPT" and i["name"] in names:
            lots.setdefault(i["name"], int(i["lot_size"]))
    universe = {}
    for n in names:
        if n in nse:
            universe[n] = {"token": nse[n]["instrument_token"], "lot_size": lots.get(n, 0)}
    universe["NIFTY 50"] = {"token": 256265, "lot_size": 0}
    universe["INDIA VIX"] = {"token": 264969, "lot_size": 0}
    if args.offset == 0:
        (out / "universe.json").write_text(json.dumps(universe, indent=1))
    print(f"{len(universe)} instruments", flush=True)

    calls = 0
    items = list(universe.items())
    cut = int(len(items) * args.offset)
    items = items[cut:] + items[:cut]
    for k, (sym, info) in enumerate(items, 1):
        safe = sym.replace(" ", "_").replace("&", "AND")
        dpath = out / "day" / f"{safe}.csv.gz"
        if not dpath.exists():
            rows = []
            for a, b in chunks(date.fromisoformat(args.daily_start), end, 1900):
                rows += fetch(kite, info["token"], a, b, "day") or []
                calls += 1
            write(dpath, rows)
        for a, b in chunks(start, end, 55):
            mpath = out / "minute" / f"{safe}_{a:%Y%m%d}.csv.gz"
            if mpath.exists():
                continue
            rows = fetch(kite, info["token"], a, b, "minute")
            calls += 1
            if rows is None:
                continue
            write(mpath, rows)
        if k % 10 == 0:
            print(f"{k}/{len(universe)} done, {calls} calls, {datetime.now():%H:%M:%S}", flush=True)
    print("ALL DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
