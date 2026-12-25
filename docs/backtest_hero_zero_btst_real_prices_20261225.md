# NIFTY Hero-Zero and BTST on real option prices (25-Dec-2026)

Option prices: Fyers 1-minute candles of expired contracts. Index and stock signals: Zerodha minute candles. Scripts: `tools/backtest_real_options/`. All results after charges. No live rule was changed by this study.

## NIFTY Hero-Zero (264 weekly expiries, 365 buys, 2 lots, 1% worse fills)
| Selling rule | 5 years | PF | 2021-24 | 2025-26 |
|---|---|---|---|---|
| Live: 2x or expiry, no stop | -47,153 | 0.91 | -2,379 | -44,774 |
| Sell 15:20, no stop | +58,762 | 1.11 | +30,647 | +28,115 |
| 50% stop, sell 15:20 | +84,323 | 1.19 | +51,873 | +32,449 |
| 15:00 sell if below buy price, rest 15:20 | +109,957 | 1.25 | +72,041 | +37,916 |

- Modelled prices gave +2.48 lakh on the same expiries, so the older Hero-Zero studies overstated the result.
- The 15:00 check: all 12 versions positive in both periods; nearby times and levels +51k to +100k; 10% chance of no profit by luck before allowing for the 1,700+ rules tried; without the best 5 days -13,338; negative at 5% worse fills; 2023 and 2025 lose.
- Peak: median 14:59. 50% of options peak before 15:00, 34% 15:00-15:14, 15% from 15:15. 29% reach 2x, 11% 3x, 3% 5x.
- Data: index agrees between Zerodha and Fyers (max 2.3 points at scan times); no missing minutes in traded options; 28-Sep-2023 has no option data and is left out.

## BTST (0.5% slippage, sell at next open for stocks; NIFTY managed to 11:00)
| Part | Trades | Result | PF | Luck range (95%) |
|---|---|---|---|---|
| Stock calls | 2,022 | +5,78,338 | 1.29 | +1.78 to +9.95 lakh |
| NIFTY option | 513 | +3,39,839 | 1.25 | -0.18 to +7.21 lakh |

- Stock calls were positive in every year. At 1% slippage +1,87,763; break-even near 1.25%; 2% loses 5.93 lakh. Fill quality decides the result.
- Stock holds of 2+ nights with 7 or fewer days to expiry: 100 trades, -62,868, PF 0.77. Not certain (luck range -1.96 to +0.79 lakh).
- NIFTY over holiday breaks: 26 trades, -79,563; not repeated in the stock trades, so treated as unproven.
- Limits: news candidates and historical bid/ask spreads cannot be replayed. The top six movers come from today's F&O list, so early years have fewer trades. All 40 live entries of 14-24 Dec 2026 fall inside the Fyers candles.

## Built and deployed 25-Dec-2026 (NIFTY Hero-Zero)

- Scans 14:30 and 15:00, 1 lot, no stop, no 2x target. A 14:30 buy below its buy price at 15:00 is sold; everything else is sold at 15:20.
- `src/scanners/hero_zero_timed_exit.py` sends the real sell orders and touches only what the scanner's own GTT bought that day.
- Backtest of these exact rules (264 expiries, 1 lot, 1% worse fills, sold 1 minute late): +54,809, PF 1.25, 353 trades, 38% win,
  worst day -4,101. Without the best 5 days it is -3,328, so the edge is not proven.
- The scanner refuses to order when the NIFTY price, today's expiry or most option prices are missing, and says so on Telegram.
- Undo: VM `archives/hero_zero_timed_exit_20261225/` (old files and crontab).

## Later on 25-Dec-2026: 2 lots, stop + target GTT, premium study (2 lots, 1% worse fills)

User asked for 2 lots and a stop/target GTT after the buy. Deployed: stop 50% of the buy price, target 5x, clock sales kept (15:00 check, 15:20).

| Premium (14:30 / 15:00) | Stop/target | Trades | Win | Net | Without best 5 days | Worst day |
|---|---|---|---|---|---|---|
| 12-55 / 10-42 (live) | none | 353 | 38% | +126,279 | +9,533 | -8,108 |
| 12-55 / 10-42 (live) | 50% / 5x (deployed) | 353 | 33% | +95,892 | -14,895 | -5,688 |
| 12-55 / 10-42 (live) | 50% / 2x | 353 | 37% | +9,930 | -40,510 | -5,688 |
| 25-65 both, aim 40 | none | 333 | 45% | +172,672 | +49,767 | -12,686 |
| 25-65 both, aim 40 | 50% / 5x | 333 | 40% | +126,741 | +1,970 | -7,593 |
| 15-20 / 8-10 (user's idea) | 50% / 5x | 72 | 17% | +1,599 | -38,996 | -2,094 |

Scripts: `hz_winrate.py`, `hz_winrate_check.py`, `hz_user_bands.py`, `hz_oco.py`, `hz_premium_oco.py`. Undo: VM `archives/hero_zero_oco_2lots_20261225/`.

## Replaced the same day: 1 lot at 14:30, 2 lots at 15:00, about Rs3,000 daily loss limit

User's lots. Stop Rs1,000 per lot (14:30: 1,000; 15:00: 2,000), target Rs20,000, clock sales kept. No stop when the whole premium is within the limit.
260 days: +55,093, PF 1.25, 37% winning days, worst day -4,376, 6 days worse than -3,300, 6 days of +10,000, -20,963 without the best 5 days.
2 lots at 14:30 only did better on the limit (+72,878, worst day -3,224). Choosing the best plan of earlier years for the next year (2023-26) made about zero,
so no version is proven. Scripts: `hz_final_3k.py`, `hz_lots_1_2.py`. Undo: VM `archives/hero_zero_1lot_2lots_20261225/`.

## FINAL live setting 25-Dec-2026: 2 lots at 14:30 only

Premium 12-55, stop Rs3,000 (none when the premium paid is below that), target Rs20,000, sold 15:00 if below the buy price, else 15:20. 15:00 scan off.
245 trades: +72,878, PF 1.23, 34% win, worst day -3,224, 9 days of +10,000, -13,805 without the best 5 days. Not proven (see above).
Undo: VM `archives/hero_zero_2lots_1430_only_20261225/`.
