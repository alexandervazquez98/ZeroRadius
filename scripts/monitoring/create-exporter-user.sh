#!/usr/bin/env bash
#
# ZeroRadius monitoring — create the read-only account of mysqld_exporter (#159)
#
# Run once on the PRIMARY, from the ZeroRadius directory, with the stack up and
# METRICS_DB_PASSWORD (and optionally METRICS_DB_USER, default zr_metrics) in
# .env. The account replicates to every replica, whose exporters then use it.
# It gets only what mysqld_exporter's default collectors need:
#   PROCESS, REPLICATION CLIENT, SLAVE MONITOR on *.*   (SHOW SLAVE STATUS)
#   SELECT on performance_schema.*
# and a limit of 3 simultaneous connections. Running it again updates the
# password and grants and changes nothing else.
#
# Usage:
#   ./scripts/monitoring/create-exporter-user.sh [container]   # default: radius-db
#
# The database container must have been started with METRICS_DB_PASSWORD in
# its environment: after editing .env, run ./scripts/start.sh again.
#
# Exit codes: 0 account ready, 1 refused or failed, 2 MariaDB unreachable.

set -uo pipefail

# shellcheck source=scripts/ha/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/../ha/lib.sh"

for arg in "$@"; do
    case "$arg" in
        -h|--help) zr_usage; exit 0 ;;
        -*) zr_die 1 "unknown option '$arg' (see --help)." ;;
        *) ZR_CONTAINER="$arg" ;;
    esac
done

zr_load_env
[[ "$ZR_NODE_ROLE" != replica ]] \
    || zr_die 1 "this node is NODE_ROLE=replica: it replicates the account from the primary. Run create-exporter-user.sh on the primary."

# Single quotes: expanded by the container's shell, not this one.
# shellcheck disable=SC2016
inner='printf '\''METRICS_DB_USER=%s\nMETRICS_DB_PASSWORD=%s\n'\'' "${METRICS_DB_USER:-zr_metrics}" "${METRICS_DB_PASSWORD:-}"'
raw="$(docker exec "$ZR_CONTAINER" sh -c "$inner" 2>/dev/null)" \
    || zr_die 2 "cannot reach the database container '$ZR_CONTAINER' (is the stack running?)."
metrics_user="" metrics_password=""
while IFS= read -r line; do
    case "$line" in
        METRICS_DB_USER=*) metrics_user="${line#*=}" ;;
        METRICS_DB_PASSWORD=*) metrics_password="${line#*=}" ;;
    esac
done <<<"$raw"

[[ -n "$metrics_password" ]] \
    || zr_die 1 "METRICS_DB_PASSWORD is empty: set it in .env and run ./scripts/start.sh again so the database container sees it."
[[ -n "$metrics_user" ]] || metrics_user=zr_metrics

user="$(zr_quote "$metrics_user")"
pass="$(zr_quote "$metrics_password")"
zr_sql local <<SQL || zr_die 2 "cannot configure the account in '$ZR_CONTAINER'."
CREATE USER IF NOT EXISTS '$user'@'%' IDENTIFIED BY '$pass' WITH MAX_USER_CONNECTIONS 3;
ALTER USER '$user'@'%' IDENTIFIED BY '$pass' WITH MAX_USER_CONNECTIONS 3;
GRANT PROCESS, REPLICATION CLIENT, SLAVE MONITOR ON *.* TO '$user'@'%';
GRANT SELECT ON performance_schema.* TO '$user'@'%';
SQL

echo "Monitoring account '$metrics_user' is ready (read-only). Start the exporters with COMPOSE_PROFILES=metrics."
