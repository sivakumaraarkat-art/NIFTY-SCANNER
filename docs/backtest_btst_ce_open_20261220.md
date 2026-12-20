# Scanner rule-change backtest — 20 Dec 2026 08:33 IST

Account size ₹500,000; charges per round trip use the Zerodha options model in strategy_rules.py (brokerage ₹20/order, STT 0.15% on sell, NSE 0.03503%, stamp 0.003%, GST 18%). Kite calls: 354.

Limits: filters only remove trades (no replacement picks are invented); full re-simulation needs contracts Kite still lists; trigger-price fills except gaps, which fill at the open.
## Intraday options

559 closed trades from the monitor's state file (20261015 to 20261218). Old-rule P&L is the recorded outcome; charges are added to every variant. Variants are cumulative (each adds one rule).

### Rule filters (recorded outcomes)

| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg net ₹ | Max drawdown ₹ | Worst day ₹ | Losing days |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A. Old rules (as recorded) | 559 | 58.3 | 128,677 | 58,362 | 70,315 | 126 | -86,463 | -53,460 | 19/42 |
| B. + no entries after 13:00 | 466 | 60.1 | 179,258 | 49,073 | 130,186 | 279 | -47,781 | -46,563 | 16/41 |
| C. + PE only in bearish NIFTY | 314 | 57.3 | 100,993 | 33,679 | 67,314 | 214 | -55,897 | -46,563 | 20/41 |
| C2. + also no CE in bearish NIFTY | 264 | 57.6 | 79,652 | 28,169 | 51,483 | 195 | -58,361 | -39,426 | 18/41 |

### Score de-inflation (207 trades with archived scan records)

| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg net ₹ | Max drawdown ₹ | Worst day ₹ | Losing days |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B (scan-matched trades only) | 207 | 38.6 | 25,552 | 23,969 | 1,583 | 8 | -47,781 | -46,563 | 11/23 |
| D. + de-inflated score >= 88 | 143 | 39.2 | 19,691 | 16,288 | 3,403 | 24 | -32,723 | -20,246 | 11/23 |
| D. + de-inflated score >= 90 | 119 | 40.3 | 19,972 | 13,590 | 6,381 | 54 | -23,847 | -20,246 | 10/22 |
| D. + de-inflated score >= 92 | 60 | 33.3 | -35,491 | 6,826 | -42,318 | -705 | -61,770 | -15,607 | 12/19 |

### Underlying realised volatility (correctly annualised, 466 trades after rule B)

| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg net ₹ | Max drawdown ₹ | Worst day ₹ | Losing days |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| RV 0-30% | 326 | 61.3 | 109,817 | 34,143 | 75,674 | 232 | -42,985 | -34,138 | 19/41 |
| RV 30-40% | 130 | 56.2 | 60,197 | 14,012 | 46,185 | 355 | -20,319 | -11,251 | 13/32 |
| RV 40-50% | 10 | 70.0 | 9,244 | 918 | 8,327 | 833 | -3,849 | -2,039 | 3/10 |
| RV 50-60% | 0 | 0.0 | 0 | 0 | 0 | 0 | 0 | 0 | 0/0 |
| RV 60-75% | 0 | 0.0 | 0 | 0 | 0 | 0 | 0 | 0 | 0/0 |
| RV 75-∞% | 0 | 0.0 | 0 | 0 | 0 | 0 | 0 | 0 | 0/0 |

Re-simulated 120 trades from Kite minute candles (contracts still listed). The simulator matched the recorded exit on 119/120 trades (99%).

### Time stop (re-simulated subset, after rule B)

| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg net ₹ | Max drawdown ₹ | Worst day ₹ | Losing days |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Re-simulated, no time stop | 120 | 43.3 | 36,894 | 13,358 | 23,536 | 196 | -31,427 | -15,877 | 9/16 |
| Time stop 60 min, need +0% (34 stopped) | 120 | 35.8 | 32,259 | 13,349 | 18,910 | 158 | -26,603 | -10,432 | 8/16 |
| Time stop 60 min, need +3% (42 stopped) | 120 | 40.0 | 29,821 | 13,344 | 16,477 | 137 | -25,765 | -12,739 | 7/16 |
| Time stop 75 min, need +3% (36 stopped) | 120 | 40.8 | 53,549 | 13,390 | 40,159 | 335 | -22,514 | -11,384 | 7/16 |
| Time stop 90 min, need +3% (33 stopped) | 120 | 43.3 | 53,997 | 13,391 | 40,606 | 338 | -26,553 | -13,293 | 8/16 |
| Time stop 90 min, need +5% (36 stopped) | 120 | 44.2 | 47,238 | 13,378 | 33,860 | 282 | -26,553 | -13,293 | 9/16 |
| Time stop 120 min, need +3% (34 stopped) | 120 | 40.8 | 28,584 | 13,342 | 15,242 | 127 | -31,829 | -14,577 | 9/16 |

