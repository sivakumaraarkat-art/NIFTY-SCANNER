"""Read-only checklist during an existing engine session; exits at 15:25 IST."""
import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import index_oi_scanner_stage8 as scanner
from entry_confirmation import EntryConfirmation, print_entry_confirmation


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cycles', type=int, default=0)
    args = parser.parse_args()
    kite = scanner.KiteConnect(api_key=scanner.API_KEY)
    kite.set_access_token(scanner.ACCESS_TOKEN)
    instruments = pd.DataFrame(kite.instruments('NFO'))
    options = instruments[(instruments.name == 'NIFTY') & instruments.instrument_type.isin(['CE', 'PE'])].copy()
    options['expiry'] = pd.to_datetime(options.expiry).dt.date
    today = datetime.now(scanner.IST).date()
    expiry = min(x for x in options.expiry.unique() if x >= today)
    token = scanner.get_index_historical_token(kite, 'NIFTY')
    tracker = EntryConfirmation()
    previous = {}
    output = Path(__file__).resolve().parent.parent / 'logs' / 'entry_checklist_latest.json'
    cycle = 0
    while not args.cycles or cycle < args.cycles:
        now = datetime.now(scanner.IST)
        if now.date() != today or (now.hour, now.minute) >= (15, 25):
            print('Checklist monitor stopped at session cutoff.', flush=True)
            return
        cycle += 1
        try:
            spot = float(kite.ltp(['NSE:NIFTY 50'])['NSE:NIFTY 50']['last_price'])
            atm = int((spot + scanner.STRIKE_STEP / 2) // scanner.STRIKE_STEP * scanner.STRIKE_STEP)
            frame = scanner.get_option_data(kite, options, expiry, atm)
            if frame.empty:
                raise ValueError('Option quotes unavailable')
            for i, row in frame.iterrows():
                old = previous.get(row.symbol)
                frame.loc[i, 'price_change'] = row.ltp - old[0] if old else 0
                frame.loc[i, 'oi_change'] = row.oi - old[1] if old else 0
            previous = {r.symbol: (r.ltp, r.oi) for _, r in frame.iterrows()}
            bars = scanner.get_3minute_candles(kite, token, interval='5minute')
            report = tracker.update(bars, frame, spot, expiry)
        except Exception as exc:
            tracker.reset()
            previous = {}
            report = tracker.update(None, None, 0, expiry)
            report['pending'][0] = f'Data unavailable: {type(exc).__name__}'
        report['checked_at'] = datetime.now(scanner.IST).isoformat()
        print(report['checked_at'], flush=True)
        print_entry_confirmation(report)
        print('CHECKLIST_JSON: ' + json.dumps(report), flush=True)
        temporary = output.with_suffix('.tmp')
        temporary.write_text(json.dumps(report, indent=2))
        temporary.replace(output)
        if not args.cycles or cycle < args.cycles:
            time.sleep(30)


if __name__ == '__main__':
    main()
