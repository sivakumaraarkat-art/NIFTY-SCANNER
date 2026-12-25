"""Real 1-minute option prices on the entry day for every trade in intra_trades.csv (same cache as BTST). Restart continues."""
import sys, time
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import fy, btst_download as B
def main():
    fy.client(); t0 = time.time(); df = pd.read_csv(fy.OUT / "intra_trades.csv").dropna(subset=["ltp"]).sort_values("day", ascending=False)
    exps = B.expiry_list("NSE:RELIANCE-EQ"); cnt = {}
    def one(r):
        try:
            x = B.resolve(r, exps, min_dte=1)
            if isinstance(x, str): return x
            return "ok" if fy.bars(x[0], r.day, r.day, live=x[3] > B.LAST) else "no candles"
        except Exception as e: return "FAILED " + str(e)[:60]
    with ThreadPoolExecutor(8) as ex:
        for i, s in enumerate(ex.map(one, list(df.itertuples())), 1):
            cnt[s] = cnt.get(s, 0) + 1
            if i % 500 == 0 or i == len(df): print(i, len(df), round(time.time() - t0), "s", cnt, flush=True)
if __name__ == "__main__": main()
