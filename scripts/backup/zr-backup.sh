#!/usr/bin/env bash
# ZeroRadius backups (#157). Runs in the `backup` service of the primary.
#
#   zr-backup.sh loop      nightly full backup + binlog archive (the service)
#   zr-backup.sh full      one full backup now
#   zr-backup.sh binlogs   archive the closed binlogs now
#
# Full backups: mariadb-backup streamed and gzipped to
# BACKUP_DIR/full/<UTC time>.mbstream.gz. Binlogs: copied to BACKUP_DIR/binlogs
# every BACKUP_BINLOG_INTERVAL seconds, for point-in-time recovery. Each run
# writes its result to full.json / binlogs.json in the state directory, which
# the panel reads (GET /system/backup-status). While a full backup runs, its
# progress is in full.progress.json there and in a log line every 10 % (#194).
#
# Settings (.env): BACKUP_TIME (HH:MM UTC, default 02:30), BACKUP_RETENTION_DAYS
# (default 7; the newest successful full backup is always kept),
# BACKUP_BINLOG_INTERVAL (seconds, default 300).
#
# Exit codes: 0 success, 1 failure or invalid setting.
set -uo pipefail

BACKUP_DIR="${ZR_BACKUP_DIR:-/backups}"
STATE_DIR="${ZR_STATE_DIR:-/var/lib/zr-backup}"
DATADIR="${ZR_DATADIR:-/var/lib/mysql}"
DB_HOST="${ZR_DB_HOST:-db}"
BACKUP_TIME="${BACKUP_TIME:-02:30}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
BINLOG_INTERVAL="${BACKUP_BINLOG_INTERVAL:-300}"
# A failed nightly full backup is retried at most once per this many seconds.
FULL_RETRY_SECONDS=3600
# Full backup progress (#194): bytes counted per read, seconds between writes
# of full.progress.json (the tests make both small).
PROGRESS_CHUNK="${ZR_PROGRESS_CHUNK:-8388608}"
PROGRESS_INTERVAL="${ZR_PROGRESS_INTERVAL:-5}"

FULL_DIR="$BACKUP_DIR/full"
BINLOG_DIR="$BACKUP_DIR/binlogs"
SUFFIX=".mbstream.gz"
PROGRESS="$STATE_DIR/full.progress.json"

die() {
    echo "ERROR: $*" >&2
    exit 1
}

now() { echo "${ZR_NOW:-$(date -u +%s)}"; }

# fmt EPOCH FORMAT (GNU date in the container, BSD date in the tests on macOS)
fmt() { date -u -d "@$1" "+$2" 2>/dev/null || date -u -r "$1" "+$2"; }

# Epoch of a backup name such as 20261205T023000Z.mbstream.gz
name_epoch() {
    local s="${1%%"$SUFFIX"}"
    local iso="${s:0:4}-${s:4:2}-${s:6:2} ${s:9:2}:${s:11:2}:${s:13:2}"
    date -u -d "$iso" +%s 2>/dev/null || date -u -j -f "%Y-%m-%d %H:%M:%S" "$iso" +%s
}

mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1"; }

