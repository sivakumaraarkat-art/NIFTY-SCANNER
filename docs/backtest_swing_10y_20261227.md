# Swing scan: 10-year backtest on NSE data (27-Dec-2026)

493 Mondays, 26-Dec-2016 to 21-Dec-2026. Rs 1 lakh, live score, weak-NIFTY, sector, position and money limits. Entry at Monday's open,
exit at target, stop or 10 days. 0.25% charges. NSE official prices, delisted companies included. Not modelled: news/results filter.

| Test | Trades | Win | PF | Net Rs | Worst fall Rs |
|---|---:|---:|---:|---:|---:|
| Most-traded first (closest to live), no slippage | 423 | 39% | 0.88 | -25,742 | -49,547 |
| Same, 0.2% slippage | 423 | 39% | 0.80 | -47,493 | -67,126 |
| 200 random orders, 0.2% slippage (median) | - | - | 0.85 | -37,395 | -54,533 |
| No weak-NIFTY rule, 0.2% slippage (alphabetical-type order) | 771 | 38% | 0.79 | -92,321 | -98,278 |

- 0 of 200 random orders made money after slippage. 90% range of average return per trade: -1.08% to -0.20%.
- Years positive after slippage (live-like order): 2017 and 2023 only. NIFTY +217% over the period (price only).
- Every executed pick scored exactly 80, so when picks exceed the money limit the choice between them is arbitrary.
- The 24-Dec 5-year result (PF 1.27, +Rs 23,937) had identical signals but a lucky order among ties. It should not be relied on.

Run order (tools/backtest_swing_10y): dl.py, run_scan.py build, run_scan.py, ev.py, order.py. Data: backtest_data_local/nse_eod_10y.
