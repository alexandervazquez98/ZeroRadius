#!/bin/sh
# Node heartbeat sender (HA epic, #158). Started in the background by
# docker-entrypoint.sh; POSIX sh.
#
# Every HEARTBEAT_INTERVAL seconds it sends one Accounting-Request to the
# local `heartbeat` virtual server (sites/heartbeat), which queues it in
# buffer/heartbeat; sites/heartbeat replays it into node_heartbeats on the
# primary. The packet carries:
#   Event-Timestamp     send time
#   Acct-Input-Packets  records waiting in the acct and postauth queues
#   Connect-Info        Status-Server probe of this node: ok | failed | disabled
#   Acct-Multi-Session-Id  version of this node's image (X.Y.Z, #249); left
#                       out when the version file is missing or malformed
#   Called-Station-Id   report of the node's update agent (#252), "<order>:<state>"
#                       with state claim | succeeded | rolled_back | failed;
#                       left out when the report file is missing or malformed
#   Calling-Station-Id  report of the node's backups (#335), seven numbers:
#                       1:<full ok>:<last full>:<size>:<binlogs ok>:<last copy>:<free bytes>
#                       All zeros after the 1 when no run was recorded; left out
#                       on a node that takes no backups
#   Filter-Id           dictionaries in use (#378), "<fingerprint>:<state>" with
#                       state ok | kept | failed; left out when the report file is
#                       missing or malformed
#
# Environment:
#   HEARTBEAT_SECRET     shared secret of the local `heartbeat` client (required;
#                        generated per start by the entrypoint, never logged)
#   HEARTBEAT_INTERVAL   seconds between heartbeats (default 60)
#   HEARTBEAT_PORT       local listener port (default 18122)
#   RADIUS_STATUS_SECRET / RADIUS_STATUS_PORT   Status-Server probe (secret
#                        empty = probe disabled)
#   NODE_NAME            this node's name
#   HEARTBEAT_VERSION_FILE  version file (default /usr/local/lib/zr/VERSION,
#                        copied from radius/VERSION at build time)
#   HEARTBEAT_UPDATE_FILE   update agent report (default /var/lib/zr-update/report,
#                        mounted read-only from the host's .update-agent/)
#   BACKUP_REPORT        `yes`, or a list of compose profiles with
#                        `replica-backup`: this node takes backups
#   HEARTBEAT_BACKUP_FILE  backup report (default /var/lib/zr-backup/report,
#                        written by scripts/backup/zr-backup.sh)
#   HEARTBEAT_DICTIONARY_FILE  dictionary report (default
#                        /var/lib/zr-dictionaries/report, from dictionaries.pl)
# Test hooks: HEARTBEAT_BUFFER_DIR, HEARTBEAT_ITERATIONS (stop after N sends),
# HEARTBEAT_START_DELAY (seconds before the first send, default 10).
#
# `heartbeat.sh --validate` only checks the settings.
#
# A failed probe or send never ends the loop: the next interval tries again.

BUFFER_DIR="${HEARTBEAT_BUFFER_DIR:-/var/log/freeradius/radacct/buffer}"

hb_fail() {
    echo "ERROR: $1" >&2
    return 1
}

# hb_valid_int NAME VALUE MIN MAX
hb_valid_int() {
    case "$2" in
        ''|*[!0-9]*|???????*) hb_fail "$1='$2' is invalid: use a whole number from $3 to $4."; return 1 ;;
    esac
    if [ "$2" -lt "$3" ] || [ "$2" -gt "$4" ]; then
        hb_fail "$1='$2' is invalid: use a whole number from $3 to $4."
        return 1
    fi
}

hb_validate() {
    hb_valid_int HEARTBEAT_INTERVAL "${HEARTBEAT_INTERVAL-60}" 1 86400 || return 1
    hb_valid_int HEARTBEAT_PORT "${HEARTBEAT_PORT-18122}" 1 65535 || return 1
    if [ -z "${HEARTBEAT_SECRET:-}" ]; then
        hb_fail "HEARTBEAT_SECRET is empty: the entrypoint generates it at start."
        return 1
    fi
}

# Records waiting in the detail queues: one header line per record, the
# attribute lines are indented. Includes files being replayed (*.work).
hb_backlog() {
    total=0
    for queue in acct postauth; do
        n=$(cat "$BUFFER_DIR/$queue"/detail-* 2>/dev/null | grep -c '^[^[:space:]]')
        total=$((total + ${n:-0}))
    done
    echo "$total"
}

