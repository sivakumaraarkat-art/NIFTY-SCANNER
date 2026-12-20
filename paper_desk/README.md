# Paper Desk: NIFTY (NSE) + SENSEX (BSE) option paper trading

An animated local web UI that runs the repo's V16 rules and Hero Zero on live
Zerodha Kite option-chain data, with ₹30,000 of paper capital.
**Paper only: it never places orders.**

## Start and stop

Double-click `paper_desk\start_desk.bat` to start the server in the background
and open http://127.0.0.1:8000. Double-click `paper_desk\stop_desk.bat` to stop it.

Or from PowerShell in `D:\Hero-Zero\nifty_v14_7`:

```powershell
.\paper_desk\desk.ps1 start              # start in the background, open the browser
.\paper_desk\desk.ps1 start -AutoStart   # also start live paper trading once Kite connects
.\paper_desk\desk.ps1 status             # mode, engine, Kite, equity
.\paper_desk\desk.ps1 restart
.\paper_desk\desk.ps1 stop
```

If PowerShell blocks scripts, run them as
`powershell -ExecutionPolicy Bypass -File .\paper_desk\desk.ps1 start`.
Options: `-Port 8010` to use another port, `-NoBrowser` to skip opening the page.
With `-AutoStart` the server checks Kite every minute and starts the live engine
as soon as a valid token is in place. The server's output goes to
`paper_desk\data\server.log` (errors in `server.err.log`).

Without the scripts: `.\.venv\Scripts\python.exe paper_desk\server.py`, then go
to **Paper Test** and press **Start paper trading**.

## Connect Kite (live NSE/BSE data)

Kite access tokens expire every morning. Use either option:

1. **Copy the token from the VM** (this keeps the VM's V16 running): put the
   VM's `.kite_access_token` file in `D:\Hero-Zero\nifty_v14_7\`, then press
   *Check connection* on the Kite Connect tab.
2. **Log in from the desk**: set `KITE_API_SECRET` (or `.credentials.json` →
   `zerodha.api_secret`), set the Kite app's redirect URL to
   `http://127.0.0.1:8000/`, then press *Log in with Kite*. A new login can end
   the VM's session.

The API key is read from `.kite_api_key` or `.credentials.json`. Credentials
stay in local files and are never sent to the page.

## What runs

| Part | Source |
|---|---|
| Option chain, OI change, PCR, technicals, bias | `V16_ENGINE/scripts/index_oi_scanner_stage8.py` functions |
| 2-of-3 confirmation, caution flags | port of `index_oi_scanner_stage9.py` |
| V16 stops, locks, trail, stagnation | `V16_ENGINE/scripts/v16_rules.py` |
| Hero Zero gates | `V16_ENGINE/scripts/hero_zero_strategy.py` |

- **V16** (NIFTY on NFO, SENSEX on BFO):
  - Entries run from 09:15 to 15:00 and need a confirmed Stage 9 bias without
    caution, a matching technical bias, confidence MEDIUM or HIGH, and quality
    MODERATE or STRONG.
  - Contracts are CE for a bullish signal and PE for a bearish one, with a
    premium of ₹110–220 within 200 points of spot.
  - There is a 15-minute cooldown after a loss. A stopped-out contract is
    banned for the rest of the day.
  - An index locks after 2 losses in a row or −2R in a day.
  - Every position is force-closed at 15:25.
- **Hero Zero**:
  - Runs only on that index's own expiry day, from 14:00 to 15:20, using the
    repo's gates.
  - Premium ₹5–25, a 50% stop and a 3R target.
- **Sizing**:
  - Risk is 3% of equity per trade.
  - A trade is skipped if 1 lot would risk more than 6% of equity or costs
    more than the free cash.
  - Fills are at the ask on entry and the bid on exit.
  - Zerodha F&O charges (brokerage, STT, exchange fees, GST, stamp duty) are
    deducted.

**Limits, stated honestly:**
- This is the V16 *core*. The full engine's breakout, spike and structure
  gates are not included.
- SENSEX uses NIFTY's point settings ×3 (premium band, stops and targets).
  That scaling is untested.

## Simulated mode

The **Simulated (test)** switch uses generated prices, which are not market
data, to try the desk out while the market is closed. Simulated trades go to
`paper_desk/data/simulated/`. Live trades go to `paper_desk/data/live/`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s paper_desk\tests -v
```
