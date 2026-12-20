# Hero-Zero (NIFTY / SENSEX expiry day): code review + 1-year backtest, 20-Dec-2026

## Verdict

| | Live rules, full year | New rules, full year | Held-out Aug-Dec (live → new) | Change |
|---|---|---|---|---|
| NIFTY (2 lots × 65) | +₹14,660 · PF 1.16 · DD −₹20,775 | **+₹49,591 · PF 1.58 · DD −₹12,534** | +₹15,454 → **+₹18,792** | Stop removed (sell at 2× or hold to expiry) |
| SENSEX (4 lots × 20) | −₹1,092 · PF 0.86 · DD −₹2,844 | unchanged | −₹1,668 | None (nothing tested helped) |

NIFTY: one change, kept because it beat the live rules in **both** halves of the year, at every IV level tried, and at
2-3% slippage per fill. SENSEX: close to break-even, only 21 fills in 55 expiries; no change passed the same test.

## Code review (scanner → GTT → sentinel → 15:50 summary)

1. **Grading did not match execution (fixed).** `gtt_fill_sentinel.py` sells the WHOLE position at 2× with one OCO
   GTT, but `hero_zero_350pm_summary.py` graded "half at 2×, runner to 4× with a stop at cost" and reported
   "MULTIBAGGER" wins that Zerodha never takes. The summary now grades exactly what the GTT does; a 4× peak is
   only noted.
2. **The −50% stop costs money on NIFTY (changed).** It closed 38 of 73 trades; 34 of those still had value at the
   15:00-15:30 settlement average and 4 went on to 2×. Wider stops were better at every step tried
   (−50% → −70% → −80% → none). NIFTY now runs without a stop: the sentinel places one sell GTT at 2×, and
   otherwise the option settles at expiry. **Max loss per trade is the whole premium** (average fill ₹36 × 130 ≈ ₹4.7k;
   worst trade in the test −₹6,381, worst expiry day −₹7,896).
3. **SENSEX is weak.** 21 fills on 55 expiries (the ₹8-15 band is often empty; the GTT limit is only trigger + ₹0.40,
   4 triggered orders never filled), win rate 33%. Left unchanged; see suggestions.
4. Minor, not changed: SENSEX `approx_delta` filter can never reject (the formula always floors at 0.10); the scan card's
   delta / theta / IV are fixed numbers (0.35 / −25 / 19.2), not computed.

## Schedule review (VM crontab)

| Job | Time (Mon-Fri, runs only on expiry days) | Verdict |
|---|---|---|
| NIFTY scan + GTT | 14:30, 14:55 | **OK.** Both runs together beat any single time (14:55 alone and 15:00/15:10 were worse in the held-out months). |
| SENSEX scan, alert only | 14:00, 15:05 | Works, but these times lost in the backtest held-out (14:00 −₹5.5k, 15:05 −₹1.4k). They placed no order. **Removed 20-Dec-2026** at the user's request. |
| SENSEX scan + GTT | 14:30 | OK (the best SENSEX time tested). |
| Fill sentinel (hero mode) | every 2 min 14:30-14:58 and 15:00-15:26, plus 14:32 / 15:07 | OK. A fill after 15:26 gets no target GTT (it simply settles). |
| 15:50 summary | **Mon, Tue, Thu** | **Gap: fixed to Mon-Thu.** When Thursday is a holiday the SENSEX expiry moves to Wednesday (next: Wed 14-Apr-2027, Thu 15-Apr holiday) and no summary was sent. Mon already covers the NIFTY shift (next: Mon 25-Jan-2027). On a day without alerts it does nothing. |

Expiry rules (NIFTY Tuesday, SENSEX Thursday, previous trading day on a holiday) match the exchange calendar.

## How the test works

- 1-minute Kite candles for NIFTY 50, SENSEX and India VIX, 1-Dec-2025 to 18-Dec-2026; 55 expiry days each.
- Kite has no candles for expired weekly options, so premiums are **modelled**: Black-Scholes, IV = k × India VIX,
  priced on the 15:00-15:30 settlement average (that is how NSE/BSE settle; it explains a real NIFTY 25950PE trading at
  ₹30.6 at 15:29 with ₹10.75 intrinsic). k is calibrated on the 5 logged alert quotes: NIFTY near-ATM k = 1.25,
  SENSEX far-OTM k = 1.6 (smile). The model's NIFTY 15-Dec settlement was ₹28.3 vs ₹30.6 real.
- Live code replayed: scan times above, premium bands, nearest-ATM strike in band, side rule (NIFTY spot vs open,
  SENSEX range position), GTT buy trigger at LTP + 5% with its limit, OCO attached 2 minutes after the fill,
  duplicate-contract refusal, Zerodha charges, 1% slippage per fill.
