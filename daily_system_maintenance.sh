#!/usr/bin/env bash
# ==============================================================================
# Daily pre-market maintenance for the NiftyScanner VM (06:00 IST, Mon-Fri, cron).
# Output goes to cron_logs/cron_maintenance.log via the cron line.
#
# 1. Pip cache, project __pycache__ (not inside virtual environments), stale /tmp files.
# 2. Stale portfolio guard processes, APT cache, journald (7 days / 50 MB).
# 3. Redact Telegram bot tokens accidentally written into logs.
# 4. TRADING DATA (NIFTY engine stage10 logs + replay captures): older than 5 days are
#    zipped into archives/trading_data/ and KEPT (they are the data for exact V16 replays).
# 5. GENERAL LOGS (cron, scanners, portfolio guard): older than 5 days zipped into
#    archives/logs_archive_YYYYMMDD.7z, kept 30 days.
#    Originals are deleted only after the zip passes `7z t`.
# 6. Swap check, disk check, resource snapshot.
# Any failure or free disk below MIN_FREE_GB sends one Telegram alert.
# ==============================================================================
set -uo pipefail

BASE="/home/ubuntu/NiftyScanner"
V16="${BASE}/v16_stage_20261218"
V147="${BASE}/nifty_v14_7"            # retired engine; its paths are skipped once it is removed
ARCHIVE_DIR="${BASE}/archives"
TRADING_ARCHIVE_DIR="${ARCHIVE_DIR}/trading_data"
MIN_FREE_GB=5
KEEP_DAYS=5
GENERAL_ARCHIVE_DAYS=30

NOW_IST=$(TZ="Asia/Kolkata" date "+%Y-%m-%d %H:%M:%S IST")
TODAY_STR=$(TZ="Asia/Kolkata" date "+%Y%m%d")
FAILURES=()

step() { echo; echo "[$1] $2"; }
fail() { echo "   ✗ $1"; FAILURES+=("$1"); }

notify_telegram() {
    # Uses the V16 engine's own Telegram code and credentials; no secrets in this script.
    local text="$1"
    ( cd "${V16}/scripts" && "${V16}/.venv/bin/python" - "$text" <<'PY'
import sys
from telegram_gui import get_telegram_gui
sys.exit(0 if get_telegram_gui().send_sync(sys.argv[1]) else 1)
PY
    ) >/dev/null 2>&1 || echo "   ! Telegram alert could not be sent"
}

# archive_files <list file> <archive path> <label>: zip, test, then delete the originals
archive_files() {
    local list="$1" archive="$2" label="$3"
    if [ ! -s "${list}" ]; then
        echo "   • ${label}: nothing older than ${KEEP_DAYS} days."
        return 0
    fi
    local n
    n=$(wc -l < "${list}")
    echo "   • ${label}: ${n} file(s) -> ${archive}"
    if ! 7z a -mx=7 "${archive}" @"${list}" >/dev/null 2>&1; then
        fail "${label}: 7z could not create ${archive}; originals kept"
        return 1
    fi
    if ! 7z t "${archive}" >/dev/null 2>&1; then
        fail "${label}: ${archive} failed the 7z integrity test; originals kept"
        return 1
    fi
    while IFS= read -r f; do
        [ -f "$f" ] && rm -f "$f"
    done < "${list}"
    echo "   ✓ ${label}: archived ($(du -h "${archive}" | cut -f1)), tested, originals removed."
}

echo "========================================================"
echo "[${NOW_IST}] Starting Daily 6:00 AM System Maintenance"
echo "========================================================"

