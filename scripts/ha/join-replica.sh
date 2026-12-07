#!/usr/bin/env bash
#
# ZeroRadius HA — join this node to the primary as a replica (#155)
#
# Run on the new replica node, with its stack up (./scripts/start.sh up -d) and
# NODE_ROLE=replica, DB_PRIMARY_HOST and DB_REPLICATION_PASSWORD in its .env.
# It:
#   1. creates (or updates) the replication user on the primary;
#   2. copies the database from the primary with mariadb-dump (one consistent
#      snapshot, with its GTID position), without writing this node's binlog;
#   3. starts GTID replication from that position.
#
# Usage:
#   ./scripts/ha/join-replica.sh [--reseed] [container]   # default: radius-db
#
#   --reseed  discard the data of a replica that is already configured and
#             copy it again from the primary
#
# Running it again on a replica that already replicates from DB_PRIMARY_HOST
# changes nothing. It refuses on a primary.
#
# Exit codes: 0 replicating, 1 refused or failed, 2 MariaDB unreachable.

set -uo pipefail

# shellcheck source=scripts/ha/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

reseed=0
for arg in "$@"; do
    case "$arg" in
        --reseed) reseed=1 ;;
        -h|--help) zr_usage; exit 0 ;;
        -*) zr_die 1 "unknown option '$arg' (see --help)." ;;
        *) ZR_CONTAINER="$arg" ;;
    esac
done

zr_load_env
[[ "$ZR_NODE_ROLE" == replica ]] \
    || zr_die 1 "this node is NODE_ROLE=$ZR_NODE_ROLE: join-replica.sh runs only on a replica. Set NODE_ROLE=replica in .env and run ./scripts/start.sh up -d first."
[[ -n "${ZR_PRIMARY_HOST:-}" ]] \
    || zr_die 1 "DB_PRIMARY_HOST is not set in .env: set it to the stable name of the primary."
[[ -n "${ZR_REPL_PASSWORD:-}" ]] \
    || zr_die 1 "DB_REPLICATION_PASSWORD is not set in .env: use the same value on every node."
[[ -n "${ZR_DATABASE:-}" ]] || zr_die 1 "MYSQL_DATABASE is not set in .env."

primary="$ZR_PRIMARY_HOST:$ZR_PRIMARY_PORT"

status="$(zr_slave_status)" || zr_die 2 "cannot query MariaDB in container '$ZR_CONTAINER'."
configured="$(zr_field Master_Host "$status")"
if [[ -n "$configured" && "$reseed" == 0 ]]; then
    if [[ "$configured" == "$ZR_PRIMARY_HOST" ]] && zr_is_replicating "$status"; then
        echo "Already replicating from $ZR_PRIMARY_HOST."
        zr_print_replication "$status"
        exit 0
    fi
    zr_print_replication "$status"
    zr_die 1 "replication is already configured on this node (primary $configured). To follow another primary use ./scripts/ha/repoint.sh; to discard this replica's data and copy it again run join-replica.sh --reseed."
fi

read_only="$(zr_remote_read_only "$primary")" \
    || zr_die 2 "cannot connect to the primary $primary as root. Check DB_BIND_ADDRESS and the firewall on the primary, and that MYSQL_ROOT_PASSWORD is the same on both nodes."
[[ "$read_only" == 0 ]] || zr_die 1 "$primary is read-only: it is not a primary."

echo "Creating the replication user '$ZR_REPL_USER' on $primary..."
zr_ensure_repl_user "$primary" || zr_die 1 "could not create the replication user on $primary."

# A node promoted earlier without recreating its containers may still be
# writable and carry the promotion marker (#180): it is a replica from now on.
docker exec "$ZR_CONTAINER" rm -f "$ZR_PROMOTED_MARKER" \
    || zr_die 2 "cannot remove the promotion marker in container '$ZR_CONTAINER'."
printf 'STOP SLAVE;\nRESET SLAVE ALL;\nSET GLOBAL read_only=ON;\n' | zr_sql local \
    || zr_die 2 "cannot reset replication in container '$ZR_CONTAINER'."

# Runs in the container: dump from the primary piped into the local server.
# The dump header carries the snapshot's GTID position in a comment
# (--master-data=2 --gtid); awk keeps that line while passing everything on.
read -r -d '' SEED <<'EOF'
set -o pipefail
export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"
gtid_file=/tmp/zr-join-gtid
rm -f "$gtid_file"
{
    echo "SET SESSION sql_log_bin=0;"
    mariadb-dump -uroot -h"$ZR_HOST" -P"$ZR_PORT" --single-transaction \
        --master-data=2 --gtid --routines --triggers --databases "$ZR_DB"
} | awk -v out="$gtid_file" '!found && /gtid_slave_pos/ { print > out; found = 1 } { print }' \
  | mariadb -uroot || exit 1
[ -s "$gtid_file" ] || { echo "no GTID position in the dump" >&2; exit 1; }
sed -n "s/.*gtid_slave_pos='\([^']*\)'.*/\1/p" "$gtid_file"
rm -f "$gtid_file"
EOF

echo "Copying database '$ZR_DATABASE' from $primary (this can take a while)..."
gtid="$(docker exec -e "ZR_HOST=$ZR_PRIMARY_HOST" -e "ZR_PORT=$ZR_PRIMARY_PORT" \
    -e "ZR_DB=$ZR_DATABASE" "$ZR_CONTAINER" bash -c "$SEED")" \
    || zr_die 1 "seeding from the primary failed; replication was not started. Fix the error above and run join-replica.sh --reseed."
gtid="$(printf '%s' "$gtid" | tr -d '[:space:]')"
[[ "$gtid" =~ ^([0-9]+-[0-9]+-[0-9]+(,[0-9]+-[0-9]+-[0-9]+)*)?$ ]] \
    || zr_die 1 "unexpected GTID position '$gtid' in the dump; replication was not started."

{
    echo "RESET MASTER;"
    echo "SET GLOBAL gtid_slave_pos='$gtid';"
    zr_change_master_sql "$ZR_PRIMARY_HOST" "$ZR_PRIMARY_PORT"
    echo "START SLAVE;"
} | zr_sql local || zr_die 1 "could not start replication in container '$ZR_CONTAINER'."

if zr_wait_replicating; then
    echo "Replica joined: replicating from $ZR_PRIMARY_HOST (GTID start ${gtid:-empty})."
    echo "Check it any time with ./scripts/ha/replication-status.sh"
    exit 0
fi
zr_print_replication "$ZR_LAST_STATUS"
zr_die 1 "replication did not start within ${ZR_WAIT_SECONDS} s; see the errors above, then run join-replica.sh --reseed."
