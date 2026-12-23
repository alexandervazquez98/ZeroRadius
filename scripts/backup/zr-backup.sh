#!/usr/bin/env bash
# ZeroRadius backups (#157). Runs in the `backup` service of the primary, and of
# a replica that takes its own backups (#335).
#
#   zr-backup.sh loop      nightly full backup + binlog archive (the service)
#   zr-backup.sh full      one full backup now
#   zr-backup.sh binlogs   archive the closed binlogs now
#   zr-backup.sh files     copy the server files now, if they changed (primary)
#
# Full backups: mariadb-backup streamed and gzipped to
# BACKUP_DIR/full/<UTC time>.mbstream.gz. Binlogs: copied to BACKUP_DIR/binlogs
# every BACKUP_BINLOG_INTERVAL seconds, for point-in-time recovery. Each run
# writes its result to full.json / binlogs.json in the state directory, which
# the panel reads (GET /system/backup-status). While a full backup runs, its
# progress is in full.progress.json there and in a log line every 10 % (#194).
# Each run also writes `report`, one line the node's heartbeat carries to the
# primary (#335), see write_report.
#
# When the server started a new binlog sequence (join-replica.sh --reseed), the
# earlier backups cannot be mixed with the new ones: they move to
# BACKUP_DIR/before-reseed-<time>/ (same layout, for restore.sh --backup-dir),
# deleted after BACKUP_RETENTION_DAYS, and a new full backup starts.
#
# A full backup does not start when the disk has no room for one like the last:
# the database may be on the same disk.
#
# Server files (#335): the primary packs what the database backup does not hold
# (.env, certificates, local overrides, the configuration history of Oxidized),
# encrypts it with the public half of the recovery key created in the panel and
# stores it in the database, once a day after BACKUP_TIME and only when it
# changed. Replication and the backups of every node carry it. Only the recovery
# key opens it: scripts/backup/restore-files.sh.
#
# Settings (.env): BACKUP_TIME (HH:MM UTC, default 02:30), BACKUP_RETENTION_DAYS
# (default 7; the newest successful full backup is always kept),
# BACKUP_BINLOG_INTERVAL (seconds, default 300), SERVER_FILES_MAX_MB (largest
# copy of the server files, default 50).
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
FILES_MAX_MB="${SERVER_FILES_MAX_MB:-50}"
# Mounts of the compose service: server/ (this checkout), oxidized/ and
# radius-certs/ (volumes). Their names are the top folders of the copy.
FILES_ROOT="${ZR_FILES_ROOT:-/zr-files}"
FILES_KEEP=7
# Rows of 3 MiB: under max_allowed_packet as base64, and a multiple of 3, so
# the parts join without padding.
FILES_CHUNK=3145728
# A failed nightly full backup is retried at most once per this many seconds.
FULL_RETRY_SECONDS=3600
# Full backup progress (#194): bytes counted per read, seconds between writes
# of full.progress.json (the tests make both small).
PROGRESS_CHUNK="${ZR_PROGRESS_CHUNK:-8388608}"
PROGRESS_INTERVAL="${ZR_PROGRESS_INTERVAL:-5}"

FULL_DIR="$BACKUP_DIR/full"
BINLOG_DIR="$BACKUP_DIR/binlogs"
# Node that owns the backups, its newest binlog at the last run and binlog_id.
SEQUENCE="$BACKUP_DIR/.sequence"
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
    write_report
}

free_bytes() {
    df -Pk "$BACKUP_DIR" 2>/dev/null | awk 'NR == 2 { printf "%.0f", $4 * 1024 }'
}

# state_ok KIND / state_time KIND: result (1 or 0) and epoch of the last success
# (0 = none) of the state file of KIND.
state_ok() { grep -q '"ok": true' "$STATE_DIR/$1.json" 2>/dev/null && echo 1 || echo 0; }

