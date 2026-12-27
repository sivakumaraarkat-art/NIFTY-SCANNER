# New swing score: built on 2016-21, tested once on 2022-26 (27-Dec-2026)

Result: NOT good enough. Live script unchanged.

Method: 18 rules (3 scores x 3 stock pools x weak-NIFTY rule on/off) compared on Dec-2016 to Dec-2021 only. Winner = best PF in the weaker
training half, fixed before looking. Then one test on 2022-26. Rs 1 lakh, same stop, targets, 10-day exit, position and money limits; 0.25% charges.
Winner "strength+gap+calm": 2 x long-term strength (200-day average, 120-day return before the last 20 days, smooth 60-day rise, near yearly high)
+ low opening gap + low ATR%, ranked among the 100 most-traded stocks, any Monday.

| 2022-26, unseen | Trades | Win | PF | Net Rs | Worst fall Rs |
|---|---:|---:|---:|---:|---:|
| New score, 0.2% slippage | 474 | 43% | 0.91 | -23,014 | -35,503 |
| New score, no slippage | 474 | 44% | 1.01 | +1,333 | -20,833 |
| Old live rules, 0.2% slippage | 203 | 38% | 0.82 | -20,339 | -30,828 |
| 200 random pick sets, same pool, 0.2% (median) | - | - | 0.91 | -26,638 | - |

- Training PF was only 1.03. On unseen data it beat 55% of random pick sets: no better than chance in rupees.
- It does order stocks correctly: average trade by score fifth, low to high: -0.55, -0.42, -0.34, -0.26, -0.13% (top minus bottom 0.42%, t 2.8).
  Even the best fifth loses after costs, so better stock ranking alone cannot rescue this entry/exit plan.
- 2022-26 has now been used. Any further rule needs fresh data (paper trading from Jan-2027) for an honest check.

Run order after run_scan.py: panel.py, explore.py, train.py, holdout.py.
