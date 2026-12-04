#!/usr/bin/env bash
#
# ZeroRadius HA — replication status of this node (#154)
#
# Shows the node role, the replication threads and the lag of a replica, or
# the GTID position of a primary. Run it on the node itself.
#
# Usage:
#   ./scripts/ha/replication-status.sh [container]   # default: radius-db
#
# Exit codes (for monitoring):
#   0  primary, or replica replicating
#   1  replica not replicating (thread stopped, error, or not configured)
#   2  MariaDB cannot be queried
#
# The root password is read inside the container from MYSQL_ROOT_PASSWORD;
# it never appears on this host's command line.

set -uo pipefail

CONTAINER="${1:-radius-db}"

# Single quotes: expanded by the container's shell, not this one.
INNER='echo "NODE_ROLE=${NODE_ROLE:-primary}"; echo "NODE_NAME=${NODE_NAME:-node-1}"; MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mariadb -uroot -e "SELECT @@read_only, @@gtid_current_pos\G SHOW SLAVE STATUS\G"'

if ! raw="$(docker exec "$CONTAINER" sh -c "$INNER" 2>/dev/null)" || [[ -z "$raw" ]]; then
    echo "ERROR: cannot query MariaDB in container '$CONTAINER'." >&2
    exit 2
fi

field() {
    # First "Name: value" or "Name=value" line for Name, value trimmed.
    printf '%s\n' "$raw" | sed -n -E "s/^[[:space:]]*$1(: ?|=)//p" | head -n 1 | sed -E 's/[[:space:]]+$//'
}

role="$(field NODE_ROLE)"
node="$(field NODE_NAME)"
position="$(field '@@gtid_current_pos')"

echo "Role: ${role} (node ${node})"
echo "Read-only: $( [[ "$(field '@@read_only')" == 1 ]] && echo yes || echo no )"
echo "GTID position: ${position:-none}"

io="$(field Slave_IO_Running)"
if [[ "$role" != replica ]]; then
    echo "Status: OK"
    exit 0
fi

if [[ -z "$io" ]]; then
    echo "Replication: not configured"
    echo "Status: NOT REPLICATING"
    exit 1
fi

sql="$(field Slave_SQL_Running)"
lag="$(field Seconds_Behind_Master)"
echo "Primary: $(field Master_Host)"
echo "IO thread: ${io}"
echo "SQL thread: ${sql}"
if [[ "$lag" =~ ^[0-9]+$ ]]; then
    echo "Lag: ${lag} s"
else
    echo "Lag: unknown"
fi
io_error="$(field Last_IO_Error)"
sql_error="$(field Last_SQL_Error)"
[[ -n "$io_error" ]] && echo "IO error: ${io_error}"
[[ -n "$sql_error" ]] && echo "SQL error: ${sql_error}"

if [[ "$io" == Yes && "$sql" == Yes ]]; then
    echo "Status: OK"
    exit 0
fi
echo "Status: NOT REPLICATING"
exit 1
