#!/usr/bin/env bash
# ZeroRadius restore (#157): replace this node's database with a backup.
#
#   scripts/backup/restore.sh --to "2026-12-05 14:30"         show the plan
#   scripts/backup/restore.sh --to "2026-12-05 14:30" --yes   restore to that minute
#   scripts/backup/restore.sh --yes                           newest full backup + every archived binlog
#
# Options:
#   --to "YYYY-MM-DD HH:MM[:SS]"  point in time, UTC; uses the newest full
#                                 backup finished before it, then replays the
#                                 archived binlogs up to it
#   --yes                         do it (without it, only the plan is shown)
#   --backup-dir DIR              default: BACKUP_DIR of .env, else ./backups
#   last argument                 database container (default radius-db)
#
# It checks the backup first, then stops the services that write (backup,
# backend, radius, syslog) and the database, replaces the database files with
# the full backup, starts the database, replays the binlogs, moves the binlog
# archive aside (the restored server starts a new binlog sequence), starts the
# services again and takes a new full backup. RADIUS is down meanwhile.
# After restoring a primary, run ./scripts/ha/join-replica.sh --reseed on
# every replica.
#
# Exit codes: 0 restored, 1 refused or failed, 2 docker or the database
# container cannot be reached.

# shellcheck disable=SC2016  # container-side scripts expand inside the container
set -uo pipefail

ZR_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ZR_ENV_FILE="${ZR_ENV_FILE:-$ZR_ROOT/.env}"
ZR_WAIT_SECONDS="${ZR_WAIT_SECONDS:-180}"
ZR_POLL_INTERVAL="${ZR_POLL_INTERVAL:-2}"
# Compose services that write to the database, stopped during the restore.
WRITER_SERVICES=(backup backend radius syslog)
SUFFIX=".mbstream.gz"

die() {
    local code="$1"
    shift
    echo "ERROR: $*" >&2
    exit "$code"
}

usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }

to_epoch() { date -u -d "$1" +%s 2>/dev/null || date -u -j -f "%Y-%m-%d %H:%M:%S" "$1" +%s 2>/dev/null; }
fmt() { date -u -d "@$1" "+$2" 2>/dev/null || date -u -r "$1" "+$2"; }
mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1"; }

