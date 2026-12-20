# V16 engine: repo copy of the VM folder

Copied on 20-Dec-2026 from `~/NiftyScanner/v16_stage_20261218/` on the Oracle VM, where it runs.
The VM folder is the live copy; this one tracks changes in git.

Included: `scripts/`, `windows/`, `production_config.json`, `market_holidays.json`, `requirements.txt`,
`run_v16_paper.sh`, `README_V14_9.md`.
Not included: `.credentials.json`, `.venv/`, `logs/`, `csv/`, `*.bak*` and `__pycache__`.

Telegram messages are built in `scripts/telegram_gui.py`, using the price-ladder design that went live on 20-Dec-2026.

To deploy a change, copy the edited file to the same path under `~/NiftyScanner/v16_stage_20261218/` on the VM,
then run the V16 tests there:
`.venv/bin/python -m pytest scripts/test_*.py`
