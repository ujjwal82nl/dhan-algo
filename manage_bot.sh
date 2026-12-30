#!/usr/bin/env bash
# manage_bot.sh — Start / stop / restart / status helper for options_bot.py (cron-safe)
#
# Usage:
#   ./manage_bot.sh start
#   ./manage_bot.sh stop
#   ./manage_bot.sh restart
#   ./manage_bot.sh status
#
# Example crontab (runs in IST on Mon-Fri):
#   CRON_TZ=Asia/Kolkata
#   10 9  * * 1-5 /home/ujjwal/src/dhanTradehull/manage_bot.sh start
#   35 15 * * 1-5 /home/ujjwal/src/dhanTradehull/manage_bot.sh stop
#   (Stop generates the daily HTML report automatically.)

set -euo pipefail

# Always resolve paths relative to this script's directory (works safely under cron)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON_BIN="${PYTHON_BIN:-$SCRIPT_DIR/.venv/bin/python}"
BOT_SCRIPT="$SCRIPT_DIR/options_bot.py"
REPORT_SCRIPT="$SCRIPT_DIR/generate_report.py"
INTRADAY_REPORT_SCRIPT="$SCRIPT_DIR/generate_intraday_pnl_report.py"
REPORT_ARGS="${REPORT_ARGS:-}"
LOG_RETENTION_DAYS="${LOG_RETENTION_DAYS:-20}"   # Archive & compress logs after this many distinct trading days
LOG_DIR="$SCRIPT_DIR/logs"
ARCHIVE_DIR="$LOG_DIR/archive"
PID_FILE="$LOG_DIR/options_bot.pid"
CONSOLE_LOG="$LOG_DIR/options_bot_console.log"
MANAGE_LOG="$LOG_DIR/manage_bot.log"

# Force IST so datetime.now() in options_bot.py and strategies matches Indian market hours
export TZ="Asia/Kolkata"
export PYTHONUNBUFFERED=1

mkdir -p "$LOG_DIR"

log() {
    local msg
    msg="$(date '+%Y-%m-%d %H:%M:%S %Z') | $*"
    echo "$msg"
    echo "$msg" >> "$MANAGE_LOG"
}

is_running() {
    if [[ ! -f "$PID_FILE" ]]; then
        return 1
    fi
    local pid
    pid="$(tr -d '[:space:]' < "$PID_FILE")"
    if [[ -z "$pid" || ! "$pid" =~ ^[0-9]+$ ]]; then
        return 1
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
        return 1
    fi
    # Guard against PID reuse after a reboot/crash
    local cmd
    cmd="$(ps -p "$pid" -o args= 2>/dev/null || true)"
    if [[ "$cmd" != *"options_bot.py"* ]]; then
        return 1
    fi
    return 0
}

find_stray_pids() {
    pgrep -f "$BOT_SCRIPT" || true
}

start_bot() {
    if [[ ! -x "$PYTHON_BIN" ]]; then
        log "ERROR: Python binary not found or not executable: $PYTHON_BIN"
        exit 1
    fi
    if [[ ! -f "$BOT_SCRIPT" ]]; then
        log "ERROR: Bot script not found: $BOT_SCRIPT"
        exit 1
    fi

    if is_running; then
        log "INFO: options_bot.py is already running (PID $(cat "$PID_FILE")). Skipping start."
        exit 0
    fi

    # Clean up stale PID file if present
    rm -f "$PID_FILE"

    local stray
    stray="$(find_stray_pids)"
    if [[ -n "$stray" ]]; then
        log "WARN: Found existing options_bot.py process(es) without PID file: $stray. Skipping start."
        exit 0
    fi

    log "Starting options_bot.py using $PYTHON_BIN (TZ=$TZ)..."
    nohup "$PYTHON_BIN" "$BOT_SCRIPT" >> "$CONSOLE_LOG" 2>&1 < /dev/null &
    local pid=$!
    echo "$pid" > "$PID_FILE"

    # Brief check to confirm it didn't crash immediately on import/startup
    sleep 2
    if kill -0 "$pid" 2>/dev/null; then
        log "SUCCESS: options_bot.py started (PID $pid). Console log: $CONSOLE_LOG"
    else
        rm -f "$PID_FILE"
        log "ERROR: options_bot.py exited immediately. Check $CONSOLE_LOG"
        tail -n 20 "$CONSOLE_LOG" || true
        exit 1
    fi
}

stop_pid() {
    local pid="$1"
    # Send SIGINT first so options_bot.py catches KeyboardInterrupt and runs tracker.shutdown()
    log "Stopping options_bot.py (PID $pid) with SIGINT..."
    kill -INT "$pid" 2>/dev/null || return 0

    for _ in $(seq 1 10); do
        if ! kill -0 "$pid" 2>/dev/null; then
            log "SUCCESS: options_bot.py (PID $pid) stopped gracefully."
            return 0
        fi
        sleep 1
    done

    log "WARN: PID $pid still running after 10s; sending SIGTERM..."
    kill -TERM "$pid" 2>/dev/null || return 0
    for _ in $(seq 1 5); do
        if ! kill -0 "$pid" 2>/dev/null; then
            log "SUCCESS: options_bot.py (PID $pid) stopped on SIGTERM."
            return 0
        fi
        sleep 1
    done

    log "WARN: PID $pid still running; forcing SIGKILL..."
    kill -KILL "$pid" 2>/dev/null || true
    sleep 1
    log "SUCCESS: options_bot.py (PID $pid) killed."
}

