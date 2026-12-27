# Fixing the 10-day swing plan (27-Dec-2026)

Plan frozen on Dec-2016 to Dec-2021 only: each Monday buy the best 3 of the 100 most-traded stocks by the strength + no-gap + calm score,
stop 1.5 ATR, NO fixed target, sell on day 10. No weak-NIFTY rule. Rs 1 lakh, live position and money limits, 0.25% charges + 0.2% slippage.

| Period | Role | Trades | Win | PF | Net Rs | Worst fall Rs | Random picks beaten |
|---|---|---:|---:|---:|---:|---:|---:|
| Oct-2010 to Dec-2016 | never used before | 473 | 47% | 1.13 | +30,679 | -27,035 | 100% |
| Dec-2016 to Dec-2021 | design data | 350 | 47% | 1.22 | +39,212 | -24,519 | - |
| 2022 to 2026 | second use | 370 | 42% | 0.99 | -2,525 | -27,953 | 74% |
| 2022 to 2026, old live rules | comparison | 203 | 38% | 0.82 | -20,339 | -30,828 | - |

- Same plan with the old target: PF 1.10 (2010-16), 0.91 (2022-26). Removing the target helps in every period.
- At 0.4% slippage: PF 1.03 and 0.90. The 90% range of average return per trade includes zero in both test periods.
- Without its best 5 trades 2010-16 falls to +Rs 8,121 and 2022-26 to -Rs 25,448.
- A wider stop looked better trade by trade, but not once the money limits were applied.
- 24 portfolio settings were compared on the design data; 2010-16 and 2022-26 are now both used.
- Entry is Monday's open in the test (live: 09:32). News/results filter not modelled.

Verdict: much better than the live rules, about break-even recently, not proven profitable. Paper only. Live script unchanged.
Scripts: tools/backtest_swing_10y (plan.py, plan2.py, dl_old.py, old_build.py, old_panel.py, final10.py). Data: backtest_data_local/nse_eod_2010.

## Live on paper from 28-Dec-2026 (user approved)
Version used: up to the 10 best stocks (not 3) while the Rs 1 lakh limit allows. PF 1.14 (2010-16), 1.24 (design), 1.06 (2022-26). This version was
chosen after seeing all results. Code: trade_selection/strong_calm_plan.py; `SWING_PLAN=old` in the VM .env goes back. The live news/results filter
and emergency news exit still apply and were not in the backtest. VM backup: ~/NiftyScanner/archives/swing_new_plan_20261227/before.tgz.

## Backtest with the live functions, Oct-2010 to Dec-2026 (27-Dec-2026)
Calls the deployed select / rank / money-limit / exit code (tools/backtest_swing_10y/live_bt.py, live_fix.py). 1,373 trades, 46% won.
Net on Rs 1 lakh: +164,057 (no slippage), **+97,128 (0.2%), PF 1.14**, +30,198 (0.4%). Worst fall 30,255. Longest losing run 20 trades.
Periods at 0.2%: 2010-16 +38,521 (PF 1.14); 2017-21 +51,763 (1.26, design data); 2022-26 +6,844 (1.03). 12 of 17 calendar years positive.
Without the best 10 trades: +42,767. NIFTY rose from 5,607 (21-Feb-2012) to 25,280.
Found: on the entry day the live exit checker records a stop at the stop price even when the 15:20 price is lower. It flattered the replay by
Rs 8,981 over 28 trades; the figures above use the 15:20 (daily close) price instead. Fixed in the live checker on 27-Dec-2026 (user approved).

## Same backtest on Fyers prices (27-Dec-2026)
670 of 811 stocks available (141 missing, mostly delisted, merged or renamed). Fyers daily moves match NSE's: about 70 of 1.17 million stock-days differ by more than 2%.
**Fyers' old volumes are wrong after splits/bonuses** (2014: YESBANK x0.20, TCS x0.50, JSWSTEEL x1.00 of traded volume while prices are adjusted), so
turnover is far too low and such stocks drop out of the 100 most traded. First run, using Fyers volumes: +47,479, PF 1.07 (not valid).
With NSE's true turnover for the 100-stock list and Fyers prices for everything else:

| 0.2% slippage | Trades | Win | PF | Net Rs |
|---|---:|---:|---:|---:|
| 2010-16 | 523 | 47% | 1.17 | +45,077 |
| 2017-21 | 419 | 48% | 1.26 | +53,038 |
| 2022-26 | 424 | 44% | 1.01 | +2,954 |
| All | 1,366 | 46% | 1.15 | +101,070 (worst fall -28,515) |

NSE all stocks: +97,128, PF 1.14. NSE same 670 stocks: +85,444, PF 1.12; 1,234 trades identical. 0% slippage +168,105; 0.4% +34,034.
Sensitivity: small random changes to the scores (sd 0.01) move the 16-year NSE profit between about +59,000 and +130,000 (5-95%), and 2022-26 between
about -22,000 and +19,000 (profitable in 42% of runs): recent years are break-even, not a proven profit.
