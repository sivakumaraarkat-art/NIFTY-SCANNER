#!/bin/sh
set -eu
STAGE="/home/ubuntu/NiftyScanner/v16_stage_20261218"
PYTHON_BIN="$STAGE/.venv/bin/python"
if [ ! -x "$PYTHON_BIN" ]; then
    echo "ERROR: V16 virtual environment is missing: $PYTHON_BIN" >&2
    exit 1
fi
if ! "$PYTHON_BIN" -c "import pandas, kiteconnect" >/dev/null 2>&1; then
    echo "ERROR: pandas and kiteconnect must be installed in $PYTHON_BIN" >&2
    exit 1
fi
export KITE_API_KEY="$(cat /home/ubuntu/NiftyScanner/.kite_api_key)"
# Backstop: a run never outlives the trading day (SIGINT lets the engine send its EOD summary).
exec timeout --signal=INT --kill-after=300 7h "$PYTHON_BIN" -u "$STAGE/scripts/NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py" --config-path "$STAGE/production_config.json" "$@"
