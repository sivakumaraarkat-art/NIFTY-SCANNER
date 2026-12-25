# SENSEX Hero-Zero: 5-year backtest, 24-Dec-2026

**Verdict: it loses money at realistic option prices. The 24-Dec strike change does not fix that.**

264 expiries, Dec-2021 to 17-Dec-2026. Rs8-15 premium, 14:30 scan, 4 lots of 20, GTT entry, 50% stop, 2x target, after charges and 1% slippage.

| Volatility (x India VIX) | New rule, 5 years | Trades | PF | Win | Max drawdown | Old rule, 5 years |
|---|---|---|---|---|---|---|
| 1.25 | +7,654 | 86 | 1.28 | 43% | -4,485 | +9,709 |
| 1.4 | -3,543 | 91 | 0.89 | 35% | -10,694 | -1,425 |
| 1.6 | -15,484 | 95 | 0.61 | 26% | -18,298 | -17,091 |
| 1.8 | -17,174 | 111 | 0.60 | 29% | -19,377 | -16,149 |
| 2.0 | -6,502 | 124 | 0.85 | 34% | -12,486 | -7,483 |
| **2.4 (closest to real alerts)** | **-24,094** | 117 | 0.50 | 23% | -25,034 | -23,780 |

- Real alerts around 14:30 (11 logged, 22-Oct to 17-Dec-2026): median 2.45x VIX, mostly 1.6-2.9. The 20-Dec study used 1.25 and 1.6.
- At 2.4x, no stop: -50,835. Buying at the alert price: -43,482.
- Real-contract period only (from May-2023), 2.4x: -22,114.

## Limits
- Kite keeps no prices for expired weekly options, so premiums are modelled from real SENSEX and VIX minutes.
- Before May-2023 there was no liquid weekly SENSEX option; that part is hypothetical (Thursday expiries).
- The old rule picked by volume, which has no history; the farthest strike in the band stands in for it.
- The calibration covers only two months, and only strikes that were alerted.

Scripts: tools/backtest_hero_zero_1y/sensex_5y.py, sensex_calib_real_alerts.py (argument: folder of old scan logs).