hb_status() {
    if [ -z "${RADIUS_STATUS_SECRET:-}" ]; then
        echo disabled
    elif printf 'Message-Authenticator = 0x00\n' \
        | radclient -t 3 -r 1 "127.0.0.1:${RADIUS_STATUS_PORT:-18121}" status "$RADIUS_STATUS_SECRET" >/dev/null 2>&1; then
        echo ok
    else
        echo failed
    fi
}

# Prints the image version when the file holds exactly X.Y.Z, else nothing.
hb_version() {
    v=$(head -n 1 "${HEARTBEAT_VERSION_FILE:-/usr/local/lib/zr/VERSION}" 2>/dev/null | tr -d '\r')
    case "$v" in
        *[!0-9.]*|.*|*.|*..*) return 0 ;;
    esac
    case "$v" in
        *.*.*.*) return 0 ;;
        *.*.*) echo "$v" ;;
    esac
}

# Prints the first line of the update agent's report when it is exactly
# <order id>:<claim|succeeded|rolled_back|failed>, else nothing.
hb_update() {
    u=$(head -n 1 "${HEARTBEAT_UPDATE_FILE:-/var/lib/zr-update/report}" 2>/dev/null | tr -d '\r')
    case "$u" in
        ''|*[!0-9a-z_:]*|:*|*:*:*) return 0 ;;
    esac
    id=${u%%:*}
    state=${u#*:}
    case "$id" in
        ''|*[!0-9]*|???????????*) return 0 ;;
    esac
    case "$state" in
        claim|succeeded|rolled_back|failed) echo "$u" ;;
    esac
}

# Prints the backup report of a node that takes backups, else nothing.
hb_backup() {
    case ",${BACKUP_REPORT:-}," in
        *,yes,*|*,replica-backup,*) ;;
        *) return 0 ;;
    esac
    b=$(head -n 1 "${HEARTBEAT_BACKUP_FILE:-/var/lib/zr-backup/report}" 2>/dev/null | tr -d '\r')
    if printf '%s\n' "$b" | grep -Eq '^1(:[0-9]{1,15}){6}$'; then
        echo "$b"
    else
        echo 1:0:0:0:0:0:0
    fi
}

# Prints the report of dictionaries.pl when it is well formed, else nothing.
hb_dictionaries() {
    d=$(head -n 1 "${HEARTBEAT_DICTIONARY_FILE:-/var/lib/zr-dictionaries/report}" 2>/dev/null | tr -d '\r')
    if printf '%s\n' "$d" | grep -Eq '^[0-9a-f]{16}:(ok|kept|failed)$'; then
        echo "$d"
    fi
}

hb_once() {
    backlog=$(hb_backlog)
    status=$(hb_status)
    version=$(hb_version)
    update=$(hb_update)
    backup=$(hb_backup)
    dictionaries=$(hb_dictionaries)
    {
        printf 'Acct-Status-Type = Interim-Update\n'
        printf 'Acct-Session-Id = "heartbeat"\n'
        printf 'NAS-Identifier = "%s"\n' "${NODE_NAME:-node-1}"
        printf 'Event-Timestamp = %s\n' "$(date +%s)"
        printf 'Acct-Input-Packets = %s\n' "$backlog"
        printf 'Connect-Info = "%s"\n' "$status"
        [ -n "$version" ] && printf 'Acct-Multi-Session-Id = "%s"\n' "$version"
        [ -n "$update" ] && printf 'Called-Station-Id = "%s"\n' "$update"
        [ -n "$backup" ] && printf 'Calling-Station-Id = "%s"\n' "$backup"
        [ -n "$dictionaries" ] && printf 'Filter-Id = "%s"\n' "$dictionaries"
        printf 'Message-Authenticator = 0x00\n'
    } | radclient -t 3 -r 1 "127.0.0.1:${HEARTBEAT_PORT:-18122}" acct "$HEARTBEAT_SECRET" >/dev/null 2>&1
}

hb_main() {
    hb_validate || exit 1
    [ "${1:-}" = "--validate" ] && exit 0

    sleep "${HEARTBEAT_START_DELAY:-10}"
    sent=0
    while :; do
        hb_once || echo "heartbeat: send failed, retrying in ${HEARTBEAT_INTERVAL:-60}s"
        sent=$((sent + 1))
        if [ -n "${HEARTBEAT_ITERATIONS:-}" ] && [ "$sent" -ge "$HEARTBEAT_ITERATIONS" ]; then
            break
        fi
        sleep "${HEARTBEAT_INTERVAL:-60}"
    done
}

hb_main "$@"