state_time() {
    local iso
    iso="$(sed -n -E 's/.*"last_success": *"([^"]*)".*/\1/p' "$STATE_DIR/$1.json" 2>/dev/null)"
    [[ -n "$iso" ]] || { echo 0; return; }
    date -u -d "$iso" +%s 2>/dev/null || date -u -j -f "%Y-%m-%dT%H:%M:%SZ" "$iso" +%s 2>/dev/null || echo 0
}

# write_report: one line of numbers for the heartbeat (radius/heartbeat.sh):
# 1:<full ok>:<last full, epoch>:<size of the newest full>:<binlogs ok>:<last binlog copy, epoch>:<free bytes>
# Free space: 0 is unknown, a full disk is 1.
write_report() {
    local newest size=0 free
    newest="$(list_fulls | tail -n 1)"
    [[ -n "$newest" ]] && size="$(wc -c <"$FULL_DIR/$newest" | tr -d ' ')"
    free="$(free_bytes)"
    [[ "$free" == 0 ]] && free=1
    printf '1:%s:%s:%s:%s:%s:%s\n' "$(state_ok full)" "$(state_time full)" "${size:-0}" \
        "$(state_ok binlogs)" "$(state_time binlogs)" "${free:-0}" >"$STATE_DIR/report.tmp"
    mv "$STATE_DIR/report.tmp" "$STATE_DIR/report"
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

# Magic, time, type and server id of the first event of a binlog: the same for
# the same file while it is written and after it is closed.
binlog_id() { head -c 13 "$1" | od -An -tx1; }

binlog_names() { # binlog_names DIR: oldest first; a replica's relay logs are not binlogs
    find "$1" -maxdepth 1 -type f -name '*-bin.[0-9]*' ! -name '*.partial' ! -name '*relay*' \
        2>/dev/null | sed 's#.*/##' | awk -F. '{ print $NF "\t" $0 }' | sort -n | cut -f2
}

# True when the backups belong to an earlier binlog sequence of the server, or
# to another server. SEQUENCE has the newest binlog of the last run, for
# backups without archived binlogs.
new_sequence() {
    local name id server archived recorded="" recorded_id=""
    [[ -f "$SEQUENCE" ]] && IFS=$'\t' read -r _ recorded recorded_id <"$SEQUENCE"
    if [[ -n "$recorded" && -f "$DATADIR/$recorded" ]]; then
        [[ "$(binlog_id "$DATADIR/$recorded")" == "$recorded_id" ]] || return 0
    fi
    # The newest archived binlog that the server still has is enough: an archive
    # can hold thousands, and this runs every BACKUP_BINLOG_INTERVAL.
    while IFS= read -r name; do
        [[ -n "$name" && -f "$DATADIR/$name" ]] || continue
        # Too short to compare: a damaged copy, not another sequence.
        (( $(wc -c <"$BINLOG_DIR/$name") >= 13 )) || continue
        [[ "$(binlog_id "$BINLOG_DIR/$name")" == "$(binlog_id "$DATADIR/$name")" ]] || return 0
        break
    done < <(binlog_names "$BINLOG_DIR" | sort -r)
    server="$(binlog_names "$DATADIR" | tail -n 1)"
    [[ -n "$server" ]] || return 1
    archived="$(binlog_names "$BINLOG_DIR" | tail -n 1)"
    for id in "$archived" "$recorded"; do
        [[ -n "$id" ]] && (( 10#${server##*.} < 10#${id##*.} )) && return 0
    done
    return 1
}

# Before each run. Returns 0 when nothing changed, 1 when it moved the backups of
# an earlier sequence aside, 2 (reason in SEQUENCE_ERROR) when they belong to
# another node, which must not lose them.
SEQUENCE_ERROR=""
check_sequence() {
    local node="${NODE_NAME:-node-1}" owner="" newest old moved=0
    if [[ -n "$(list_fulls)$(binlog_names "$BINLOG_DIR")" ]] && new_sequence; then
        [[ -f "$SEQUENCE" ]] && owner="$(cut -f1 "$SEQUENCE")"
        if [[ -n "$owner" && "$owner" != "$node" ]]; then
            SEQUENCE_ERROR="the backup directory holds the backups of another node ($owner): set BACKUP_DIR to a directory of this node, or delete the file .sequence in it if this node replaces that one"
            return 2
        fi
        old="$BACKUP_DIR/before-reseed-$(fmt "$(now)" "%Y%m%dT%H%M%SZ")"
        if ! mkdir -p "$old" \
            || { [[ -d "$FULL_DIR" ]] && ! mv "$FULL_DIR" "$old/full"; } \
            || { [[ -d "$BINLOG_DIR" ]] && ! mv "$BINLOG_DIR" "$old/binlogs"; }; then
            SEQUENCE_ERROR="cannot move the backups of the earlier binlog sequence to $old"
            return 2
        fi
        rm -f "$STATE_DIR/binlog.pos"
        echo "The server started a new binlog sequence: earlier backups moved to $old."
        moved=1
    fi
    newest="$(binlog_names "$DATADIR" | tail -n 1)"
    if [[ -n "$newest" ]]; then
        printf '%s\t%s\t%s\n' "$node" "$newest" "$(binlog_id "$DATADIR/$newest")" >"$SEQUENCE.tmp" \
            && mv "$SEQUENCE.tmp" "$SEQUENCE"
    fi
    return "$moved"
}

prune() {
    local cutoff newest name oldest f d
    cutoff=$(( $(now) - RETENTION_DAYS * 86400 ))
    newest="$(list_fulls | tail -n 1)"
    while IFS= read -r name; do
        [[ -z "$name" || "$name" == "$newest" ]] && continue
        if (( $(name_epoch "$name") < cutoff )); then
            rm -f "$FULL_DIR/$name"
            echo "Removed full backup $name (older than $RETENTION_DAYS days)."
        fi
    done < <(list_fulls)
    for d in "$BACKUP_DIR"/before-reseed-*; do
        [[ -d "$d" ]] || continue
        if (( $(name_epoch "${d##*before-reseed-}") < cutoff )); then
            rm -rf "$d"
            echo "Removed ${d##*/} (older than $RETENTION_DAYS days)."
        fi
    done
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
    local start name out err rc newest size=0 free
    start="$(now)"
    check_sequence
    if [[ $? == 2 ]]; then
        write_state full false "$SEQUENCE_ERROR" "" "$(run_details "$start")"
        echo "ERROR: full backup: $SEQUENCE_ERROR" >&2
        return 1
    fi
    name="$(fmt "$start" "%Y%m%dT%H%M%SZ")$SUFFIX"
    out="$FULL_DIR/$name"
    mkdir -p "$FULL_DIR"
    rm -f "$FULL_DIR"/*.partial
    make_cnf
    err="$(mktemp)"
    echo "$start" >"$STATE_DIR/full.attempt" 2>/dev/null || { mkdir -p "$STATE_DIR"; echo "$start" >"$STATE_DIR/full.attempt"; }
    newest="$(list_fulls | tail -n 1)"
    [[ -n "$newest" ]] && size="$(wc -c <"$FULL_DIR/$newest" | tr -d ' ')"
    free="$(free_bytes)"
    if [[ -n "$free" ]] && (( free < size * 11 / 10 )); then
        # Expired backups are normally removed after a successful run.
        prune
        free="$(free_bytes)"
    fi
    if [[ -n "$free" ]] && (( free < size * 11 / 10 )); then
        rm -f "$err"
        write_state full false "not enough free space in the backup directory: $free bytes free, the last full backup took $size" "" \
            "$(run_details "$start")"
        echo "ERROR: full backup not started: not enough free space ($free bytes free, the last one took $size)." >&2
        return 1
    fi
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
    mkdir -p "$STATE_DIR"
    check_sequence
    case $? in
        1) do_full || true ;;
        2)
            write_state binlogs false "$SEQUENCE_ERROR" ""
            echo "ERROR: binlog archive: $SEQUENCE_ERROR" >&2
            return 1
            ;;
    esac
    mkdir -p "$BINLOG_DIR"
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

# --- server files (#335) ---------------------------------------------------------

files_fail() { # files_fail MESSAGE
    write_state files false "$1" ""
    echo "ERROR: server files: $1" >&2
}

# Paths to pack, relative to FILES_ROOT, one per line. In a Git repository the
# references go first: a commit made meanwhile then adds objects nobody points
# to, instead of a reference to an object that is missing. packed-refs goes
# after refs, the way Git moves them.
files_list() {
    local p repo
    (
        cd "$FILES_ROOT" || exit 1
        for p in server/.env server/docker-compose.override.yml server/certs \
            server/config/oxidized-ssh server/backend/dictionaries radius-certs; do
            # A broken link is listed too, so that tar reports it.
            [[ -e "$p" || -L "$p" ]] && printf '%s\n' "$p"
        done
        for repo in oxidized/repo/*.git; do
            [[ -d "$repo" ]] || continue
            for p in refs packed-refs; do
                [[ -e "$repo/$p" ]] && printf '%s\n' "$repo/$p"
            done
            find "$repo" -mindepth 1 -maxdepth 1 ! -name refs ! -name packed-refs | sort
        done
        exit 0
    )
}

# files_pack CERT OUT: writes the encrypted copy to OUT and the SHA-256 of its
# content to OUT.content. The content never touches the disk in clear.
files_pack() {
    local cert="$1" out="$2" list sort=() rc
    list="$out.list"
    files_list >"$list" || return 1
    grep -qx 'server/.env' "$list" || { echo "$FILES_ROOT/server/.env not found" >&2; return 1; }
    # A stable order, so the same files give the same checksum.
    tar --version 2>/dev/null | grep -q GNU && sort=(--sort=name)
    tar -c -h "${sort[@]+"${sort[@]}"}" --exclude='tmp_obj_*' --exclude='*.lock' -f - -C "$FILES_ROOT" -T "$list" \
        | tee >(sha256sum | cut -d' ' -f1 >"$out.content") \
        | openssl cms -encrypt -binary -stream -aes-256-gcm -outform DER -out "$out" "$cert"
    rc=("${PIPESTATUS[@]}")
    [[ "${rc[0]}" == 0 && "${rc[1]}" == 0 && "${rc[2]}" == 0 ]] || return 1
    # tee does not wait for the checksum.
    local tries=50
    while [[ ! -s "$out.content" ]] && (( tries-- > 0 )); do sleep 0.1; done
    [[ -s "$out.content" ]]
}

# files_sql ENC KEY_ID SHA256 SIZE: one transaction, so a copy is stored whole
# or not at all: on any error it returns 1 without the COMMIT.
files_sql() {
    local enc="$1" key="$2" sha="$3" size="$4" part n=0 node="${NODE_NAME:-node-1}"
    node="${node//[^A-Za-z0-9._-]/_}"
    split -b "$FILES_CHUNK" "$enc" "$enc.part." || return 1
    [[ "$(cat "$enc".part.* | wc -c | tr -d ' ')" == "$size" ]] || return 1
    echo "START TRANSACTION;"
    echo "INSERT INTO server_file_copies (key_id, created_at, node_name, size_bytes, sha256)" \
        "VALUES ($key, UTC_TIMESTAMP(6), '${node:0:64}', $size, '$sha');"
    echo "SET @copy = LAST_INSERT_ID();"
    for part in "$enc".part.*; do
        printf "INSERT INTO server_file_chunks (copy_id, seq, data) VALUES (@copy, %d, FROM_BASE64('" "$n"
        base64 <"$part" | tr -d '\n' || return 1
        echo "'));"
        n=$(( n + 1 ))
    done
    echo "DELETE FROM server_file_copies WHERE id NOT IN" \
        "(SELECT id FROM (SELECT id FROM server_file_copies ORDER BY id DESC LIMIT $FILES_KEEP) AS newest);"
    echo "COMMIT;"
}

# Prints "KEY_ID CERTIFICATE" (one-line base64 DER) of the recovery key in use;
# nothing without one. Returns 1 when the database does not answer.
files_key() {
    local out
    if ! out="$(db "SELECT id, certificate FROM $FILES_DB.server_file_keys ORDER BY id DESC LIMIT 1" 2>&1)"; then
        # During an update the tables may not exist yet.
        [[ "$out" == *"doesn't exist"* ]] && return 0
        printf '%s\n' "$out"
        return 1
    fi
    printf '%s\n' "$out" | tr '\t' ' '
}
FILES_DB="${MYSQL_DATABASE:-radius}"

# files_due KEY_ID: a new recovery key at once, else one run after each
# BACKUP_TIME; after a failure, again in FULL_RETRY_SECONDS.
files_due() {
    local t sched attempt attempt_key
    t="$(now)"
    sched=$(( t - t % 86400 + 10#${BACKUP_TIME%%:*} * 3600 + 10#${BACKUP_TIME##*:} * 60 ))
    (( sched > t )) && sched=$(( sched - 86400 ))
    if [[ "$(cut -d' ' -f1 "$STATE_DIR/files.sent" 2>/dev/null)" == "$1" ]] \
        && [[ "$(state_ok files)" == 1 ]] && (( $(state_time files) >= sched )); then
        return 1
    fi
    read -r attempt attempt_key < <(cat "$STATE_DIR/files.attempt" 2>/dev/null)
    [[ "${attempt_key:-}" == "$1" ]] && (( t - ${attempt:-0} < FULL_RETRY_SECONDS )) && return 1
    return 0
}

# do_files [due]: with `due`, only when files_due says so.
do_files() {
    local when="${1:-}" read_only key id cert tmp enc err sha content sent size out rc tries=3 packed=""
    mkdir -p "$STATE_DIR"
    # The database says who the primary is: after a promotion or a rejoin this
    # container may still have the NODE_ROLE it was created with, and root can
    # write to a read-only replica.
    if ! read_only="$(db "SELECT @@global.read_only" 2>&1)" || ! key="$(files_key)"; then
        # The service reports a database that does not answer with the binlogs,
        # and tries again in the next round.
        [[ "$when" == due ]] && return 1
        files_fail "${key:-$read_only}"
        return 1
    fi
    if [[ "$read_only" != 0 ]]; then
        [[ "$when" == due ]] && return 0
        echo "ERROR: server files are copied on the primary only (this database is read-only)." >&2
        return 1
    fi
    if [[ -z "$key" ]]; then
        [[ "$when" == due ]] && return 0
        echo "ERROR: server files: create the recovery key first (Nodes page)." >&2
        return 1
    fi
    id="${key%% *}"
    cert="${key#* }"
    if ! [[ "$id" =~ ^[0-9]+$ && "$cert" =~ ^[A-Za-z0-9+/=]+$ ]]; then
        files_fail "the recovery key in the database is not valid: create a new one"
        return 1
    fi
    [[ "$when" == due ]] && ! files_due "$id" && return 0
    echo "$(now) $id" >"$STATE_DIR/files.attempt"
    if ! [[ "$FILES_MAX_MB" =~ ^[1-9][0-9]{0,3}$ ]]; then
        files_fail "SERVER_FILES_MAX_MB='$FILES_MAX_MB' is invalid: use a number of megabytes (1 to 9999)"
        return 1
    fi
    tmp="$(mktemp -d)"
    enc="$tmp/copy"
    { echo "-----BEGIN CERTIFICATE-----"; printf '%s\n' "$cert" | fold -w 64; echo "-----END CERTIFICATE-----"; } >"$tmp/cert.pem"
    # tar fails when a file changes while it is read, e.g. during a config backup.
    while (( tries-- > 0 )); do
        files_pack "$tmp/cert.pem" "$enc" 2>"$tmp/err" && { packed=1; break; }
        rm -f "$enc" "$enc.content"
        (( tries > 0 )) && sleep "${ZR_FILES_RETRY_SECONDS:-10}"
    done
    if [[ -z "$packed" ]]; then
        err="$(grep -v '^\s*$' "$tmp/err" | tail -n 3)"
        rm -rf "$tmp"
        files_fail "cannot pack the server files: ${err:-unknown error}"
        return 1
    fi
    size="$(wc -c <"$enc" | tr -d ' ')"
    if (( size > FILES_MAX_MB * 1048576 )); then
        rm -rf "$tmp"
        files_fail "the copy is $(( size / 1048576 + 1 )) MB, over SERVER_FILES_MAX_MB=$FILES_MAX_MB: it was not stored"
        return 1
    fi
    content="$(cat "$enc.content")"
    # files.sent: key, checksum of the content, checksum of the stored copy. The
    # last one shows that the copy is still there (a restore may go back).
    read -r -a sent < <(cat "$STATE_DIR/files.sent" 2>/dev/null) || true
    if [[ "${sent[0]:-}" == "$id" && "${sent[1]:-}" == "$content" && "${sent[2]:-}" =~ ^[0-9a-f]{64}$ ]]; then
        out="$(db "SELECT COUNT(*) FROM $FILES_DB.server_file_copies WHERE key_id = $id AND sha256 = '${sent[2]}'" 2>/dev/null)"
        if [[ "$out" == 1 ]]; then
            rm -rf "$tmp"
            write_state files true "" "unchanged"
            echo "Server files: no changes since the last copy."
            return 0
        fi
    fi
    sha="$(sha256sum <"$enc" | cut -d' ' -f1)"
    make_cnf
    files_sql "$enc" "$id" "$sha" "$size" \
        | mariadb --defaults-extra-file="$CNF" --max-allowed-packet=16M "$FILES_DB" 2>"$tmp/err"
    rc=("${PIPESTATUS[@]}")
    # Only the error line: the statement may follow it.
    err="$(head -n 1 "$tmp/err" | cut -c1-300)"
    rm -rf "$tmp"
    if [[ "${rc[0]}" != 0 || "${rc[1]}" != 0 ]]; then
        files_fail "cannot store the copy in the database: ${err:-unknown error}"
        return 1
    fi
    echo "$id $content $sha" >"$STATE_DIR/files.sent"
    write_state files true "" "stored" ", \"size_bytes\": $size"
    echo "Server files: new copy stored ($size bytes, encrypted)."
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
        # Before the full backup, which then holds the copy of the day.
        locked do_files due || true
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
    files) locked do_files ;;
    -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" ;;
    *) die "usage: zr-backup.sh loop|full|binlogs|files (see --help)" ;;
esac
