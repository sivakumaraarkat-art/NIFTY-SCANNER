# Swing trade: how long to hold at most?

Live exit rules on daily candles; returns are per trade on the whole position, after ~0.25% delivery charges. 'Return per day held' is the average return divided by days the money was tied up: it measures how hard the capital works.

### Part 1 · your real swing trades, re-run on real daily candles

55 real trades (entries 2026-11-01 to 2026-12-20). A hold length only counts trades that have already had that many trading days, so longer limits have fewer, older trades.

| Max hold | Trades | Win % | Avg return | Median | PF | Avg days held | Return per day held | Closed by time limit |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5 days | 51 | 54.9 | -1.25% | +0.63% | 0.54 | 4.4 | -0.286% | 71% |
| 7 days | 51 | 43.1 | -1.34% | -1.10% | 0.55 | 5.8 | -0.232% | 69% |
| 10 days | 44 | 40.9 | -1.61% | -0.89% | 0.52 | 7.3 | -0.220% | 52% |
| 15 days | 39 | 46.2 | -1.49% | -1.76% | 0.61 | 9.2 | -0.162% | 44% |
| 20 days | 33 | 33.3 | -1.90% | -3.58% | 0.59 | 9.7 | -0.195% | 27% |
| 30 days | 28 | 25.0 | -3.08% | -4.19% | 0.44 | 8.3 | -0.371% | 0% |

### Part 2 · 10 years, 41 stocks, every weekday signal

| Max hold | Trades | Win % | Avg return | Median | PF | Avg days held | Return per day held | Closed by time limit |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5 days | 2,924 | 46.1 | -0.15% | -0.37% | 0.91 | 4.4 | -0.034% | 76% |
| 7 days | 2,551 | 44.7 | -0.15% | -0.63% | 0.92 | 5.9 | -0.025% | 68% |
| 10 days | 2,230 | 45.7 | -0.08% | -0.62% | 0.96 | 7.8 | -0.010% | 59% |
| 15 days | 1,859 | 44.4 | +0.05% | -1.43% | 1.02 | 10.6 | +0.004% | 49% |
| 20 days | 1,662 | 42.1 | +0.12% | -2.36% | 1.05 | 12.8 | +0.010% | 39% |
| 30 days | 1,473 | 41.8 | +0.27% | -3.06% | 1.09 | 16.0 | +0.017% | 26% |

### Part 2 · breakout only

| Max hold | Trades | Win % | Avg return | Median | PF | Avg days held | Return per day held | Closed by time limit |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5 days | 2,057 | 46.6 | -0.19% | -0.31% | 0.89 | 4.6 | -0.041% | 80% |
| 7 days | 1,767 | 45.0 | -0.20% | -0.54% | 0.89 | 6.2 | -0.033% | 73% |
| 10 days | 1,518 | 46.5 | -0.14% | -0.34% | 0.93 | 8.2 | -0.017% | 64% |
| 15 days | 1,280 | 45.8 | +0.04% | -0.87% | 1.02 | 11.3 | +0.004% | 55% |
| 20 days | 1,132 | 42.7 | +0.04% | -2.40% | 1.02 | 13.7 | +0.003% | 44% |
| 30 days | 1,000 | 42.8 | +0.31% | -3.37% | 1.10 | 17.4 | +0.018% | 30% |

### Part 2 · pullback only

| Max hold | Trades | Win % | Avg return | Median | PF | Avg days held | Return per day held | Closed by time limit |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5 days | 867 | 45.0 | -0.07% | -0.61% | 0.96 | 4.1 | -0.018% | 65% |
| 7 days | 784 | 44.0 | -0.02% | -0.94% | 0.99 | 5.4 | -0.004% | 58% |
| 10 days | 712 | 44.0 | +0.04% | -1.48% | 1.02 | 7.0 | +0.006% | 49% |
| 15 days | 579 | 41.3 | +0.05% | -2.11% | 1.02 | 9.0 | +0.006% | 37% |
| 20 days | 530 | 40.8 | +0.30% | -2.31% | 1.12 | 10.9 | +0.027% | 29% |
| 30 days | 473 | 39.5 | +0.19% | -2.56% | 1.07 | 13.1 | +0.014% | 18% |

### Average return per trade by year (every weekday signal)