- Walk-forward: tune on Dec-Jul, check on Aug-Dec. 18 single changes were tested against live in both halves at
  IV × 0.85 / 1.0 / 1.15 (entry time, target 1.5-3×, stop 30-100%, runner, market entry, side rules, trend filter,
  time exit, OTM strike, faster sentinel, one trade a day). Only "no stop" and "−40% stop" beat live everywhere;
  no stop by far. A greedy combination looked great in tuning (+₹38.6k) but collapsed held-out (+₹0.2k) and was rejected.

### Round 2 (changed code: NIFTY no stop)

| NIFTY | Trades | Net | PF | Win % | Max DD |
|---|---|---|---|---|---|
| Live, full year | 73 | ₹14,660 | 1.16 | 45.2 | −₹20,775 |
| New, full year | 73 | **₹49,591** | **1.58** | 57.5 | **−₹12,534** |
| New, tuning Dec-Jul | 49 | ₹30,798 | 1.48 | 55.1 | −₹12,534 |
| New, held-out Aug-Dec | 24 | ₹18,792 | 1.86 | 62.5 | −₹8,478 |

Stress, full year: IV × 0.85 ₹66.2k · IV × 1.15 ₹47.6k · slippage 2% ₹41.6k (live ₹4.0k) · slippage 3% ₹38.1k (live ₹0.5k) ·
one trade a day ₹31.3k. Exits: 25 at 2×, 48 settled. 8 of 13 months positive; resampling the trades, 4% of years lose.

## Limits (read before trusting the numbers)

- Premiums are modelled, not real; only 2 real Hero-Zero trades exist to compare against. Constant IV per trade ignores
  intraday IV swings and the smile moving with spot.
- 73 NIFTY and 21 SENSEX trades is a small sample; one or two big expiry days move the totals a lot.
- No stop means a fast one-way move against the trade can take the whole premium. Size accordingly.

## Suggestions not made in code

- Watch NIFTY live/paper for 6-8 expiries; switch the stop back with `HERO_ZERO_NO_STOP_INDICES=` (empty) in `.env`.
- SENSEX: consider pausing its auto-GTT (add `--no-gtt` to the 14:30 SENSEX cron line) until a better rule is found. (The 14:00 / 15:05 alert-only runs are already removed.)

## Files

- Code: `strategy_rules.py` (`HERO_ZERO_NO_STOP_INDICES`, `hero_zero_uses_stop`), `nifty_hero_zero_expiry_scanner.py`,
  `gtt_fill_sentinel.py`, `hero_zero_350pm_summary.py`, `telegram_alerts/hero_zero_cards.py`, `telegram_alerts/tg_ui.py`,
  `vm_crontab_master.txt` (15:50 summary Mon-Thu).
- Tests: `tests/test_hero_zero_upgrade.py`, `tests/test_hero_zero_live_fixes.py` (30 Hero-Zero tests pass).
- Backtest: `tools/backtest_hero_zero_1y/` (sim_hz.py, calib2.py, run_live.py, tune.py, single.py, wide.py, final.py).

## Follow-up: SENSEX at-the-money test (20-Dec-2026) — not adopted

Script: `tools/backtest_hero_zero_1y/sensex_atm.py`. Live SENSEX vs strikes near the money (wider premium bands, NIFTY-style
order limit), 4 lots, with and without the stop, at IV 1.25× and 1.6× VIX (each ± 15%).

| Variant (full year, mid IV) | IV 1.25× VIX | IV 1.6× VIX | Strike / avg fill |
|---|---|---|---|
| Live ₹8-15 band | +₹2,083 | −₹1,092 | 170 pts OTM / ₹12 |
| ₹20-60 band, no stop | +₹28,014 (DD −₹18.7k) | +₹9,878 | 29 pts OTM / ₹40 |
| ₹25-90 band, no stop | +₹4,932 (DD −₹38.2k) | −₹35,509 | 21 pts ITM / ₹67 |
| ₹30-120 band, no stop | +₹54,832 (DD −₹35.8k) | −₹11,566 | 60 pts ITM / ₹92 |

Why not adopted: the result changes sign with the IV assumption, and SENSEX near-the-money IV has never been
calibrated (the 5 logged quotes are all far OTM). Neighbouring bands disagree (25-90 ≈ 0, 30-120 big), and the
20-60 band lost in the held-out months at mid IV. The drawdown grows 7-13× because each trade costs ₹3-7k instead of ₹1k.
Only 30-120 / no stop beat live in both halves at every IV level, and only under the 1.25× assumption.
Next step that would settle it: log real SENSEX ATM quotes at 14:30 on a few expiries to calibrate the IV.
