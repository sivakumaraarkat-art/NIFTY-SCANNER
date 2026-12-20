# Intraday stock-options scanner — 4 unseen years (20 Dec 2026)

**Question:** the live rules (exit at T2, no entries before 10:00, VWAP check, ₹3.50 premium floor, 13:00 cutoff) were tuned and checked on Dec 2025 – Dec 2026. Do they hold on years they never saw?

**Data:** real Zerodha Kite 1-minute candles, Dec 2021 – Nov 2025, for today's 218 F&O stocks plus NIFTY 50 and India VIX (5,940 files). Market holidays come from the data. Same simulator and option model as the 1-year report (`backtest_intraday_options_1y_20261220.md`): ATM premiums modelled with Black-Scholes, IV = 20-day realised vol × 1.0, 0.5% slippage per fill, Zerodha charges.

## Result

| Period | Old rules net ₹ | **Live rules net ₹** | Live PF | Live max DD ₹ | Profitable months | Worst month ₹ | Live at 1% slippage ₹ |
|---|---:|---:|---:|---:|---:|---:|---:|
| Dec 21 – Nov 22 | −61,658 | **+73,791** | 1.05 | −178,348 | 8/12 | −149,441 | −124,798 |
| Dec 22 – Nov 23 | −347,078 | **+220,978** | 1.09 | −169,580 | 7/12 | −95,781 | −87,386 |
| Dec 23 – Nov 24 | −102,450 | **+251,143** | 1.10 | −193,719 | 7/12 | −118,630 | −62,418 |
| Dec 24 – Nov 25 | −105,364 | **+181,542** | 1.08 | −101,759 | 9/12 | −47,559 | −99,472 |
| **4 unseen years** | **−616,550** | **+727,454** | | | | | **−374,074** |
| Dec 25 – Dec 26 (tuned) | −115,062 | +395,432 | 1.16 | −66,191 | 9/13 | −44,442 | +55,208 |

- The old rules lost money in all 5 years. The live rules made money in all 5.
- On unseen years the edge is about half as strong as on the tuned year: PF 1.05–1.10 against 1.16, as expected after tuning.
- After cutting gross by the model's 30% optimism (measured against 539 real paper trades), the live rules still made money in every year: +₹33k, +₹1.38L, +₹1.60L, +₹1.10L.
- **Break-even slippage is 0.7–0.9% per fill.** At 1% per fill, every unseen year loses. Execution quality decides this strategy.
- Drawdowns on unseen years (−₹1.0L to −₹1.9L, worst month −₹1.5L) are 2–3× the tuned year's. Size capital for that.

## Which of the three changes hold up

Net ₹ of the live rules with one change removed (higher than "live" means the change hurt that year):

| Period | Live | Without T2 exit | Without 10:00 start | Without VWAP check |
|---|---:|---:|---:|---:|
| Dec 21 – Nov 22 | 73,791 | −40,230 | 89,357 | 23,376 |
| Dec 22 – Nov 23 | 220,978 | −188,259 | 130,952 | 112,040 |
| Dec 23 – Nov 24 | 251,143 | −161,279 | 282,076 | 218,354 |
| Dec 24 – Nov 25 | 181,542 | −156,566 | 191,459 | 232,630 |
| 4-year total | 727,454 | −546,334 | 693,844 | 586,400 |

- **T2 exit: the real edge.** Without it, every unseen year loses money. Keep.
- **VWAP check: helps.** +₹1.41L over 4 years; it helped in 3 of 4 years. Keep.
- **10:00 start: about neutral.** +₹34k over 4 years, all of it from one year; the other three were slightly better with the 09:50 scan. The big gain on the tuned year (+₹2.54L) did not repeat. Harmless to keep.

## CE vs PE

| Period | Live CE net ₹ | Live PE net ₹ | PE-only rules net ₹ |
|---|---:|---:|---:|
| Dec 21 – Nov 22 | −58,742 | +132,533 | +170,551 |
| Dec 22 – Nov 23 | +203,081 | +17,897 | +101,077 |
| Dec 23 – Nov 24 | +78,614 | +172,528 | +212,519 |
| Dec 24 – Nov 25 | +129,112 | +52,430 | +116,517 |
| Dec 25 – Dec 26 | −98,351 | +493,784 | +449,214 |

CE lost in the tuned year but made money in 3 of the 4 unseen years. PE-only made less in total (+₹6.0L vs +₹7.3L over 4 years) with smaller drawdowns in 2 years. Not a clear win: no change.

## Caveats
- Option prices are modelled, not real fills; IV is constant through the day.
- Survivorship: the universe is today's F&O list. Stocks that left F&O or were renamed (e.g. TATAMOTORS) are missing; 207–215 of 218 stocks had data in 2021–2024. Lot sizes are today's (position size is set by rupee risk, so this mainly changes rounding).
- The news-based candidates cannot be replayed (27% of archived live signals).

## Verdict
The live rules hold up on 4 unseen years: profitable every year, while the old rules lost every year. The edge is thin (PF ~1.08) and sensitive to slippage, so paper results must show average slippage well under 0.7% per fill before real money. No rule change recommended.

Scripts: `tools/backtest_intraday_1y/multi_year.py` (driver), `fetch_intraday_1y.py`, `sim_intraday.py` (added `sides="PE"`). Data: `D:/NiftyScanner/backtest_data_local/intraday_hist`; results `D:/NiftyScanner/backtest_data_local/results_intraday_multiyear/multi_year_results.json`.
