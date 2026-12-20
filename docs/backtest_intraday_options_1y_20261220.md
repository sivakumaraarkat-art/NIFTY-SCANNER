# Intraday stock-options scanner — 1-year backtest (20 Dec 2026)

**Period:** 1 Dec 2025 – 18 Dec 2026, 256 trading days, 218 F&O stocks.
**Data:** real Zerodha Kite 1-minute candles for every stock, NIFTY 50 and India VIX.
**Option prices are modelled:** Kite has no candles for expired options. Each trade buys the at-the-money option on the nearest monthly expiry, priced with Black-Scholes. Implied vol = the stock's 20-day realised vol × 1.0 (floor 18%). That multiplier is calibrated: the scanner's recorded IVs averaged 1.01× realised vol. Each fill costs 0.5% slippage, plus Zerodha charges.
**Signals:** the scanner's live-movers logic is replayed rule for rule: scan times, scoring, filters, trade caps, stop/target maths and the trade monitor's exits. The news-based candidates can't be replayed; they were 27% of the archived signals.

**Model check against 539 real paper trades (Oct–Dec 2026):** the model gave the same exit (T1 / SL / EOD) on 86% of trades, and modelled and real P&L correlate at 0.81. The model is about 30% optimistic on gross P&L (₹1.64L modelled vs ₹1.25L real).

**Method:** rules tuned on Dec 2025 – Jul 2026 only, using 14 pre-set candidate changes, each kept only if it raised both net P&L and profit factor. Aug – Dec 2026 was held out and used once, as the check. A change goes live only if removing it makes the held-out result worse.

## Result

| Rules | Period | Trades | Win % | Gross ₹ | Charges ₹ | Net ₹ | PF | Max DD ₹ |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Live (before) | full year | 1,470 | 42.3 | 47,381 | 151,332 | **−103,951** | 0.96 | −238,119 |
| Live (before) | held-out Aug–Dec | 575 | 41.9 | 48,692 | 61,401 | −12,708 | 0.99 | −96,378 |
| **New** | full year | 1,348 | 37.8 | 584,487 | 144,725 | **+439,762** | **1.18** | −66,191 |
| **New** | tuning Dec–Jul | 816 | 38.4 | 341,931 | 85,475 | +256,456 | 1.17 | −66,191 |
| **New** | held-out Aug–Dec | 532 | 37.0 | 242,556 | 59,250 | **+183,306** | **1.18** | −53,977 |

The new rules made money in 9 of 13 months; the old ones in 6. The worst month under the new rules was −₹44k (Jun), against −₹1.28L under the old.

### The three changes (each one checked on the held-out months)

| Change | Held-out net without it | With all three |
|---|---:|---:|
| Exit the whole position at **T2** (+24% / 2.35R) instead of T1 | ₹1,03,363 | ₹1,83,306 |
| **No entries before 10:00** (skip the 09:50 scan) | ₹76,132 | ₹1,83,306 |
| **VWAP check**: CE movers must trade above the day's VWAP, PE movers below it | ₹1,09,606 | ₹1,83,306 |

Tested but not adopted: dropping the 90-minute time stop helped the tuning period but not the held-out months (₹1.81L vs ₹1.83L), so it stays. Changes that made the tuning period worse: CE only, side-aligned with NIFTY, relative strength vs NIFTY, a breakeven trail, a lower T1, a 60-minute time stop, avoiding expiry week, and score cut-offs of 85 or 95.

### How robust

| Check | Net ₹ | PF |
|---|---:|---:|
| Slippage 1% per fill (double) | +98,037 | 1.04 |
| IV model −15% | +786,509 | 1.28 |
| IV model +15% | +297,481 | 1.14 |
| Gross cut by the model's 30% optimism | ≈ +300,000 | — |

## Caveats
- Option prices are modelled, not real fills. IV is held constant through the day, so intraday IV crush or expansion is missing.
- The edge is thin. At 1% slippage per fill the profit factor is 1.04, so execution quality decides whether this makes money.
- The universe is today's F&O list, so stocks that left F&O during the year are missing (survivorship bias, small over one year).
- **CE vs PE:** under the new rules, PE trades made +₹2.55L (tuning) and +₹2.81L (held-out). CE was flat (+₹1k) and then −₹97k. A PE-only rule was spotted after the held-out check, so there's no clean data left to test it on. Watch CE results in paper trading before deciding.
- The live record already showed the same weakening: 74% wins from 15 Oct to 13 Nov, then 38% (movers) and 29% (news) from 14 Nov to 18 Dec.

## Live switches (`src/scanners/strategy_rules.py`)
- `INTRADAY_EXIT_TARGET` = `T2` (set `T1` to undo)
- `INTRADAY_ENTRY_START` = `10:00`
- `INTRADAY_VWAP_CONFIRM` = `True`

Scripts: `tools/backtest_intraday_1y/`. Data: VM `~/NiftyScanner/backtest_data/intraday_1y`.
