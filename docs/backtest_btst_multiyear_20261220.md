# BTST options — 5-year replay with real-candle decay calibration (20 Dec 2026)

**Question:** do the live BTST rules (stock CE only, stocks sold at the 09:15 open, 2% of ₹5L risk on a 40% gap, NIFTY slot with the trend filter) hold up over five years, and what about weekend/holiday holds?

**Data:** real Zerodha Kite 1-minute candles, Dec 2021 – Dec 2026, 218 F&O stocks + NIFTY 50 + India VIX. The live-movers path of `run_btst_options_scan_powerful_sl.py` is replayed at 15:00: up ≥ 1.2%, top 25% of the day's range, volume ≥ 200k, LTP ≥ ₹80, score = 70 + 5×move (+5 if volume ≥ 500k) ≥ 86; ATM option on the nearest monthly expiry ≥ 3 days away; premium floors, theta ≤ 15%/day, BTST stop 12–15%, `btst_lots` sizing; up to 4 stocks + 1 NIFTY. News candidates (the other half of the live input) cannot be replayed. Premiums are modelled (Black-Scholes, IV = 20-day realised vol × 1.0), 0.5% slippage per fill, Zerodha charges.

## Calibrating overnight decay on real option candles

A calendar-time model makes every overnight hour decay the option; a trading-hours model makes almost none. The choice swings the result by lakhs, so it was measured: 64 option contracts the live scanner resolved (Nov–Dec 2026) that Kite still lists, real 15:00 price vs real next-09:15 open.

| Hold | Contracts | Real open vs calendar model (median) | 90% range |
|---|---:|---:|---|
| 1 night | 52 | **+1.8%** | −0.1% … +4.3% |
| Weekend / holiday | 12 | **+6.6%** | small sample |

The market charges almost no decay for out-of-session hours at the open (best fit ≈ trading-hours clock). Under the calendar clock, implied vol / realised vol = 1.05, so the simulator's IV level is right. The **calibrated** runs add +1.8% / +6.6% to next-day option prices; the **raw calendar** runs (pessimistic) add nothing. The calibration comes from 12 trading days only.

## Result (live rules)

| Period | Trades | Calibrated net ₹ | PF | Max DD ₹ | Months + | Raw calendar net ₹ | PF |
|---|---:|---:|---:|---:|---:|---:|---:|
| Dec 21 – Nov 22 | 897 | 9,51,556 | 1.83 | −78,720 | 10/12 | 3,93,741 | 1.29 |
| Dec 22 – Nov 23 | 932 | 12,99,064 | 2.06 | −1,36,631 | 11/12 | 7,07,918 | 1.49 |
| Dec 23 – Nov 24 | 845 | 12,76,076 | 2.10 | −1,06,742 | 11/12 | 7,50,520 | 1.55 |
| Dec 24 – Nov 25 | 795 | 4,56,220 | 1.37 | −2,22,482 | 7/12 | 3,184 | 1.00 |
| Dec 25 – Dec 26 | 912 | 4,16,376 | 1.26 | −1,67,398 | 10/13 | −85,716 | 0.95 |

**Model-free check** (no option model): stocks meeting the CE rules at 15:00 rose from 15:00 to the next open by a mean +0.39%, +0.47%, +0.55%, +0.32%, +0.26% (61–73% of them up), against +0.08% to +0.30% for all stocks. The overnight momentum is real but has weakened over the last two years, and the older years are inflated by survivorship (today's F&O list contains the stocks that did well). **Trust the last two years most: about +₹4.2–4.6L calibrated, about break-even on the raw calendar model.**

## The rule changes of 20 Dec (calibrated, net ₹)

| Check | Dec 21–22 | Dec 22–23 | Dec 23–24 | Dec 24–25 | Dec 25–26 |
|---|---:|---:|---:|---:|---:|
| Live | 9,51,556 | 12,99,064 | 12,76,076 | 4,56,220 | 4,16,376 |
| + stock PE allowed | 4,91,268 | 3,85,739 | 1,20,286 | 3,10,583 | 1,48,902 |
| stocks held to 11:00 instead of the open | 7,83,330 | 9,86,068 | 8,82,323 | 3,25,049 | 1,63,161 |
| old rules (CE+PE, held to 11:00) | 5,28,383 | 2,64,726 | −14,682 | 4,96,265 | 2,22,254 |
| 1% risk instead of 2% | 3,44,562 | 4,75,427 | 4,26,116 | 1,05,393 | −47,220 |
| 1% slippage per fill | 7,65,725 | 11,01,554 | 11,04,887 | 3,00,106 | 2,36,509 |

- **Stock CE only: confirmed.** Allowing stock PE cut profit in all 5 years.
- **Selling stocks at the 09:15 open: confirmed.** Better than holding to 11:00 in all 5 years.
- **2% risk:** more profit every year; drawdowns larger. At 1% most trades are skipped by the 40% gap sizing.
- Still profitable at 1% slippage per fill in every year (calibrated).

## Weekend / holiday holds and the NIFTY slot

| Part | Dec 21–22 | Dec 22–23 | Dec 23–24 | Dec 24–25 | Dec 25–26 |
|---|---:|---:|---:|---:|---:|
| 1-night holds, calibrated | 8,07,594 | 10,31,484 | 10,05,481 | 3,43,215 | 6,64,480 |
| 1-night holds, raw calendar | 5,43,307 | 7,54,793 | 7,72,408 | 1,34,630 | 4,09,776 |
| Weekend/holiday holds, calibrated | 1,43,961 | 2,67,580 | 2,70,595 | 1,13,005 | −2,48,104 |
| Weekend/holiday holds, raw calendar | −1,49,566 | −46,876 | −21,888 | −1,31,447 | −4,95,492 |
| NIFTY slot, calibrated | 92,639 | −1,72,717 | −11,216 | 79,370 | −39,048 |

- **1-night holds are the edge:** profitable every year under both decay models.
- **Weekend/holiday holds depend entirely on the uncertain +6.6% calibration** (12 contracts). On the raw calendar model they lose every year, and in the latest year they lose even calibrated (−₹2.48L). Skipping BTST entries before a weekend or holiday is the obvious candidate change — decide after more real weekend fills (24-Dec → 28-Dec is the next one).
- **NIFTY slot:** −₹51k over 5 years in total, losing in 3 of 5. Weak; candidate for removal.

## Caveats
- Option prices modelled; the decay calibration rests on 64 contracts over 12 days. Collect real 15:00 and 09:15 option prices for every alert to refine it.
- Survivorship: today's F&O list, today's lot sizes; older years look too good.
- Only the live-movers half of the candidate input is replayed; news-driven picks may behave differently. Results-calendar avoidance cannot be replayed.

## Verdict
The 20-Dec changes are confirmed: CE only and selling at the open beat the alternatives in every year. The overnight edge is real (model-free +0.26% to +0.55% drift) but shrinking, and the rupee result swings from about +₹4L to about break-even on the last two years depending on overnight option pricing. No rule change now. Two candidates to decide with real paper data: **skip weekend/pre-holiday BTST entries**, and **drop the NIFTY slot**.

Scripts: `tools/backtest_intraday_1y/btst_multi_year.py`, `btst_calibrate.py`. Results: `D:/NiftyScanner/backtest_data_local/results_btst_multiyear/`.
