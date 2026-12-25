# Swing scan: 5-year backtest on NSE data vs Zerodha Kite data (24-Dec-2026)

Period: 235 Mondays, 28-Mar-2022 to 21-Dec-2026. Rs 1 lakh, live position and money limits, 0.25% charges, entry at Monday's open.
Not modelled: news/results filter, slippage (unless stated). Kite holds 693 usable stocks from a list picked on NSE turnover.

| Version | Source | Trades | Win | PF | Net Rs | Worst fall Rs |
|---|---|---:|---:|---:|---:|---:|
| As the 09:32 scan really runs | NSE | 186 | 46% | 1.27 | +23,937 | -13,876 |
| As the 09:32 scan really runs | Kite | 183 | 46% | 1.25 | +21,361 | -15,025 |
| Same, 0.2% slippage | NSE | 186 | 45% | 1.14 | +13,454 | -17,531 |
| Same, 0.2% slippage | Kite | 183 | 45% | 1.12 | +11,062 | -18,606 |
| Same, without the weak-NIFTY rule | NSE | 359 | 41% | 1.00 | -545 | -25,772 |
| Same, without the weak-NIFTY rule | Kite | 362 | 41% | 1.01 | +2,781 | -21,410 |
| Friday's completed candle | NSE | 359 | 40% | 0.93 | -13,966 | -33,733 |
| Friday's completed candle | Kite | 355 | 41% | 0.97 | -4,998 | -31,322 |

NIFTY over the same period: +47.1%. The 90% range for the average return per trade (09:32 version, NSE) is -0.25% to +1.11%, so the profit is not proven.

## How the 09:32 scan behaves
- Kite returns today's unfinished candle, so volume is far below average and the volume points (15-25) cannot be earned.
- Every simulated 09:32 pick scored exactly 80; 73 of the 86 recorded trades did too.
- BREAKOUT can then score at most 75 of the 80 needed, and no setup reaches 88, so a weak-NIFTY Monday (148 of 235) gives no picks at all.
- Using the completed candle instead tested worse. No live change made.

## Data comparison (711 stocks, 742,678 candles)
- Daily moves agree within 0.5 points on 99.87% of candles. Volume within 1% on 96%.
- Signals: 655 in both of 668 (NSE) / 666 (Kite); 652 with the same exit and return.
- Kite lacks 13 delisted or merged stocks (HDFC, MINDTREE, IDFC, PEL, ...).
- Kite adjusts bonuses, splits, rights and large dividends, but NOT several demergers: VEDL Apr-2026, SIEMENS Apr-2025, ABFRL May-2025, RAYMOND May-2025, ALLCARGO Nov-2025, STAR Dec-2024. These show as false crashes.
- NSE raw files are unadjusted. tools/backtest_nse_swing/build_nse.py adjusts bonuses, splits and demergers, not rights or dividends. CCAVENUE (Oct-2026) is still wrong. No simulated trade was held across any of these events.
- NSE serves another day's data for holidays, and its full file for 8-Aug-2022 is corrupt; both are handled.

Scripts: tools/backtest_nse_swing (download_nse, download_refs, build_nse, download_kite, backtest, compare_prices, check_disagreements).
Data: D:/NiftyScanner/backtest_data_local/nse_eod.
