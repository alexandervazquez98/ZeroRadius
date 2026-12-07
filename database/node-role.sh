#!/bin/sh
# MariaDB options for this node's HA role (#154), then the image entrypoint.
#
#   NODE_ROLE              primary (default) | replica
#   NODE_NAME              node name, also used to derive a unique server_id
#   DB_BINLOG_EXPIRE_DAYS  days of binary logs to keep (default 7)
#   HA_PRIMARY_NAME        optional: stable DNS name of the primary, host[:port]
#
# Fence (#179): with HA_PRIMARY_NAME set, a node with NODE_ROLE=primary asks
# that name on every start which server answers (replication account from
# DB_REPLICATION_USER / DB_REPLICATION_PASSWORD). If another server answers
# and accepts writes, a promotion happened while this node was down: it starts
# read_only so it cannot take writes next to the new primary. If nobody
# answers (this node is the primary, or the link is down) it starts writable.
#
# Promotion marker (#180): promote.sh makes a replica writable while it runs
# and leaves ZR_PROMOTED_MARKER in the database volume, so its containers are
# not recreated during the promotion. A replica that carries the marker starts
# as a primary (writable); starting with NODE_ROLE=primary removes it, and
# join-replica.sh removes it when the node becomes a replica again.
#
# Both roles write a binlog with GTID and log_slave_updates, so a replica can
# be promoted to primary. Replicas are read_only: only replication and
# accounts with SUPER (root) can write.
#
# `node-role.sh --print-config` prints the options and exits (used by tests);
# ZR_NODE_ROLE_CNF overrides where they are written.
set -eu

NODE_ROLE="${NODE_ROLE:-primary}"
NODE_NAME="${NODE_NAME:-node-1}"
DB_BINLOG_EXPIRE_DAYS="${DB_BINLOG_EXPIRE_DAYS:-7}"
HA_PRIMARY_NAME="${HA_PRIMARY_NAME:-}"
PROMOTED_MARKER="${ZR_PROMOTED_MARKER:-/var/lib/mysql/zr-promoted-primary}"
CNF_PATH="${ZR_NODE_ROLE_CNF:-/etc/mysql/conf.d/zz-node-role.cnf}"

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

case "$NODE_ROLE" in
    primary|replica) ;;
    *) fail "NODE_ROLE='$NODE_ROLE' is invalid: use 'primary' or 'replica'." ;;
esac
printf '%s' "$NODE_NAME" | grep -Eq '^[A-Za-z0-9._-]{1,64}$' \
    || fail "NODE_NAME='$NODE_NAME' is invalid: use 1-64 letters, digits, '.', '-' or '_'."
case "$DB_BINLOG_EXPIRE_DAYS" in
    ''|*[!0-9]*) fail "DB_BINLOG_EXPIRE_DAYS='$DB_BINLOG_EXPIRE_DAYS' is invalid: use a whole number of days." ;;
esac

# server_id must differ on every node of the topology. A CRC of the node name
# keeps it out of .env; 0 is not allowed, so the range is 1..4294967295.
# Role the database starts with: NODE_ROLE, unless promote.sh marked this
# replica as promoted and its containers were not recreated yet.
role="$NODE_ROLE"
if [ "$NODE_ROLE" = replica ] && [ -e "$PROMOTED_MARKER" ]; then
    role=primary
    echo "NOTE: this replica was promoted by promote.sh; starting writable until its containers are recreated with NODE_ROLE=primary (./scripts/start.sh up -d)." >&2
fi

fence_host=""
fence_port=3306
if [ -n "$HA_PRIMARY_NAME" ]; then
    case "$HA_PRIMARY_NAME" in
        *:*) fence_host="${HA_PRIMARY_NAME%:*}"; fence_port="${HA_PRIMARY_NAME##*:}" ;;
        *) fence_host="$HA_PRIMARY_NAME" ;;
    esac
    printf '%s' "$fence_host" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$' \
        || fail "HA_PRIMARY_NAME='$HA_PRIMARY_NAME' is invalid: use a host name or address, optionally with :port."
    case "$fence_port" in
        ''|*[!0-9]*) fail "HA_PRIMARY_NAME='$HA_PRIMARY_NAME' is invalid: the port must be a number." ;;
    esac
    [ "$fence_port" -ge 1 ] && [ "$fence_port" -le 65535 ] \
        || fail "HA_PRIMARY_NAME='$HA_PRIMARY_NAME' is invalid: the port must be 1-65535."
fi

crc=$(printf '%s' "$NODE_NAME" | cksum | cut -d' ' -f1)
server_id=$(( crc % 4294967295 + 1 ))

# Prints "server_id<TAB>read_only" of the server behind HA_PRIMARY_NAME, or
# fails when it does not answer after a few attempts.
ask_primary_name() {
    attempts=0
    while [ "$attempts" -lt 3 ]; do
        attempts=$((attempts + 1))
        if answer=$(MYSQL_PWD="${DB_REPLICATION_PASSWORD:-}" mariadb \
            -h "$fence_host" -P "$fence_port" -u "${DB_REPLICATION_USER:-zr_repl}" \
            --connect-timeout=5 -N -B -e 'SELECT @@server_id, @@read_only' 2>/dev/null) \
            && [ -n "$answer" ]; then
            printf '%s\n' "$answer"
            return 0
        fi
        [ "$attempts" -lt 3 ] && sleep "${ZR_FENCE_RETRY_DELAY:-2}"
    done
    return 1
}

fenced=0
if [ "$role" = primary ] && [ -n "$fence_host" ]; then
    if answer=$(ask_primary_name); then
        their_id=$(printf '%s' "$answer" | awk '{print $1; exit}')
        their_ro=$(printf '%s' "$answer" | awk '{print $2; exit}')
        if [ "$their_id" != "$server_id" ] && [ "$their_ro" = 0 ]; then
            fenced=1
            echo "ERROR: another primary (server_id $their_id) answers at $HA_PRIMARY_NAME and accepts writes." >&2
            echo "ERROR: this node was demoted while it was down; starting read-only. Rejoin it as a replica (docs/ha-runbook.md)." >&2
        fi
    else
        echo "WARNING: $HA_PRIMARY_NAME does not answer; cannot check for another primary, starting writable." >&2
    fi
fi

config() {
    cat <<EOF
# Generated by node-role.sh for node '$NODE_NAME' ($role). Do not edit.
[mariadb]
server_id = $server_id
log_bin = mysql-bin
binlog_format = ROW
log_slave_updates = ON
gtid_strict_mode = ON
expire_logs_days = $DB_BINLOG_EXPIRE_DAYS
relay_log = relay-bin
EOF
    if [ "$role" = replica ] || [ "$fenced" = 1 ]; then
        echo "read_only = ON"
    fi
}

if [ "${1:-}" = "--print-config" ]; then
    config
    exit 0
fi

config > "$CNF_PATH"
# Recreated as a primary: the promotion is complete.
[ "$NODE_ROLE" = primary ] && rm -f "$PROMOTED_MARKER"
# Same default command as the image when compose passes none.
[ "$#" -gt 0 ] || set -- mariadbd
echo "MariaDB node role: $role (node $NODE_NAME, server_id $server_id)"
exec docker-entrypoint.sh "$@"
