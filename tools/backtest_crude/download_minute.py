import sys, gzip, csv
from datetime import date, timedelta
sys.path.insert(0, ".")
from src.scanners.options_data_provider import get_kite_client
k = get_kite_client()
m = k.instruments("MCX")
futs = sorted([i for i in m if i["name"] == "CRUDEOIL" and i["instrument_type"] == "FUT"], key=lambda i: i["expiry"])[:2]
out = "/home/ubuntu/NiftyScanner/backtest_data/crude_minute"
import os; os.makedirs(out, exist_ok=True)
for f in futs:
    rows = []
    d = date(2026, 6, 1)
    while d <= date(2026, 12, 19):
        e = min(d + timedelta(days=59), date(2026, 12, 19))
        try:
            c = k.historical_data(f["instrument_token"], d, e, "minute")
        except Exception as ex:
            c = []
        rows += c; d = e + timedelta(days=1)
    print(f["tradingsymbol"], "expiry", f["expiry"], "minute rows", len(rows), "first", rows[0]["date"] if rows else None, "last", rows[-1]["date"] if rows else None)
    with gzip.open(f"{out}/{f['tradingsymbol']}.csv.gz", "wt", newline="") as fh:
        w = csv.writer(fh); w.writerow(["date", "open", "high", "low", "close", "volume"])
        for r in rows: w.writerow([r["date"].strftime("%Y-%m-%d %H:%M"), r["open"], r["high"], r["low"], r["close"], r["volume"]])