step "1/7" "Pip cache, Python bytecode caches and stale /tmp files..."
python3 -m pip cache purge >/dev/null 2>&1 || rm -rf /home/ubuntu/.cache/pip/* 2>/dev/null || true
# Project caches only: virtual environments keep theirs so jobs do not recompile every morning.
find "${BASE}" \( -name venv -o -name .venv -o -name site-packages \) -prune -o \
     -type d -name "__pycache__" -print0 2>/dev/null | xargs -0 -r rm -rf
rm -f /tmp/cron_* /tmp/mycron /tmp/new_cron /tmp/update_cron.sh 2>/dev/null || true
find /tmp -maxdepth 1 -type f -mtime +1 ! -name "*.lock" -delete 2>/dev/null || true
echo "   ✓ Done."

step "2/7" "Stale processes, APT cache and journald..."
pkill -f "portfolio_peak_exit_guard.py" 2>/dev/null || true
sudo apt-get clean >/dev/null 2>&1 || true
sudo journalctl --vacuum-time=7d --vacuum-size=50M >/dev/null 2>&1 || true
sudo rm -f /var/log/*.gz /var/log/*.[0-9] 2>/dev/null || true
echo "   ✓ Done."

step "3/7" "Redacting Telegram bot tokens from logs..."
REDACT_DIRS=("${BASE}/cron_logs" "${BASE}/logs" "${BASE}/STOCK_SWING_V1_updated/logs"
             "${BASE}/PORTFOLIO_PEAK_EXIT_GUARD/logs" "${V16}/logs")
[ -d "${V147}/logs" ] && REDACT_DIRS+=("${V147}/logs")
grep -rlE 'bot[0-9]{8,}:[A-Za-z0-9_-]{30,}' "${REDACT_DIRS[@]}" 2>/dev/null \
  | xargs -r sed -i -E 's/bot[0-9]{8,}:[A-Za-z0-9_-]{30,}/bot<REDACTED>/g' || true
echo "   ✓ Done."

step "4/7" "Logs: archived weekly, not here..."
# Since 20-Dec-2026 every log is archived by tools/weekly_log_archive.py (Saturday 00:30 IST) into
# ${ARCHIVE_DIR}/weekly_logs/<week>/<log type>.7z, kept 60 days. This step only clears the old
# daily mixed archives (logs_archive_YYYYMMDD.7z) as they pass 30 days.
echo "   • Weekly archive: ${ARCHIVE_DIR}/weekly_logs ($(du -sh "${ARCHIVE_DIR}/weekly_logs" 2>/dev/null | cut -f1 || echo 'none yet'))"
step "5/7" "Old daily log archives (before the weekly archive): purge after ${GENERAL_ARCHIVE_DAYS} days..."
PURGED=$(find "${ARCHIVE_DIR}" -maxdepth 1 -type f -name "logs_archive_*.7z" -mtime +${GENERAL_ARCHIVE_DAYS} -print -delete | wc -l)
echo "   ✓ Purged ${PURGED} old daily archive(s)."
# Kite instrument caches are rebuilt every day and not worth archiving.
CACHES=$(find "${BASE}/STOCK_SWING_V1_updated/logs" -maxdepth 1 -type f -name "nfo_instruments_*.json" -mtime +${KEEP_DAYS} -print -delete | wc -l)
echo "   ✓ Removed ${CACHES} instrument cache file(s) older than ${KEEP_DAYS} days."
step "6/7" "Swap and disk checks..."
if ! swapon --show | grep -q "/swapfile"; then
    echo "   WARNING: swap was inactive; activating /swapfile..."
    sudo swapon /swapfile 2>/dev/null || fail "Swap could not be activated"
fi
FREE_GB=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
if [ "${FREE_GB:-0}" -lt "${MIN_FREE_GB}" ]; then
    fail "Low disk space: ${FREE_GB} GB free (limit ${MIN_FREE_GB} GB)"
else
    echo "   ✓ Disk: ${FREE_GB} GB free."
fi

step "7/7" "Resource snapshot"
free -h
echo
df -h /
echo
du -sh "${V16}/logs" "${BASE}/cron_logs" "${BASE}/STOCK_SWING_V1_updated/logs" "${ARCHIVE_DIR}" 2>/dev/null || true
[ -d "${V147}/logs" ] && du -sh "${V147}/logs" 2>/dev/null

echo
if [ "${#FAILURES[@]}" -gt 0 ]; then
    MSG="⚠️ <b>VM maintenance problem</b> ($(TZ=Asia/Kolkata date '+%d %b %H:%M IST'))"
    for f in "${FAILURES[@]}"; do MSG+=$'\n'"• ${f}"; done
    notify_telegram "${MSG}"
    echo "========================================================"
    echo " Maintenance finished with ${#FAILURES[@]} problem(s); Telegram alert sent."
    echo "========================================================"
    exit 1
fi
echo "========================================================"
echo " Daily Maintenance Completed Successfully at $(TZ="Asia/Kolkata" date "+%H:%M:%S IST")"
echo " System is ready for 7:00 AM Token Auth & Market Trading"
echo "========================================================"