| Year | 5d | 7d | 10d | 15d | 20d | 30d | best |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2017 | -0.77% | -0.86% | -0.64% | -0.05% | +0.03% | -0.45% | 20d |
| 2018 | -0.27% | -0.45% | -0.01% | -0.31% | +0.20% | +0.15% | 20d |
| 2019 | -0.40% | -0.73% | -0.68% | -0.43% | -0.61% | -0.49% | 5d |
| 2020 | +0.62% | +0.83% | +1.10% | +1.66% | +1.83% | +2.16% | 30d |
| 2021 | +0.03% | +0.06% | +0.07% | +0.13% | +0.30% | +0.49% | 30d |
| 2022 | -0.49% | -0.43% | -0.65% | -0.71% | -0.81% | -0.43% | 30d |
| 2023 | +0.15% | +0.25% | +0.48% | +0.60% | +0.95% | +1.38% | 30d |
| 2024 | -0.23% | -0.22% | -0.25% | -0.02% | -0.05% | -0.14% | 15d |
| 2025 | -0.21% | -0.07% | -0.07% | +0.06% | +0.05% | +0.54% | 30d |
| 2026 | -0.86% | -0.90% | -1.10% | -1.36% | -1.67% | -2.23% | 5d |

Years each limit was best: 5d 2, 7d 0, 10d 0, 15d 1, 20d 2, 30d 5

### Part 2 · 10 years, 41 stocks, Friday close signal, Monday entry (like the live scan)

| Max hold | Trades | Win % | Avg return | Median | PF | Avg days held | Return per day held | Closed by time limit |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5 days | 1,245 | 45.4 | -0.28% | -0.41% | 0.83 | 4.5 | -0.062% | 76% |
| 7 days | 1,243 | 44.8 | -0.26% | -0.50% | 0.86 | 6.0 | -0.043% | 69% |
| 10 days | 1,103 | 42.9 | -0.20% | -0.79% | 0.90 | 8.0 | -0.025% | 62% |
| 15 days | 1,007 | 42.9 | -0.01% | -1.47% | 1.00 | 10.8 | -0.001% | 51% |
| 20 days | 934 | 41.5 | +0.09% | -2.65% | 1.03 | 13.2 | +0.007% | 41% |
| 30 days | 863 | 41.8 | +0.27% | -3.06% | 1.09 | 16.7 | +0.016% | 28% |

## Exit rules: old (VM, live) vs repo upgrade (commit 31f76d4, never deployed)

| Rules | Max hold | Data | Trades | Win % | Avg return | PF | Avg days | Years positive |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| OLD (VM now): T1 sells all, intraday stop | 10 | 10y | 2351 | 43.7 | -0.07% | 0.96 | 7.1 | 3/10 |
| OLD (VM now): T1 sells all, intraday stop | 10 | real | 47 | 44.7 | -1.04% | 0.65 | 6.6 | |
| OLD (VM now): T1 sells all, intraday stop | 15 | 10y | 2046 | 42.0 | +0.01% | 1.00 | 9.2 | 3/10 |
| OLD (VM now): T1 sells all, intraday stop | 15 | real | 42 | 47.6 | -0.81% | 0.76 | 7.7 | |
| NEW (repo): half at T1 + stop to entry, close-confirmed stop | 10 | 10y | 2230 | 45.7 | -0.08% | 0.96 | 7.8 | 3/10 |
| NEW (repo): half at T1 + stop to entry, close-confirmed stop | 10 | real | 44 | 40.9 | -1.61% | 0.52 | 7.3 | |
| NEW (repo): half at T1 + stop to entry, close-confirmed stop | 15 | 10y | 1859 | 44.4 | +0.05% | 1.02 | 10.6 | 4/10 |
| NEW (repo): half at T1 + stop to entry, close-confirmed stop | 15 | real | 39 | 46.2 | -1.49% | 0.61 | 9.2 | |

## Verdict (20-Dec-2026)

Keep 10 days. The holding limit is not what decides swing results: across 5-30 days the 10-year
average moves only from -0.15% to +0.27% per trade, no limit wins in most years (30 days best in 5 of 10,
10 days in none, but 30 days was the worst in 2026), and on the real trades every limit loses, 30 days the
most. Longer holds tie money up longer for a small, unreliable gain. The exit-rule upgrade is not deployed
either: it does no better. The edge has to come from which stocks are picked, not from when they are sold.
Open trades on 30 days (ADANIPORTS, BDL, PERSISTENT, all from 17-Nov) set to 10 days.
