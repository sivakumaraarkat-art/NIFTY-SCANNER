"""Kite daily candles for the stocks in kite_symbols.txt. Runs on the VM (needs its Kite login) but saves nothing there.

From the PC (Git Bash), D = backtest_data_local/nse_eod:
  B64=$(base64 -w0 download_kite.py)
  tr -d '\\r' < $D/kite_symbols.txt | ssh -i KEY ubuntu@VM "cd ~/NiftyScanner/STOCK_SWING_V1_updated && \\
    ../venv/bin/python -c \\"import base64;exec(base64.b64decode('$B64').decode())\\"" > $D/kite_daily.csv
"""
import sys
import time

sys.path.insert(0, ".")
from configuration.swing_trade_settings import load_settings  # noqa: E402
from zerodha_market_data.zerodha_connection import create_zerodha_client  # noqa: E402

kite = create_zerodha_client(load_settings())
token = {i["tradingsymbol"]: i["instrument_token"] for i in kite.instruments("NSE") if i["segment"] in ("NSE", "INDICES")}
for sym in [s.strip() for s in sys.stdin if s.strip()]:
    if sym not in token and sym + "-BE" not in token:
        print("missing", sym, file=sys.stderr)
        continue
    for attempt in range(4):
        t0 = time.monotonic()
        try:
            rows = kite.historical_data(token.get(sym) or token[sym + "-BE"], "2021-12-24", "2026-12-24", "day")
            break
        except Exception as exc:                      # rate limit or network: wait, then retry
            time.sleep(2 * (attempt + 1))
            err = exc
    else:
        print("failed", sym, str(err)[:80], file=sys.stderr)
        continue
    for r in rows:
        print(f"{sym},{r['date']:%Y-%m-%d},{r['open']},{r['high']},{r['low']},{r['close']},{r['volume']}")
    time.sleep(max(0, 0.42 - (time.monotonic() - t0)))
