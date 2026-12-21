#!/usr/bin/env bash
# ==============================================================================
# Daily pre-market maintenance for the NiftyScanner VM (06:00 IST, Mon-Fri, cron).
# Output goes to cron_logs/cron_maintenance.log via the cron line.
#
# 1. Pip cache, project __pycache__ (not inside virtual environments), stale /tmp files.
# 2. Stale portfolio guard processes, APT cache, journald (7 days / 50 MB).
# 3. Redact Telegram bot tokens accidentally written into logs, then check none are left.
# 4. Check that the weekly log archive is fresh. Logs are archived by
#    STOCK_SWING_V1_updated/tools/weekly_log_archive.py (Saturday 00:30 IST), not here.
# 5. Purge old daily archives (30 days) and Kite instrument caches (5 days).
# 6. Swap, disk and reboot-needed checks.
# 7. Resource snapshot.
# Every run sends one Telegram message: "maintenance OK", or the list of problems.
# A pending reboot is a note in that message, not a problem. No message = the job did
# not run or Telegram failed (see the log).
# ==============================================================================
set -uo pipefail

BASE="/home/ubuntu/NiftyScanner"
V16="${BASE}/v16_stage_20261218"
ARCHIVE_DIR="${BASE}/archives"
WEEKLY_DIR="${ARCHIVE_DIR}/weekly_logs"
REBOOT_FILE="/var/run/reboot-required"
MIN_FREE_GB=5
CACHE_DAYS=5
DAILY_ARCHIVE_DAYS=30
WEEKLY_MAX_AGE_DAYS=8

NOW_IST=$(TZ="Asia/Kolkata" date "+%Y-%m-%d %H:%M:%S IST")
FAILURES=()
NOTES=()
STEP_FAILS=0

