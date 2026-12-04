#!/usr/bin/env bash
#
# ZeroRadius HA — make this replica follow a new primary (#155)
#
# Run on every remaining replica after a promotion (docs/ha-runbook.md).
# It checks that the target is a writable primary, then reconnects
# replication to it by GTID (MASTER_USE_GTID=slave_pos): the replica continues
# from what it already applied, without copying the data again.
#
# Usage:
#   ./scripts/ha/repoint.sh [--host NAME] [--port N] [container]
#
#   --host  new primary (default: DB_PRIMARY_HOST from .env, the stable name)
#   --port  its MariaDB port (default: DB_PRIMARY_PORT, or 3306)
#
# Running it again on a replica that already follows that primary changes
# nothing. It refuses on a primary and on a node that never replicated (use
# join-replica.sh there).
#
# Exit codes: 0 replicating from the new primary, 1 refused or failed,
#             2 MariaDB unreachable.

set -uo pipefail

# shellcheck source=scripts/ha/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

host=""
port=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --host) host="${2:-}"; shift 2 || zr_die 1 "--host needs a value." ;;
        --port) port="${2:-}"; shift 2 || zr_die 1 "--port needs a value." ;;
        -h|--help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) zr_die 1 "unknown option '$1' (see --help)." ;;
        *) ZR_CONTAINER="$1"; shift ;;
    esac
done

zr_load_env
[[ "$ZR_NODE_ROLE" == replica ]] \
    || zr_die 1 "this node is NODE_ROLE=$ZR_NODE_ROLE: repoint.sh runs only on a replica."
[[ -n "${ZR_REPL_PASSWORD:-}" ]] \
    || zr_die 1 "DB_REPLICATION_PASSWORD is not set in .env: use the same value on every node."
host="${host:-${ZR_PRIMARY_HOST:-}}"
port="${port:-$ZR_PRIMARY_PORT}"
[[ -n "$host" ]] || zr_die 1 "no primary given: set DB_PRIMARY_HOST in .env or pass --host."
[[ "$port" =~ ^[0-9]+$ ]] || zr_die 1 "port '$port' is invalid: use a port number."
target="$host:$port"

read_only="$(zr_remote_read_only "$target")" \
    || zr_die 2 "cannot connect to $target as root. Check DB_BIND_ADDRESS and the firewall on the new primary, and that MYSQL_ROOT_PASSWORD is the same on both nodes."
[[ "$read_only" == 0 ]] \
    || zr_die 1 "$target is read-only: it is not a primary. Promote it first with ./scripts/ha/promote.sh on that node."
server_id="$(echo 'SELECT @@server_id;' | zr_sql "$target" -N)" \
    || zr_die 2 "cannot query $target."

status="$(zr_slave_status)" || zr_die 2 "cannot query MariaDB in container '$ZR_CONTAINER'."
current="$(zr_field Master_Host "$status")"
[[ -n "$current" ]] \
    || zr_die 1 "replication is not configured on this node: seed it with ./scripts/ha/join-replica.sh instead."

if [[ "$current" == "$host" && "$(zr_field Master_Port "$status")" == "$port" \
    && "$(zr_field Master_Server_Id "$status")" == "$server_id" ]] && zr_is_replicating "$status"; then
    echo "Already following $host."
    zr_print_replication "$status"
    exit 0
fi

echo "Repointing replication from $current to $target..."
{
    echo "STOP SLAVE;"
    zr_change_master_sql "$host" "$port"
    echo "START SLAVE;"
} | zr_sql local || zr_die 1 "could not change the primary in container '$ZR_CONTAINER'."

if zr_wait_replicating; then
    echo "Replica $ZR_NODE_NAME now follows $host."
    if [[ "$host" != "${ZR_PRIMARY_HOST:-}" ]]; then
        echo "Update DB_PRIMARY_HOST in .env to $host and run ./scripts/start.sh, so the write queue follows too."
    fi
    exit 0
fi
zr_print_replication "$ZR_LAST_STATUS"
if [[ "$(zr_field Last_IO_Error "$ZR_LAST_STATUS")" == *1236* ]]; then
    zr_die 1 "this replica has changes the new primary does not have (it was ahead of the promoted node). Copy the data again with ./scripts/ha/join-replica.sh --reseed."
fi
zr_die 1 "replication did not start within ${ZR_WAIT_SECONDS} s; see the errors above."
