# BTST weekend / holiday hold backtest

10 years, cached 15-minute candles, live rules (stock CE sold at the open; NIFTY trend rule, stop/T1/11:00). Option prices are modelled (Black-Scholes, ATM, IV = 1.1 x 20-day realised vol), so absolute P&L is a proxy; the comparison between hold lengths is the point.

## Time value by trading session (the 10-year engine as is)

### Stock BTST (CE, sold at the open)

| Hold | Trades | Win % | Avg option return | Median | 5th pct | Avg net ₹ | Net ₹ | PF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 night (Mon-Thu) | 8,284 | 59.4 | +6.01% | +4.01% | -24.4% | 1,393 | 11,540,491 | 2.13 |
| Fri -> Mon (3 days) | 1,941 | 61.7 | +8.70% | +5.48% | -35.1% | 2,063 | 4,005,101 | 2.29 |
| holiday gap (2 days) | 342 | 52.0 | +2.41% | +1.23% | -39.8% | 496 | 169,487 | 1.23 |
| holiday gap (3 days) | 1 | 100.0 | +21.33% | +21.33% | +21.3% | 5,214 | 5,214 | inf |
| long holiday (4+ days) | 305 | 57.7 | +8.13% | +4.90% | -32.0% | 1,920 | 585,674 | 2.26 |

### NIFTY BTST

| Hold | Trades | Win % | Avg option return | Median | 5th pct | Avg net ₹ | Net ₹ | PF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 night (Mon-Thu) | 973 | 49.1 | +7.57% | -4.83% | -50.8% | 1,779 | 1,730,534 | 1.53 |
| Fri -> Mon (3 days) | 253 | 55.7 | +22.68% | +21.88% | -53.0% | 5,540 | 1,401,544 | 2.73 |
| holiday gap (2 days) | 44 | 47.7 | +1.10% | -15.42% | -73.4% | 175 | 7,717 | 1.04 |
| long holiday (4+ days) | 30 | 33.3 | -4.46% | -15.43% | -85.4% | -1,220 | -36,592 | 0.77 |

## Time value by calendar day (weekend decay charged)

### Stock BTST (CE, sold at the open)

| Hold | Trades | Win % | Avg option return | Median | 5th pct | Avg net ₹ | Net ₹ | PF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 night (Mon-Thu) | 8,284 | 51.5 | +3.10% | +1.07% | -27.2% | 667 | 5,525,994 | 1.43 |
| Fri -> Mon (3 days) | 1,941 | 34.7 | -3.61% | -7.11% | -46.8% | -1,007 | -1,954,059 | 0.69 |
| holiday gap (2 days) | 342 | 37.4 | -5.10% | -6.44% | -46.9% | -1,377 | -470,822 | 0.57 |
| holiday gap (3 days) | 1 | 100.0 | +8.70% | +8.70% | +8.7% | 2,062 | 2,062 | inf |
| long holiday (4+ days) | 305 | 25.6 | -9.03% | -12.61% | -48.9% | -2,358 | -719,121 | 0.42 |

### NIFTY BTST

| Hold | Trades | Win % | Avg option return | Median | 5th pct | Avg net ₹ | Net ₹ | PF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 night (Mon-Thu) | 973 | 40.9 | +0.24% | -15.42% | -57.5% | -47 | -45,700 | 0.99 |
| Fri -> Mon (3 days) | 253 | 28.1 | -11.15% | -29.67% | -83.1% | -2,882 | -729,041 | 0.65 |
| holiday gap (2 days) | 44 | 34.1 | -17.34% | -17.91% | -86.7% | -4,418 | -194,387 | 0.39 |
| long holiday (4+ days) | 30 | 6.7 | -54.82% | -63.24% | -100.0% | -13,752 | -412,554 | 0.12 |

## Real alerts, real option candles (39 saved batches, Oct-Dec 2026)

65 contracts still listed on Kite were graded on next-session minute candles with the live rules
(117 had expired). Function: weekend_backtest_engine.grade_btst_candidate.

| Hold | Trades | Win % | Avg option return | Net ₹ | PF |
|---|---:|---:|---:|---:|---:|
| 1 night | 53 | 47.2 | -1.5% | -25,255 | 0.75 |
| Fri -> Mon (3 days) | 12 | 58.3 | +5.7% | +11,003 | 2.00 |

## Verdict (20-Dec-2026)

No rule change. The model says it all depends on how much weekend time value the market
has already taken out of Friday's 15:00 premium: none (session model, Friday holds look fine) or all
(calendar model, Friday and holiday holds lose). Our 12 real Friday holds made money, so the
worst case is not what we see. Sample is small: review again after ~30 Friday holds.
Watch: Thu 24-Dec -> Mon 28-Dec (Christmas) is a 4-day hold; the calendar model's worst bucket.
