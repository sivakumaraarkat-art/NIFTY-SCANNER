# NIFTY V14.9 Paper Trading

V14.9 is a paper-trading safety release based on the latest V14.8 project snapshot.

## Included
- `NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py` — V14.9 engine
- `test_v149_engine.py` — regression tests
- `telegram_gui.py` — preserved Telegram presentation/delivery layer
- `nifty_contract_selector.py` — exact contract selection
- `index_oi_scanner_stage8.py` / `index_oi_scanner_stage9.py` — Stage 8/9 inputs
- `postgres_db.py` — disabled-mode compatibility shim; replace with your existing DB module if you use one
- `run_NIFTY_V14_9_PAPER.sh` / `stop_NIFTY_V14_9_PAPER.sh`

## V14.9 protections
1. Strong NORMAL confirmation is required: HIGH/STRONG confidence, HIGH/STRONG quality, HIGH volume and volume ratio >= 1.25.
2. Near-strike confirmation remains required.
3. NORMAL initial risk is capped at 12 option-premium points.
4. SCALP initial risk is capped at 8 option-premium points.
5. Emergency protection is capped at 15 option-premium points.
6. Unproductive positions use a 20-minute stagnation stop.
7. Confirmed neutral/reversal context requires two fresh Stage 9 reports before the shared V14.9 context exit.
8. Losing exits trigger a 15-minute entry cooldown.
9. Two consecutive losses lock further entries for the session.
10. Daily realized loss of -2R or worse locks further entries for the session.
11. Pre-spike and confirmed-spike alerts remain episode-based; raw repeated spike notifications are suppressed.
12. The existing P&L architecture, trailing logic and contract selection are preserved.

## Deployment
Keep your existing `production_config.json` and any credential/token files outside this ZIP. Do not copy secrets into the package.

Run the engine from the directory containing your existing production configuration and credentials. The wrapper defaults to `production_config.json`; pass additional arguments as needed.

At startup, V14.9 moves generated runtime logs and paper-trade CSVs older than the latest seven calendar days into `Backup/runtime_archive/logs` and `Backup/runtime_archive/csv`.

This package is **paper trading only**. No live order placement was added.

### PRE-SPIKE timing fix
- PRE-SPIKE now performs a live NIFTY freshness check immediately before notification work and again immediately before Telegram queueing.
- If the move has already reached the confirmed spike threshold, the PRE-SPIKE alert is suppressed as stale.
- PRE-SPIKE Telegram messages have a 3-second delivery TTL; stale queued early-warning messages are discarded rather than delivered after the market move.
- Confirmed spike, entry, P&L, trailing-SL, and contract-selection behavior are unchanged.

## V14.9 Maintenance Fixes Included (2026-09-23)

- PRE-SPIKE re-arm now resets the rolling price baseline at the re-arm price, preventing stale pre-retracement samples from immediately creating another episode.
- V14.9 creates `logs/stage10_output_YYYYMMDD.log` while preserving normal console/cron output.
- The V14.9 run script now points to `scripts/NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py`.
- The configured losing-exit cooldown is aligned to 900 seconds (15 minutes).
- Existing V14.9 risk, trailing, P&L, near-strike, lock, contract, and paper-only protections are retained.
- Credential/authentication files are intentionally excluded from the deployment package.

## Reliability fixes (2026-12-18, active in V14.9 and V16)

| Gap | Fix |
|---|---|
| B1 prices stop while a trade is open | After 5 failed option checks (~20 s) a Telegram alert is sent, repeated every 5 min; "restored" when prices return. On an auth error the token file is re-read. If no live price exists by 15:28 the trade closes at the last known price (`MARKET_CUTOFF_LAST_KNOWN_PRICE`). |
| B5 counters before journal | The CLOSE row is written first and counters change once. If the CSV is locked (e.g. open in Excel) the row is queued in memory and written with the next row. |
| B6 partial restart | Full trade state (stop, emergency stop, risk, peak, tiers, trailing, expiry, last price) is saved to `csv/open_trade_state.json` on every change and restored at start-up. A stale trade found next day is marked at its last known price instead of a blank P&L. |
| B9 holiday file | Start-up warning (console + Telegram) when `market_holidays.json` is unreadable or has no dates for the current year. Add the official NSE 2027 list when it is published. |
| C2 spike alerts silenced | The handler has its own duplicate stamp, so confirmed spikes are written and notified. |
| C4 reversal counter | Reset on every open and close. |
| D3 printed secrets | `init_schema.py` prints host/database only; `kite_auth_flow.py` masks the token. |
| E2 version control | `git init` with a `.gitignore` that excludes secrets, logs, journals and environments. |
| PCR exactly 1.0 | `hero_zero_strategy.py`: bearish check is strict `< 1.0`, so one PCR value cannot pass both sides. |
| F2 tests on archived log | Replay tests use `scripts/test_fixtures/` (trimmed, redacted 19 Oct log + that day's config). |

Replaying 61 days, the V14.9 trades are identical before and after these fixes.
Tests: `scripts/test_gap_fixes.py`.

## V16 rule set (live from 2026-12-18)

`"strategy": {"rules_version": "v16"}` in `production_config.json`. Rollback to the original rules: `"v14_9"`. Any other value also falls back to `v14_9` (with a start-up warning).
Code: `scripts/v16_rules.py` (all V16 parameters in one place) plus five small hooks in the engine.

| Part | V16 |
|---|---|
| Entries | V14.9 entry rules unchanged, but no new trade after 15:00 |
| Initial risk | 9% of premium (8–18 pts); 12% on expiry day (10–24); SCALP uses the same as NORMAL |
| Stop | exactly 1R on the option price, live from the first second; no noise band, no grace period |
| Profit lock / trail | +0.2R locked at 1R, +0.8R at 1.6R, trail 0.8R behind the peak from 2R |
| Target | 2.4R (2.8R for HIGH + STRONG), 16–60 pts |
| Stagnation | exit after 20 min if the trade never reached 1R and is below +0.25R |
| Removed | NIFTY "structure" exits (moving 10-min high/low), delayed noise-band stop, opposite-bias context exit |

Backtest (61 recorded days, 24 Aug–11 Dec 2026, engine replay, points per unit,
targets counted at the target price, 1.5 pts cost per trade):

| Rule set | Trades | Win % | Net after costs | Profit factor | Worst drawdown |
|---|---|---|---|---|---|
| V14.9 | 62 | 52% | −170 | 0.75 | −177 |
| V16 | 61 | 59% | +292 | 2.45 | −74 |

V16 was positive in Aug–Oct (+162) and Nov–Dec (+129), and stayed positive in both
periods when each setting was moved up or down (11 variants). It was designed on these
same 61 days, so only forward paper trading can confirm it. Research scripts and results:
`backtest_results/v16_20261218/`. Tests: `scripts/test_v16_rules.py`.

Re-run the replay: `python scripts/backtest_v16.py --output <new folder>` (both rule sets) or add `--variants v16`.

## Clean V16 build (2026-12-18)

The code was rolled back to the original V14.9 files copied from the VM, then only the
reliability fixes above and V16 were re-applied. Removed: Groww market data, the V15
rule set (`v15`, `v15_exits`), the Hero Zero option inside V16 and the V17 volume filter.
The code as it was before this clean-up is kept in `Backup/before_rollback_20261218/`.