TO=""
YES=""
DIR=""
DB="radius-db"
while (( $# )); do
    case "$1" in
        --to) [[ $# -ge 2 ]] || die 1 "--to needs a time, e.g. --to \"2026-12-05 14:30\"."; TO="$2"; shift 2 ;;
        --yes) YES=1; shift ;;
        --backup-dir) [[ $# -ge 2 ]] || die 1 "--backup-dir needs a directory."; DIR="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        -*) die 1 "unknown option $1 (see --help)." ;;
        *) DB="$1"; shift ;;
    esac
done

TARGET=""
if [[ -n "$TO" ]]; then
    [[ "$TO" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}\ [0-9]{2}:[0-9]{2}(:[0-9]{2})?$ ]] \
        || die 1 "--to '$TO' is invalid: use \"YYYY-MM-DD HH:MM\" or \"YYYY-MM-DD HH:MM:SS\" (UTC)."
    [[ ${#TO} -eq 16 ]] && TO="$TO:00"
    TARGET="$(to_epoch "$TO")" || die 1 "--to '$TO' is not a valid date."
    [[ -n "$TARGET" ]] || die 1 "--to '$TO' is not a valid date."
fi

if [[ -z "$DIR" ]]; then
    [[ -f "$ZR_ENV_FILE" ]] && DIR="$(sed -n 's/^BACKUP_DIR=//p' "$ZR_ENV_FILE" | tail -n 1 | tr -d "\"'\r")"
    DIR="${DIR:-./backups}"
fi
[[ "$DIR" = /* ]] || DIR="$ZR_ROOT/${DIR#./}"
[[ -d "$DIR/full" ]] || die 1 "no full backups in $DIR/full (set --backup-dir or BACKUP_DIR)."

# Newest full backup finished (file last written) before the target.
FULL=""
while IFS= read -r name; do
    [[ -z "$name" ]] && continue
    if [[ -z "$TARGET" ]] || (( $(mtime "$DIR/full/$name") <= TARGET )); then
        FULL="$name"
    fi
done < <(find "$DIR/full" -maxdepth 1 -type f -name "*$SUFFIX" -exec basename {} \; | sort)
if [[ -z "$FULL" ]]; then
    [[ -n "$TARGET" ]] && die 1 "no full backup finished before $TO UTC in $DIR/full."
    die 1 "no full backups in $DIR/full."
fi

BINLOGS=()
while IFS= read -r name; do
    [[ -n "$name" ]] && BINLOGS+=("$name")
done < <([[ -d "$DIR/binlogs" ]] && find "$DIR/binlogs" -maxdepth 1 -type f -name '*-bin.[0-9]*' -exec basename {} \; | sort)
last_archived="none"
if (( ${#BINLOGS[@]} )); then
    last_archived="$(fmt "$(mtime "$DIR/binlogs/${BINLOGS[${#BINLOGS[@]}-1]}")" "%Y-%m-%d %H:%M:%S") UTC"
fi

echo "Restore plan for $DB:"
echo "  Full backup:  $FULL (finished $(fmt "$(mtime "$DIR/full/$FULL")" "%Y-%m-%d %H:%M:%S") UTC)"
if [[ -n "$TARGET" ]]; then
    echo "  Replay up to: $TO UTC"
else
    echo "  Replay:       every archived binlog"
fi
echo "  Binlogs:      ${#BINLOGS[@]} archived, last written $last_archived"
echo "  Changes after the last archived binlog are not in the backup."
if [[ -z "$YES" ]]; then
    echo "This REPLACES the database of this node and stops RADIUS while it runs." >&2
    die 1 "nothing changed: run again with --yes to restore."
fi

IMAGE="$(docker inspect -f '{{.Config.Image}}' "$DB" 2>/dev/null)" \
    || die 2 "cannot inspect the database container '$DB' (is docker running?)."
VOLUME="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Name}}{{end}}{{end}}' "$DB" 2>/dev/null)"
[[ -n "$VOLUME" ]] || die 1 "'$DB' has no volume on /var/lib/mysql."
# The writers are the containers of the same compose project.
PROJECT="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$DB" 2>/dev/null)"
WRITERS=()
BACKUP_CONTAINER=""
if [[ -n "$PROJECT" ]]; then
    for service in "${WRITER_SERVICES[@]}"; do
        ctr="$(docker ps -a --filter "label=com.docker.compose.project=$PROJECT" \
            --filter "label=com.docker.compose.service=$service" --format '{{.Names}}' 2>/dev/null | head -n 1)"
        [[ -n "$ctr" ]] || continue
        WRITERS+=("$ctr")
        [[ "$service" == backup ]] && BACKUP_CONTAINER="$ctr"
    done
else
    echo "WARNING: $DB is not part of a compose project: stop the services that write to it yourself." >&2
fi

SCRATCH="zr-restore-$$"
docker volume create "$SCRATCH" >/dev/null || die 2 "cannot create the docker volume $SCRATCH."
trap 'docker volume rm -f "$SCRATCH" >/dev/null 2>&1' EXIT

helper() { # helper STEP SCRIPT [extra docker args...]
    local step="$1" script="$2"
    shift 2
    docker run --rm -e "ZR_STEP=$step" -e "ZR_FULL=$FULL" -e TZ=UTC \
        -v "$SCRATCH:/restore" -v "$DIR:/backups" "$@" \
        --entrypoint bash "$IMAGE" -c "$script"
}

# 1. Extract and prepare the full backup while everything still runs.
echo "Preparing $FULL..."
INFO="$(helper extract '
set -e
mkdir -p /restore/full
gzip -dc "/backups/full/$ZR_FULL" | mbstream -x -C /restore/full
mariadb-backup --prepare --target-dir=/restore/full >/restore/prepare.log 2>&1 \
    || { tail -n 5 /restore/prepare.log >&2; exit 1; }
# Binlog position at the end of the backup (file name depends on the version).
cat /restore/full/mariadb_backup_binlog_info 2>/dev/null \
    || cat /restore/full/xtrabackup_binlog_info 2>/dev/null || true
')" || die 1 "cannot prepare $FULL; nothing was changed."

START_FILE="$(printf '%s\n' "$INFO" | head -n 1 | cut -f1)"
START_POS="$(printf '%s\n' "$INFO" | head -n 1 | cut -f2)"
REPLAY=()
if [[ -n "$START_FILE" ]]; then
    found=""
    for name in "${BINLOGS[@]+"${BINLOGS[@]}"}"; do
        [[ "$name" == "$START_FILE" ]] && found=1
        [[ "$name" > "$START_FILE" || "$name" == "$START_FILE" ]] && REPLAY+=("$name")
    done
    if [[ -z "$found" && ${#REPLAY[@]} -gt 0 ]]; then
        die 1 "binlog $START_FILE (where $FULL ends) is not in $DIR/binlogs: the archive has a gap; nothing was changed."
    fi
    [[ -z "$found" ]] && REPLAY=()
elif [[ -n "$TARGET" ]]; then
    die 1 "$FULL has no binlog position (binary logging was off): cannot restore to a point in time; nothing was changed."
fi

# 2. Stop the writers and the database, replace the database files.
STOPPED=()
for ctr in "${WRITERS[@]+"${WRITERS[@]}"}"; do
    docker stop "$ctr" >/dev/null && STOPPED+=("$ctr")
done
start_writers() {
    local ctr
    for ctr in "${STOPPED[@]+"${STOPPED[@]}"}"; do
        docker start "$ctr" >/dev/null || echo "WARNING: could not start $ctr." >&2
    done
}
docker stop "$DB" >/dev/null || die 2 "cannot stop $DB."
echo "Replacing the database files of $DB..."
helper copy-back '
set -e
find /var/lib/mysql -mindepth 1 -delete
mariadb-backup --copy-back --target-dir=/restore/full --datadir=/var/lib/mysql >/restore/copy.log 2>&1 \
    || { tail -n 5 /restore/copy.log >&2; exit 1; }
chown -R mysql:mysql /var/lib/mysql
' -v "$VOLUME:/var/lib/mysql" \
    || die 1 "copying $FULL into $VOLUME failed: the database files are incomplete. Fix the error and run the restore again."

docker start "$DB" >/dev/null || die 2 "cannot start $DB."
tries=$(( ZR_WAIT_SECONDS / (ZR_POLL_INTERVAL > 0 ? ZR_POLL_INTERVAL : 1) + 1 ))
health=""
while (( tries-- > 0 )); do
    health="$(docker inspect -f '{{.State.Health.Status}}' "$DB" 2>/dev/null)"
    [[ "$health" == healthy ]] && break
    (( tries > 0 && ZR_POLL_INTERVAL > 0 )) && sleep "$ZR_POLL_INTERVAL"
done
[[ "$health" == healthy ]] || die 1 "$DB did not become healthy after the restore (status: ${health:-unknown}); check 'docker logs $DB'. The other services were left stopped."

# 3. Replay the archived binlogs.
if (( ${#REPLAY[@]} )); then
    echo "Replaying ${#REPLAY[@]} binlog(s) from $START_FILE:$START_POS${TO:+ up to $TO UTC}..."
    args=(--start-position="$START_POS")
    [[ -n "$TO" ]] && args+=(--stop-datetime="$TO")
    files=()
    for name in "${REPLAY[@]}"; do files+=("/backups/binlogs/$name"); done
    docker run --rm -e TZ=UTC -v "$DIR:/backups:ro" --entrypoint mariadb-binlog "$IMAGE" \
        "${args[@]}" "${files[@]}" \
        | docker exec -i "$DB" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot'
    rc=("${PIPESTATUS[@]}")
    [[ "${rc[0]}" == 0 && "${rc[1]}" == 0 ]] \
        || die 1 "replaying the binlogs failed (mariadb-binlog exit ${rc[0]}, mariadb exit ${rc[1]}); $DB holds the full backup plus part of the binlogs. The other services were left stopped."
else
    echo "No archived binlogs after $FULL: restored the full backup only."
fi

# 4. The restored server writes a new binlog sequence: keep the old archive apart.
STAMP="$(fmt "${ZR_NOW:-$(date -u +%s)}" "%Y%m%dT%H%M%SZ")"
if [[ -d "$DIR/binlogs" ]]; then
    helper archive "mv /backups/binlogs /backups/binlogs-before-restore-$STAMP" \
        || echo "WARNING: could not move $DIR/binlogs aside; move it before the next binlog archive run." >&2
fi

start_writers
echo "Restored $DB from $FULL${TO:+ up to $TO UTC}."
if [[ -n "$BACKUP_CONTAINER" ]]; then
    echo "Taking a new full backup..."
    docker exec "$BACKUP_CONTAINER" bash /usr/local/bin/zr-backup.sh full \
        || echo "WARNING: the new full backup failed; run: docker exec $BACKUP_CONTAINER bash /usr/local/bin/zr-backup.sh full" >&2
else
    echo "No backup service found: take a new full backup now (docs/backup-runbook.md)." >&2
fi
echo "On an HA primary, now run ./scripts/ha/join-replica.sh --reseed on every replica."
