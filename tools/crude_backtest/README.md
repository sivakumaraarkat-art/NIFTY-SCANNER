# Crude alert backtest (20-Dec-2026)

- `crude_backtest.py` replays `crude_master_analyzer`'s bias rules at 10:00, 17:30, 19:30 and 21:00 IST and simulates the alert's ATM option. The stop is −18%, T1 is +25% and T2 is +50%, on 1 lot of 100 barrels, with charges and 0.5% slippage.
- `crude_grid.py` tries 4,320 rule variants. It tunes on 1 Oct–10 Nov and checks on 11 Nov–18 Dec.

**Inputs.** Place these next to the scripts before running:
- `CRUDEOIL27JANFUT.csv.gz`: 1-minute bars, from VM `~/NiftyScanner/backtest_data/crude_minute/`
- `cron_crude.log`: from VM `~/NiftyScanner/cron_logs/`, used to calibrate implied volatility from real ATM premiums

**Limits.**
- Kite has no expired options and no PCR history, so option prices are modelled with Black-76 (about 13% error against real premiums) and PCR points are left out.

**Results.**
- Old rules: PF 0.91.
- 17:30 + 19:30, strong signals only (technical gap > 60 of 85): PF 1.74, +₹90.8k on 1 lot, Sep–Dec 2026.
- Deployed to the VM on 20-Dec-2026, together with 10:00 and 21:00 as levels-only runs and one ATM card per alert.