## BTST

75 selected contracts from 16 sessions (2026-11-25 to 2026-12-17). 65 repriced from next-morning Kite minute candles (gap below the stop fills at the open, 50% at T1 then breakeven trail, flat by 11:00); 10 expired contracts use the 11 AM price from the audit log.
Exit mix (old rules): SL_HIT 30, AUDIT_1100_MTM 10, GAP_THROUGH_SL 9, T1_T2 8, EXIT_1100 6, T1_THEN_1100 5, T1_THEN_BE 5, GAP_ABOVE_T2 2

### BTST variants (cumulative)

| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg net ₹ | Max drawdown ₹ | Worst day ₹ | Losing days |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A. Old rules (recorded size) | 75 | 34.7 | -59,254 | 8,172 | -67,426 | -899 | -77,879 | -24,982 | 12/16 |
| B. + drop forced fallback picks | 75 | 34.7 | -59,254 | 8,172 | -67,426 | -899 | -77,879 | -24,982 | 12/16 |
| C. + index only with NIFTY trend | 63 | 34.9 | -44,907 | 6,904 | -51,811 | -822 | -64,425 | -18,876 | 11/15 |
| D. + skip results within 3 days | 63 | 34.9 | -44,907 | 6,904 | -51,811 | -822 | -64,425 | -18,876 | 11/15 |
| E. + de-inflated score >= min | 61 | 34.4 | -49,273 | 6,685 | -55,958 | -917 | -68,572 | -18,876 | 11/15 |
| F. + gap sizing 35% + recomputed targets | 8 | 62.5 | 8,754 | 601 | 8,152 | 1,019 | -1,737 | -1,737 | 2/6 |
| F. + gap sizing 40% + recomputed targets | 8 | 62.5 | 8,754 | 601 | 8,152 | 1,019 | -1,737 | -1,737 | 2/6 |
| F. + gap sizing 45% + recomputed targets | 6 | 50.0 | 3,674 | 439 | 3,235 | 539 | -1,737 | -1,737 | 3/5 |

9 trades gapped through the stop at the open; average open vs entry -23.0% (worst -41.0%), against a planned stop of about -15%.

### Stock CE only + sell at the open (65 trades with Kite candles)

| Variant | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | Avg net ₹ | Max drawdown ₹ | Worst day ₹ | Losing days |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1. Old rules (recorded size, stop/target to 11:00) | 65 | 35.4 | -44,733 | 7,160 | -51,892 | -798 | -62,345 | -18,254 | 9/15 |
| 2. + stock CE only | 33 | 39.4 | 4,545 | 3,685 | 860 | 26 | -28,330 | -14,093 | 6/15 |
| 3. + stocks sold at the 09:15 open | 33 | 57.6 | 25,946 | 3,726 | 22,220 | 673 | -16,148 | -13,814 | 6/15 |
| 4. All new rules (filters C-E, 40% gap sizing, CE only, open exit) | 1 | 0.0 | -1,312 | 74 | -1,386 | -1,386 | -1,386 | -1,386 | 1/1 |
| 5. All new rules, recorded size (sizing effect removed) | 27 | 59.3 | 18,044 | 3,031 | 15,013 | 556 | -8,009 | -7,837 | 5/14 |
|    Stock CE only, old rules | 29 | 37.9 | 3,165 | 3,213 | -48 | -2 | -31,400 | -9,677 | 7/15 |
|    Stock CE, sold at the open | 29 | 58.6 | 24,567 | 3,254 | 21,313 | 735 | -8,009 | -7,837 | 5/15 |
|    Stock PE only, old rules | 32 | 31.2 | -49,278 | 3,475 | -52,752 | -1,649 | -60,062 | -19,005 | 10/15 |
|    Stock PE, sold at the open | 32 | 43.8 | -25,923 | 3,519 | -29,443 | -920 | -40,943 | -16,540 | 10/15 |