stop_bot() {
    local stopped_any=0

    if is_running; then
        local pid
        pid="$(tr -d '[:space:]' < "$PID_FILE")"
        stop_pid "$pid"
        stopped_any=1
    fi
    rm -f "$PID_FILE"

    # Also stop any stray instance matching the full script path
    local stray
    stray="$(find_stray_pids)"
    if [[ -n "$stray" ]]; then
        for spid in $stray; do
            if [[ "$spid" != "$$" ]]; then
                stop_pid "$spid"
                stopped_any=1
            fi
        done
    fi

    if [[ "$stopped_any" -eq 0 ]]; then
        log "INFO: options_bot.py is not running."
    fi
}

status_bot() {
    if is_running; then
        local pid
        pid="$(tr -d '[:space:]' < "$PID_FILE")"
        echo "RUNNING (PID $pid)"
        ps -p "$pid" -o pid,etime,cmd
        exit 0
    fi
    local stray
    stray="$(find_stray_pids)"
    if [[ -n "$stray" ]]; then
        echo "RUNNING (untracked PID(s): $stray)"
        exit 0
    fi
    echo "STOPPED"
    exit 1
}

generate_report() {
    if [[ ! -f "$REPORT_SCRIPT" ]]; then
        log "WARN: Report script not found: $REPORT_SCRIPT"
        return 0
    fi
    if [[ ! -x "$PYTHON_BIN" ]]; then
        log "WARN: Python binary not executable for report: $PYTHON_BIN"
        return 0
    fi

    log "Generating HTML trading report..."
    # shellcheck disable=SC2086
    if "$PYTHON_BIN" "$REPORT_SCRIPT" $REPORT_ARGS >> "$MANAGE_LOG" 2>&1; then
        log "SUCCESS: Report generated at $SCRIPT_DIR/reports/report_$(date '+%Y-%m-%d').html"
    else
        log "WARN: Report generation failed (see $MANAGE_LOG)."
    fi

    if [[ -f "$INTRADAY_REPORT_SCRIPT" ]]; then
        log "Generating intraday PnL report..."
        if "$PYTHON_BIN" "$INTRADAY_REPORT_SCRIPT" >> "$MANAGE_LOG" 2>&1; then
            log "SUCCESS: Intraday PnL report generated at $SCRIPT_DIR/reports/intraday_pnl_report.html"
        else
            log "WARN: Intraday PnL report generation failed (see $MANAGE_LOG)."
        fi
    fi
}

archive_logs() {
    local today_str
    today_str="$(date '+%Y-%m-%d')"
    mkdir -p "$ARCHIVE_DIR"

    local log_file
    for log_file in "$LOG_DIR/options_bot.log" "$CONSOLE_LOG"; do
        if [[ ! -s "$log_file" ]]; then
            continue
        fi

        local day_count
        day_count="$(grep -oE '^[0-9]{4}-[0-9]{2}-[0-9]{2}' "$log_file" 2>/dev/null | sort -u | wc -l | tr -d '[:space:]')"
        if [[ -n "$day_count" && "$day_count" -ge "$LOG_RETENTION_DAYS" ]]; then
            local base_name archive_path
            base_name="$(basename "$log_file" .log)"
            archive_path="$ARCHIVE_DIR/${base_name}_${today_str}.log.gz"
            if gzip -c "$log_file" > "$archive_path"; then
                : > "$log_file"
                log "Archived $log_file ($day_count trading days >= $LOG_RETENTION_DAYS) -> $archive_path"
            else
                log "WARN: Failed to archive $log_file"
            fi
        fi
    done
}

cleanup_backed_up_files() {
    local backup_marker="$SCRIPT_DIR/.last_backup"
    if [[ ! -f "$backup_marker" ]]; then
        return 0
    fi

    local removed_count=0
    local target_dir
    for target_dir in "$ARCHIVE_DIR" "$SCRIPT_DIR/reports"; do
        if [[ -d "$target_dir" ]]; then
            while IFS= read -r -d '' old_file; do
                rm -f "$old_file"
                removed_count=$((removed_count + 1))
            done < <(find "$target_dir" -type f ! -newer "$backup_marker" -print0 2>/dev/null)
        fi
    done

    if [[ "$removed_count" -gt 0 ]]; then
        log "Cleaned up $removed_count backed-up file(s) older than .last_backup"
    fi
}

case "${1:-}" in
    start)
        start_bot
        ;;
    stop)
        stop_bot
        generate_report
        archive_logs
        cleanup_backed_up_files
        ;;
    restart)
        stop_bot
        sleep 1
        start_bot
        ;;
    status)
        status_bot
        ;;
    report)
        generate_report
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status|report}" >&2
        exit 2
        ;;
esac