validate() {
    [[ "$BACKUP_TIME" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] \
        || die "BACKUP_TIME='$BACKUP_TIME' is invalid: use HH:MM (UTC), e.g. 02:30."
    [[ "$RETENTION_DAYS" =~ ^[1-9][0-9]*$ ]] \
        || die "BACKUP_RETENTION_DAYS='$RETENTION_DAYS' is invalid: use a whole number of days (1 or more)."
    [[ "$BINLOG_INTERVAL" =~ ^[1-9][0-9]*$ ]] \
        || die "BACKUP_BINLOG_INTERVAL='$BINLOG_INTERVAL' is invalid: use a number of seconds (1 or more)."
}

# Client options file: the password never appears on a command line.
CNF=""
make_cnf() {
    [[ -n "$CNF" ]] && return
    CNF="$(mktemp)"
    chmod 600 "$CNF"
    local pass="${MYSQL_ROOT_PASSWORD:-}"
    pass="${pass//\\/\\\\}"
    pass="${pass//\"/\\\"}"
    printf '[client]\nuser=root\npassword="%s"\nhost=%s\n' "$pass" "$DB_HOST" >"$CNF"
    trap 'rm -f "$CNF" "$PROGRESS"' EXIT
}

db() {
    make_cnf
    mariadb --defaults-extra-file="$CNF" -N -e "$1"
}

json_str() {
    local s="$1"
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    s="${s//$'\n'/ }"
    s="${s//$'\r'/}"
    s="${s//$'\t'/ }"
    printf '"%s"' "$s"
}

# write_state KIND OK(true|false) ERROR FILE [EXTRA] — keeps last_success on
# failure. EXTRA is appended to the JSON object as is (run details, #197).
write_state() {
    local kind="$1" ok="$2" error="$3" file="$4" extra="${5:-}" path="$STATE_DIR/$1.json"
    local at last_success="null" err="null" f="null"
    at="$(fmt "$(now)" "%Y-%m-%dT%H:%M:%SZ")"
    if [[ "$ok" == true ]]; then
        last_success="\"$at\""
    elif [[ -f "$path" ]]; then
        last_success="$(sed -n -E 's/.*"last_success": *("[^"]*"|null).*/\1/p' "$path")"
        last_success="${last_success:-null}"
    fi
    [[ -n "$error" ]] && err="$(json_str "$error")"
    [[ -n "$file" ]] && f="$(json_str "$file")"
    mkdir -p "$STATE_DIR"
    printf '{"kind": "%s", "ok": %s, "last_attempt": "%s", "last_success": %s, "file": %s, "error": %s%s}\n' \
        "$kind" "$ok" "$at" "$last_success" "$f" "$err" "$extra" >"$path.tmp"
    mv "$path.tmp" "$path"
}

# Full backups, oldest first.
list_fulls() {
    [[ -d "$FULL_DIR" ]] || return 0
    find "$FULL_DIR" -maxdepth 1 -type f -name "*$SUFFIX" -exec basename {} \; | sort
}

# Start time (epoch) of the oldest kept full backup; empty if none.
oldest_full_epoch() {
    local first
    first="$(list_fulls | head -n 1)"
    [[ -n "$first" ]] && name_epoch "$first"
}

# run_details START SIZE — start, end, duration and size of a full backup as
# JSON members for write_state (#197). SIZE is empty when there is no file.
run_details() {
    local start="$1" size="${2:-null}" end
    end="$(now)"
    printf ', "started_at": "%s", "finished_at": "%s", "duration_seconds": %s, "size_bytes": %s' \
        "$(fmt "$start" "%Y-%m-%dT%H:%M:%SZ")" "$(fmt "$end" "%Y-%m-%dT%H:%M:%SZ")" \
        "$(( end - start ))" "$size"
}

# datadir_bytes — estimated size of what a full backup copies: the data
# directory without the binlogs (archived separately), the temporary
# tablespace (not copied) and the redo log (only the part written during the
# run is copied).
datadir_bytes() {
    local total=0 size
    local sizer=(stat -c %s)
    stat -c %s / >/dev/null 2>&1 || sizer=(stat -f %z)
    while IFS= read -r size; do
        [[ "$size" =~ ^[0-9]+$ ]] && total=$(( total + size ))
    done < <(find "$DATADIR" -type f ! -name '*-bin.[0-9]*' ! -name '*-bin.index' \
        ! -name 'ib_logfile*' ! -name 'ibtmp*' \
        -exec "${sizer[@]}" {} + 2>/dev/null)
    echo "$total"
}

# write_progress START DONE TOTAL — full.progress.json; prints the percentage
# and ETA ("" when unknown). The stream can end up larger than the data
# directory: the percentage stops at 100 and the ETA is unknown from there.
write_progress() {
    local start="$1" done="$2" total="$3" elapsed pct="null" eta="null"
    elapsed=$(( $(now) - start ))
    if (( total > 0 )); then
        pct=$(( done * 100 / total ))
        (( pct > 100 )) && pct=100
        if (( done > 0 && elapsed > 0 && done < total )); then
            eta=$(( (total - done) * elapsed / done ))
        fi
    fi
    printf '{"started_at": "%s", "updated_at": "%s", "bytes_done": %s, "bytes_total": %s, "percent": %s, "eta_seconds": %s}\n' \
        "$(fmt "$start" "%Y-%m-%dT%H:%M:%SZ")" "$(fmt "$(now)" "%Y-%m-%dT%H:%M:%SZ")" \
        "$done" "$total" "$pct" "$eta" >"$PROGRESS.tmp"
    mv "$PROGRESS.tmp" "$PROGRESS"
    echo "$pct $eta"
}

# meter START TOTAL — copies stdin to stdout counting the bytes, for the
# progress of a full backup. Log lines go to fd 3.
meter() {
    local start="$1" total="$2" done=0 n last_write decile=0 pct eta
    last_write="$(now)"
    write_progress "$start" 0 "$total" >/dev/null
    exec 5>&1
    while :; do
        n="$(head -c "$PROGRESS_CHUNK" | tee /dev/fd/5 | wc -c | tr -d ' ')"
        (( n > 0 )) || break
        done=$(( done + n ))
        (( total > 0 )) || continue
        pct=$(( done * 100 / total ))
        if (( pct / 10 > decile || $(now) - last_write >= PROGRESS_INTERVAL )); then
            read -r pct eta < <(write_progress "$start" "$done" "$total")
            last_write="$(now)"
            if (( pct / 10 > decile )); then
                decile=$(( pct / 10 ))
                if (( pct >= 100 )); then
                    echo "Full backup 100 % (finishing)" >&3
                elif [[ "$eta" != null ]]; then
                    echo "Full backup $pct % (ETA $(( eta < 60 ? 1 : (eta + 59) / 60 )) min)" >&3
                else
                    echo "Full backup $pct %" >&3
                fi
            fi
        fi
    done
    exec 5>&-
}

prune() {
    local cutoff newest name oldest f
    cutoff=$(( $(now) - RETENTION_DAYS * 86400 ))
    newest="$(list_fulls | tail -n 1)"
    while IFS= read -r name; do
        [[ -z "$name" || "$name" == "$newest" ]] && continue
        if (( $(name_epoch "$name") < cutoff )); then
            rm -f "$FULL_DIR/$name"
            echo "Removed full backup $name (older than $RETENTION_DAYS days)."
        fi
    done < <(list_fulls)
    # Binlogs last written before the oldest kept full backup are not needed
    # to replay from it.
    oldest="$(oldest_full_epoch)"
    [[ -n "$oldest" && -d "$BINLOG_DIR" ]] || return 0
    for f in "$BINLOG_DIR"/*; do
        [[ -f "$f" ]] || continue
        (( $(mtime "$f") < oldest )) && rm -f "$f"
    done
    return 0
}

do_full() {
    local start name out err rc
    start="$(now)"
    name="$(fmt "$start" "%Y%m%dT%H%M%SZ")$SUFFIX"
    out="$FULL_DIR/$name"
    mkdir -p "$FULL_DIR"
    rm -f "$FULL_DIR"/*.partial
    make_cnf
    err="$(mktemp)"
    echo "$start" >"$STATE_DIR/full.attempt" 2>/dev/null || { mkdir -p "$STATE_DIR"; echo "$start" >"$STATE_DIR/full.attempt"; }
    echo "Full backup to $out..."
    exec 3>&1  # progress log lines from meter, which writes stdout to gzip
    mariadb-backup --defaults-extra-file="$CNF" --backup --datadir="$DATADIR" \
        --target-dir=/tmp --stream=mbstream 2>"$err" \
        | meter "$start" "$(datadir_bytes)" | gzip >"$out.partial"
    rc=("${PIPESTATUS[@]}")
    rm -f "$PROGRESS"
    if [[ "${rc[0]}" == 0 && "${rc[1]}" == 0 && "${rc[2]}" == 0 ]]; then
        mv "$out.partial" "$out"
        rm -f "$err"
        write_state full true "" "$name" "$(run_details "$start" "$(wc -c <"$out" | tr -d ' ')")"
        echo "Full backup done: $name."
        prune
        return 0
    fi
    rm -f "$out.partial"
    local msg
    msg="$(grep -v '^\s*$' "$err" | tail -n 3)"
    rm -f "$err"
    write_state full false "${msg:-mariadb-backup failed (exit ${rc[0]}), gzip exit ${rc[2]}}" "" \
        "$(run_details "$start")"
    echo "ERROR: full backup failed: $msg" >&2
    return 1
}

do_binlogs() {
    local out status last logs active name src dst oldest pos_file="$STATE_DIR/binlog.pos"
    mkdir -p "$STATE_DIR" "$BINLOG_DIR"
    if ! out="$(db "SHOW MASTER STATUS" 2>&1)"; then
        write_state binlogs false "$out" ""
        echo "ERROR: binlog archive: $out" >&2
        return 1
    fi
    status="$(printf '%s\n' "$out" | head -n 1 | cut -f1,2)"
    [[ -n "$status" ]] || { write_state binlogs false "binary logging is off on the database" ""; return 1; }
    last="$(cat "$pos_file" 2>/dev/null || true)"
    if [[ "$status" != "$last" ]]; then
        # Close the current binlog so what was written since the last run can
        # be archived.
        if ! out="$(db "FLUSH BINARY LOGS" 2>&1)"; then
            write_state binlogs false "$out" ""
            return 1
        fi
        out="$(db "SHOW MASTER STATUS" 2>&1)" || { write_state binlogs false "$out" ""; return 1; }
        status="$(printf '%s\n' "$out" | head -n 1 | cut -f1,2)"
    fi
    if ! logs="$(db "SHOW BINARY LOGS" 2>&1)"; then
        write_state binlogs false "$logs" ""
        return 1
    fi
    active="$(printf '%s\n' "$logs" | tail -n 1 | cut -f1)"
    oldest="$(oldest_full_epoch)"
    while IFS= read -r name; do
        [[ -z "$name" || "$name" == "$active" ]] && continue
        src="$DATADIR/$name"
        dst="$BINLOG_DIR/$name"
        if [[ ! -f "$src" ]]; then
            [[ -f "$dst" ]] && continue
            write_state binlogs false "binlog $name is listed by the server but missing from $DATADIR" ""
            return 1
        fi
        # Not needed by any kept full backup (and pruned already).
        [[ -n "$oldest" ]] && (( $(mtime "$src") < oldest )) && continue
        if [[ ! -f "$dst" ]] || [[ "$(wc -c <"$src")" != "$(wc -c <"$dst")" ]]; then
            if ! cp -p "$src" "$dst.partial" || ! mv "$dst.partial" "$dst"; then
                rm -f "$dst.partial"
                write_state binlogs false "cannot copy $name to $BINLOG_DIR" ""
                return 1
            fi
        fi
    done < <(printf '%s\n' "$logs" | cut -f1)
    echo "$status" >"$pos_file"
    write_state binlogs true "" ""
    return 0
}

# Runs one operation under a lock, so a manual run waits for the service.
locked() {
    mkdir -p "$STATE_DIR"
    if command -v flock >/dev/null 2>&1; then
        (
            flock -w 7200 9 || die "another backup run holds the lock."
            "$@"
        ) 9>"$STATE_DIR/.lock"
    else
        "$@"
    fi
}

full_due() {
    local t today_run newest attempt hh mm
    t="$(now)"
    hh="${BACKUP_TIME%%:*}"
    mm="${BACKUP_TIME##*:}"
    today_run=$(( t - t % 86400 + 10#$hh * 3600 + 10#$mm * 60 ))
    (( t >= today_run )) || return 1
    newest="$(list_fulls | tail -n 1)"
    [[ -n "$newest" ]] && (( $(name_epoch "$newest") >= today_run )) && return 1
    attempt="$(cat "$STATE_DIR/full.attempt" 2>/dev/null || echo 0)"
    (( t - attempt >= FULL_RETRY_SECONDS ))
}

loop() {
    # A run killed with the container leaves its progress file behind.
    rm -f "$PROGRESS"
    echo "Backup service: full backup daily at $BACKUP_TIME UTC to $FULL_DIR, binlogs every ${BINLOG_INTERVAL}s, retention $RETENTION_DAYS days."
    if [[ -z "$(list_fulls)" ]]; then
        locked do_full || true
    fi
    while true; do
        locked do_binlogs || true
        if full_due; then
            locked do_full || true
        fi
        [[ -n "${ZR_LOOP_ONCE:-}" ]] && return 0
        sleep "$BINLOG_INTERVAL"
    done
}

validate
case "${1:-}" in
    loop) loop ;;
    full) locked do_full ;;
    binlogs) locked do_binlogs ;;
    -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" ;;
    *) die "usage: zr-backup.sh loop|full|binlogs (see --help)" ;;
esac
