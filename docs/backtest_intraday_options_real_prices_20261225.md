# Intraday stock options on real Fyers prices, Dec-2021 to Dec-2026 (run 25-Dec-2026)

3,878 of 5,835 replayed trades had real prices (1,781 not listed on Fyers). About Rs5,000 risk per trade, 0.5% worse price per fill, charges included.
- Live rules: -10.90 lakh, PF 0.90, 32% win, every year negative (-191k, -81k, -130k, -437k, -252k). Zero-cost result only +2.6 lakh. The older modelled test (+11.2 lakh) was wrong.
- Scans after 11:00 lose (PF 0.70-0.90); stops x1.5-x3, breakeven, time stop changes do not rescue the live entries.
- Candidate: scans 10:20 and 10:50 only, stock move >= 4%, target x2 (about +64%): 1,097 trades, +10.75 lakh, PF 1.33, years +107k +316k +367k -7k +292k, drawdown -116k.
  Target x3: +11.0 lakh, PF 1.33; +7.0 lakh at 1% per fill, +3.1 lakh at 1.5%; without the best 40 trades -2.8 lakh; longest losing run 16.
- Limits: the filters were seen on all five years before the old/new split (PF 1.59 then 1.12 for x3), a third of trades missing, news-sourced picks not simulated.
Scripts: tools/backtest_real_options/intra_*.py. Deployed to the VM (paper) 25-Dec-2026 with target x2 and entry at the ask; news picks need the 4% move too. Check: intra_deployed.py. Backup: VM archives/intraday_4pct_1020_1050_20261225.
