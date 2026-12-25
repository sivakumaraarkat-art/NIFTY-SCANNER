"""Download NSE corporate actions (monthly, 4 at a time), renamed symbols and the ETF list."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parents[3] / "backtest_data_local" / "nse_eod"
PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-actions"
API = "https://www.nseindia.com/api/corporates-corporateActions"
START, END = date(2021, 12, 1), date(2026, 12, 24)


def session():
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "*/*", "Referer": PAGE})
    try:
        s.get(PAGE, timeout=8)
    except requests.RequestException:
        pass                                    # only for cookies; the retry below opens a new session
    return s


def month(d):
    last = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    p = {"index": "equities", "from_date": f"{d:%d-%m-%Y}", "to_date": f"{min(END, last):%d-%m-%Y}"}
    for attempt in range(6):
        try:
            r = session().get(API, params=p, timeout=15)
            if r.status_code == 200 and r.json():
                return r.json()
        except (requests.RequestException, ValueError):
            pass
        time.sleep(2 * (attempt + 1))
    raise SystemExit(f"failed or empty: {p}")


def main():
    months, d = [], START
    while d <= END:
        months.append(d)
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    with ThreadPoolExecutor(4) as ex:
        parts = list(ex.map(month, months))
    rows = [x for p in parts for x in p]
    (OUT / "corporate_actions.json").write_text(json.dumps(rows))
    print(len(rows), "corporate actions; smallest month", min(map(len, parts)), "largest", max(map(len, parts)))
    for f in ("symbolchange.csv", "eq_etfseclist.csv"):
        r = requests.get("https://nsearchives.nseindia.com/content/equities/" + f, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        r.raise_for_status()
        (OUT / f).write_bytes(r.content)


if __name__ == "__main__":
    main()
