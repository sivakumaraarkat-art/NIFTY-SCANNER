# SENSEX Hero-Zero on real option prices, 24-Dec-2026

**Verdict: the rule loses. 142 trades, net -28,735, PF 0.51, win 23.2%, max drawdown -29,203.** Replaces the modelled 5-year test for Aug-2023 onwards.

175 expiries, 11-Aug-2023 to 17-Dec-2026, real 1-minute Fyers prices. 14:30 scan, Rs8-15 premium, 80 shares, GTT entry, 50% stop, 2x target, charges, 1% slippage.

| Period | New rule | PF | Old rule | PF |
|---|---|---|---|---|
| Aug-Dec 2023 | +468 | 1.10 | -2,483 | 0.41 |
| 2024 | -11,471 | 0.38 | -10,530 | 0.38 |
| 2025 | -14,016 | 0.26 | -11,162 | 0.31 |
| 2026 | -3,716 | 0.78 | -6,145 | 0.63 |
| All | -28,735 | 0.51 | -30,321 | 0.44 |

Variants of the new rule: no stop -57,383; no stop or target -90,706; buy at alert price -34,036; 0% slippage -23,162; at 14:00 -28,410; at 14:55 -25,589. Before charges -21,773.

Checks: 8 of 8 logged alerts match Fyers prices; put-call parity median gap 1.7 points; without the 71 days with a gap above 25 points the result is still PF 0.44; resampled 95% range of net -43,145 to -13,541. When both rules alerted, they picked the same option on 133 of 150 days.

Limits: fixed 80 shares (real lot size changed); size of 1% slippage is assumed. Scripts: tools/backtest_hero_zero_1y/sensex_real.py, shared/fyers/fyers_sensex.py.
