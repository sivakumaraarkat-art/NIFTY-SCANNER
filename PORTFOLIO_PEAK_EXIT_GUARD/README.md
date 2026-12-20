# 🛡️ PORTFOLIO PEAK EXHAUSTION & PROFIT PROTECTION GUARD

A dedicated, standalone algorithmic system designed to protect long-term and swing equity portfolios from severe 30%–60% cyclical drawdowns by identifying institutional top exhaustion and selling signals near the peak.

---

## 🎯 What This System Does (reworked 20-Dec-2026)

1. **Status per holding** (NSE and BSE, all Demat holdings): STOP HIT · DEEP LOSS, DOWNTREND · DOWNTREND ·
   NEAR 52W HIGH, STRETCHED · WEAK · HOLD. Rules are in `guard_core.py`, tests in `tests/test_guard_core.py`.
2. **Trailing stop** = 2.5 × ATR below the 60-day closing high, saved in `.portfolio_stops.json`, only raised,
   re-armed below the price after a break.
3. **No buy or average-down instructions.** Deep-loss lines show, for information only, what would fit under a
   5%-of-portfolio cap and the average it would give.
4. **News**: company-name search, last 72h, stale/quote/prediction pages and re-dated sources removed.
   News tags (results/board meeting, corporate action, risk) never change a status.
5. **Telegram**: one pre-market summary (09:10), one news briefing (08:45), alerts only on a status change.

---

## 🚀 How to Run

### Option 1: Double Click (Windows)
* Double-click `run_scan.bat` to scan your entire Demat portfolio.
* Double-click `run_scan_telegram.bat` to scan and send mobile alert cards to your Telegram bot.

### Option 2: Command Line (CLI)
```bash
# Scan your entire live Zerodha Demat portfolio:
python portfolio_peak_exit_guard.py --use-demat

# Scan specific stock symbols:
python portfolio_peak_exit_guard.py --symbols COCHINSHIP,ELECTCAST,TCS,RELIANCE

# Scan and dispatch alert cards to Telegram:
python portfolio_peak_exit_guard.py --use-demat --send-telegram
```

---

## 🚦 Understanding Signal Statuses

| Status Icon | Signal Label | Meaning & Action |
| :---: | :--- | :--- |
| 🔴 | **SELL / PEAK BROKEN** | **Hard Exit Triggered!** Price closed below 20-EMA and Trailing Peak Stop. Sell immediately to avoid 30%–50% crash. |
| 🟡 | **PROFIT ALERT (PEAK)** | **Near Peak Exhaustion!** RSI > 70. Book 50% profit and trail stop tight. |
| 🟢 | **HOLD (BULLISH)** | **Healthy Trend.** Price trading cleanly above 20-EMA. Continue holding. |
| 🔵 | **ACCUMULATE / BOTTOM** | **Value Floor.** RSI < 35 oversold base. Do NOT panic sell; hold for mean reversion. |