step() { echo; echo "[$1] $2"; STEP_FAILS=${#FAILURES[@]}; }
fail() { echo "   ✗ $1"; FAILURES+=("$1"); }
note() { echo "   ! $1"; NOTES+=("$1"); }
step_done() { [ "${#FAILURES[@]}" -eq "${STEP_FAILS}" ] && echo "   ✓ Done."; return 0; }

notify_telegram() {
    # Uses the V16 engine's own Telegram code and credentials; no secrets in this script.
    local text="$1"
    if ( cd "${V16}/scripts" && "${V16}/.venv/bin/python" - "$text" <<'PY'
import sys
from telegram_gui import get_telegram_gui
sys.exit(0 if get_telegram_gui().send_sync(sys.argv[1]) else 1)
PY
    ) >/dev/null 2>&1; then
        echo "   ✓ Telegram message sent."
    else
        echo "   ! Telegram message could not be sent"
    fi
}

apt_clean() {
    # Ubuntu's own update job may hold the APT lock around 06:00, so try three times.
    local i
    for i in 1 2 3; do
        sudo -n apt-get clean >/dev/null 2>&1 && return 0
        [ "$i" -lt 3 ] && sleep 20
    done
    return 1
}

echo "========================================================"
echo "[${NOW_IST}] Starting Daily 6:00 AM System Maintenance"
echo "========================================================"

step "1/7" "Pip cache, Python bytecode caches and stale /tmp files..."
python3 -m pip cache purge >/dev/null 2>&1 || rm -rf /home/ubuntu/.cache/pip/* 2>/dev/null \
    || fail "Pip cache could not be cleared"
# Project caches only: virtual environments keep theirs so jobs do not recompile every morning.
find "${BASE}" \( -name venv -o -name .venv -o -name site-packages \) -prune -o \
     -type d -name "__pycache__" -print0 -prune 2>/dev/null | xargs -0 -r rm -rf 2>/dev/null \
    || fail "Python bytecode caches could not be fully cleared"
# Only this user's files: root's files in /tmp cannot be deleted from here.
find /tmp -maxdepth 1 -type f -user "$(id -un)" ! -name "*.lock" \
     \( -mtime +1 -o -name "cron_*" -o -name mycron -o -name new_cron -o -name update_cron.sh \) \
     -delete 2>/dev/null || fail "Old /tmp files could not be fully cleared"
step_done

step "2/7" "Stale processes, APT cache and journald..."
pkill -f "portfolio_peak_exit_guard.py" 2>/dev/null
[ $? -le 1 ] || fail "Stale portfolio guard process could not be stopped"   # 1 = none running
apt_clean || fail "APT cache could not be cleared"
sudo -n journalctl --vacuum-time=7d --vacuum-size=50M >/dev/null 2>&1 || fail "System journal could not be trimmed"
sudo -n find /var/log -maxdepth 1 \( -name "*.gz" -o -name "*.[0-9]" \) ! -type d -delete 2>/dev/null \
    || fail "Old files in /var/log could not be cleared"
step_done

step "3/7" "Redacting Telegram bot tokens from logs..."
TOKEN_RE='bot[0-9]{8,}:[A-Za-z0-9_-]{30,}'
REDACT_DIRS=()
for d in "${BASE}/cron_logs" "${BASE}/logs" "${BASE}/STOCK_SWING_V1_updated/logs" \
         "${BASE}/PORTFOLIO_PEAK_EXIT_GUARD/logs" "${V16}/logs"; do
    [ -d "$d" ] && REDACT_DIRS+=("$d")
done
if [ "${#REDACT_DIRS[@]}" -eq 0 ]; then
    fail "No log folders found to check for bot tokens"
else
    grep -rlZE "${TOKEN_RE}" "${REDACT_DIRS[@]}" 2>/dev/null \
      | xargs -0 -r sed -i -E "s/${TOKEN_RE}/bot<REDACTED>/g" 2>/dev/null
    grep -rqE "${TOKEN_RE}" "${REDACT_DIRS[@]}" 2>/dev/null
    case $? in
        0) fail "Bot tokens are still present in the logs" ;;
        1) ;;                                                   # none left
        *) fail "Some logs could not be checked for bot tokens" ;;
    esac
fi
step_done

step "4/7" "Weekly log archive check..."
if [ -n "$(find "${WEEKLY_DIR}" -type f -name "*.7z" -mtime -${WEEKLY_MAX_AGE_DAYS} -print -quit 2>/dev/null)" ]; then
    echo "   ✓ Fresh: ${WEEKLY_DIR} ($(du -sh "${WEEKLY_DIR}" 2>/dev/null | cut -f1))"
else
    fail "Weekly log archive: nothing new in the last ${WEEKLY_MAX_AGE_DAYS} days (see cron_weekly_archive.log)"
fi

step "5/7" "Old daily archives (${DAILY_ARCHIVE_DAYS} days) and instrument caches (${CACHE_DAYS} days)..."
if PURGED=$(find "${ARCHIVE_DIR}" -maxdepth 1 -type f -name "logs_archive_*.7z" -mtime +${DAILY_ARCHIVE_DAYS} -print -delete 2>/dev/null | wc -l); then
    echo "   ✓ Purged ${PURGED} old daily archive(s)."
else
    fail "Old daily archives could not be purged"
fi
# Kite instrument caches are rebuilt every day and not worth archiving.
if CACHES=$(find "${BASE}/STOCK_SWING_V1_updated/logs" -maxdepth 1 -type f -name "nfo_instruments_*.json" -mtime +${CACHE_DAYS} -print -delete 2>/dev/null | wc -l); then
    echo "   ✓ Removed ${CACHES} instrument cache file(s)."
else
    fail "Old instrument caches could not be removed"
fi

step "6/7" "Swap, disk and reboot checks..."
if ! swapon --show | grep -q "/swapfile"; then
    echo "   WARNING: swap was inactive; activating /swapfile..."
    sudo -n swapon /swapfile 2>/dev/null || fail "Swap could not be activated"
fi
FREE_GB=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
if [ "${FREE_GB:-0}" -lt "${MIN_FREE_GB}" ]; then
    fail "Low disk space: ${FREE_GB:-unknown} GB free (limit ${MIN_FREE_GB} GB)"
else
    echo "   ✓ Disk: ${FREE_GB} GB free."
fi
if [ -e "${REBOOT_FILE}" ]; then
    note "Reboot needed after Ubuntu updates: do it outside market hours"
else
    echo "   ✓ No reboot needed."
fi

step "7/7" "Resource snapshot"
free -h
echo
df -h /
echo
du -sh "${V16}/logs" "${BASE}/cron_logs" "${BASE}/STOCK_SWING_V1_updated/logs" "${ARCHIVE_DIR}" 2>/dev/null || true

MEM_MB=$(free -m | awk '/^Mem:/ {print $7}')
STAMP=$(TZ=Asia/Kolkata date '+%d %b %H:%M IST')
if [ "${#FAILURES[@]}" -gt 0 ]; then
    MSG="⚠️ <b>VM maintenance problem</b> (${STAMP})"
    for f in "${FAILURES[@]}"; do MSG+=$'\n'"• ${f}"; done
else
    MSG="✅ <b>VM maintenance OK</b> (${STAMP})"
fi
MSG+=$'\n'"Disk free: ${FREE_GB:-?} GB | Memory available: ${MEM_MB:-?} MB"
for n in "${NOTES[@]}"; do MSG+=$'\n'"🔄 ${n}"; done

echo
notify_telegram "${MSG}"
echo "========================================================"
if [ "${#FAILURES[@]}" -gt 0 ]; then
    echo " Maintenance finished with ${#FAILURES[@]} problem(s)."
    echo "========================================================"
    exit 1
fi
echo " Daily Maintenance Completed Successfully at $(TZ="Asia/Kolkata" date "+%H:%M:%S IST")"
echo " System is ready for 7:00 AM Token Auth & Market Trading"
echo "========================================================"
