"""Download NSE's official end-of-day files (stocks with volume, and index closes) for a date range. Resumable.

Run:  python tools/backtest_nse_swing/download_nse.py 2021-12-24 2026-12-24
"""
import io
import sys
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

OUT = Path(__file__).resolve().parents[3] / "backtest_data_local" / "nse_eod"
BASE = "https://nsearchives.nseindia.com/"
KINDS = {"stocks": "products/content/sec_bhavdata_full_{}.csv", "indices": "content/indices/ind_close_all_{}.csv"}


def fill_2022_08_08():
    """NSE's full file for this day is corrupt; its older-format file is good. Saved in the full file's layout."""
    r = requests.get(BASE + "content/historical/EQUITIES/2022/AUG/cm08AUG2022bhav.csv.zip", headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    df = pd.read_csv(zipfile.ZipFile(io.BytesIO(r.content)).open("cm08AUG2022bhav.csv"))
    df["DATE1"], df["TURNOVER_LACS"] = "08-Aug-2022", df.TOTTRDVAL / 1e5
    df = df.rename(columns={"OPEN": "OPEN_PRICE", "HIGH": "HIGH_PRICE", "LOW": "LOW_PRICE", "CLOSE": "CLOSE_PRICE", "TOTTRDQTY": "TTL_TRD_QNTY"})
    df.to_csv(OUT / "stocks" / "2022-08-08.csv", index=False)


def main():
    if not (OUT / "stocks" / "2022-08-08.csv").exists():
        fill_2022_08_08()
    d, end = (date.fromisoformat(x) for x in sys.argv[1:3])
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0"
    got = {k: 0 for k in KINDS}
    missing, failed = [], []
    for k in KINDS:
        (OUT / k).mkdir(parents=True, exist_ok=True)
    while d <= end:
        for kind, url in KINDS.items():
            f = OUT / kind / f"{d:%Y-%m-%d}.csv"
            if f.exists():
                got[kind] += 1
                continue
            for attempt in range(4):
                try:
                    r = s.get(BASE + url.format(f"{d:%d%m%Y}"), timeout=30)
                except requests.RequestException:
                    time.sleep(3 * (attempt + 1))
                    continue
                if r.status_code == 200 and b"," in r.content[:200] and b"<html" not in r.content[:500].lower():
                    f.write_bytes(r.content)
                    got[kind] += 1
                    break
                if r.status_code == 404:
                    missing.append(f"{d} {kind}")
                    break
                time.sleep(3 * (attempt + 1))
            else:
                failed.append(f"{d} {kind}")
            time.sleep(0.25)
        d += timedelta(days=1)
    print("files", got)
    print("weekday 404s (holidays expected):", [m for m in missing if date.fromisoformat(m[:10]).weekday() < 5])
    print("FAILED:", failed)


if __name__ == "__main__":
    main()
