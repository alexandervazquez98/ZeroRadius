#!/usr/bin/env bash
#
# ZeroRadius HA — promote this replica to primary (#155)
#
# Run on the replica that becomes the primary, after the old primary has
# failed or been stopped (see docs/ha-runbook.md). It:
#   1. refuses while the current primary still answers and accepts writes
#      (two writable primaries would diverge), unless --force;
#   2. applies every change this replica already received from the primary;
#   3. stops replication and makes the database writable;
#   4. makes sure the replication user exists, for the other replicas;
#   5. sets NODE_ROLE=primary in .env (backup in .env.bak-<time>) and comments
#      out DB_PRIMARY_HOST/DB_PRIMARY_PORT, so this node writes locally;
#   6. leaves a marker in the database volume so the running database stays
#      writable if it restarts before its containers are recreated (#180).
# Then run ./scripts/start.sh up -d --no-recreate: it starts the panel,
# backend and backups and leaves FreeRADIUS, syslog and the database running,
# so the site keeps authenticating. Recreate them later with
# ./scripts/start.sh up -d, when the site's NAS have another server again.
#
# Usage:
#   ./scripts/ha/promote.sh [--force] [container]   # default: radius-db
#
# Running it again after a promotion only finishes what is missing (the
# replication user and the .env change).
#
# Exit codes: 0 promoted (or already primary), 1 refused or failed,
#             2 MariaDB unreachable.

set -uo pipefail

# shellcheck source=scripts/ha/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

force=0
for arg in "$@"; do
    case "$arg" in
        --force) force=1 ;;
        -h|--help) zr_usage; exit 0 ;;
        -*) zr_die 1 "unknown option '$arg' (see --help)." ;;
        *) ZR_CONTAINER="$arg" ;;
    esac
done

# Sets NODE_ROLE=primary and comments out DB_PRIMARY_* in .env, once.
promote_env() {
    if grep -qx 'NODE_ROLE=primary' "$ZR_ENV_FILE" \
        && ! grep -Eq '^(NODE_ROLE=[^p]|DB_PRIMARY_(HOST|PORT)=)' "$ZR_ENV_FILE"; then
        return 0
    fi
    local backup tmp
    backup="$ZR_ENV_FILE.bak-$(date +%Y%m%d%H%M%S)"
    cp -p "$ZR_ENV_FILE" "$backup" || zr_die 1 "cannot back up $ZR_ENV_FILE."
    tmp="$(awk '
        /^NODE_ROLE=/ { if (!done) print "NODE_ROLE=primary"; done = 1; next }
        /^DB_PRIMARY_(HOST|PORT)=/ { print "# " $0 "  # commented out by promote.sh"; next }
        { print }
        END { if (!done) print "NODE_ROLE=primary" }
    ' "$ZR_ENV_FILE")" || zr_die 1 "cannot read $ZR_ENV_FILE."
    # Rewrite in place to keep the file's owner and mode.
    printf '%s\n' "$tmp" > "$ZR_ENV_FILE" || zr_die 1 "cannot write $ZR_ENV_FILE."
    echo "Updated $ZR_ENV_FILE (backup: $backup)."
}

# The running containers still say NODE_ROLE=replica; the marker keeps the
# database writable across a restart until they are recreated.
mark_promoted() {
    docker exec "$ZR_CONTAINER" touch "$ZR_PROMOTED_MARKER" >/dev/null 2>&1 && return 0
    echo "WARNING: could not write $ZR_PROMOTED_MARKER in '$ZR_CONTAINER': if the database restarts before its containers are recreated it comes back read-only. Run ./scripts/start.sh up -d soon (FreeRADIUS restarts for about a minute)." >&2
}

next_steps() {
    cat <<EOF
Next steps (docs/ha-runbook.md):
  1. Start the panel, backend and backups without restarting FreeRADIUS,
     syslog or the database (the site keeps authenticating):
     ./scripts/start.sh up -d --no-recreate
  2. Point the stable primary name (DB_PRIMARY_HOST of the replicas) to this node.
  3. On every other replica: ./scripts/ha/repoint.sh
  4. Later, once the site's NAS have another RADIUS server again: set
     DB_BIND_ADDRESS (and DB_LOCAL_HOST to the same address) in .env so
     replicas can reach this node, then recreate the containers with the
     primary role: ./scripts/start.sh up -d
EOF
}

zr_load_env

local_read_only() {
    echo 'SELECT @@read_only;' | zr_sql local -N
}

if [[ "$ZR_NODE_ROLE" == primary ]]; then
    read_only="$(local_read_only)" || zr_die 2 "cannot query MariaDB in container '$ZR_CONTAINER'."
    status="$(zr_slave_status)" || zr_die 2 "cannot query MariaDB in container '$ZR_CONTAINER'."
    if [[ "$read_only" == 0 && -z "$(zr_field Master_Host "$status")" ]]; then
        echo "This node ($ZR_NODE_NAME) is already the primary."
        exit 0
    fi
    zr_die 1 "this node is NODE_ROLE=primary but is read-only or replicating; check it with ./scripts/ha/replication-status.sh."
fi
[[ "$ZR_NODE_ROLE" == replica ]] || zr_die 1 "NODE_ROLE='$ZR_NODE_ROLE' is invalid."

[[ -n "${ZR_REPL_PASSWORD:-}" ]] \
    || zr_die 1 "DB_REPLICATION_PASSWORD is not set in .env: use the same value on every node."
[[ -f "$ZR_ENV_FILE" && -w "$ZR_ENV_FILE" ]] \
    || zr_die 1 "$ZR_ENV_FILE is missing or not writable: run promote.sh from the ZeroRadius directory of this node."

read_only="$(local_read_only)" || zr_die 2 "cannot query MariaDB in container '$ZR_CONTAINER'."
status="$(zr_slave_status)" || zr_die 2 "cannot query MariaDB in container '$ZR_CONTAINER'."
master="$(zr_field Master_Host "$status")"

if [[ -z "$master" ]]; then
    if [[ "$read_only" == 0 ]]; then
        echo "This node ($ZR_NODE_NAME) was already promoted; finishing the remaining steps."
        # A first run may have stopped between read_only=OFF and this step.
        zr_ensure_repl_user local || zr_die 1 "could not create the replication user on this node."
        mark_promoted
        promote_env
        next_steps
        exit 0
    fi
    [[ "$force" == 1 ]] \
        || zr_die 1 "replication is not configured on this node, so its data may be missing or stale; nothing to promote. A new node joins with join-replica.sh. Use --force to promote it anyway."
else
    master_port="$(zr_field Master_Port "$status")"
    old="$master:${master_port:-3306}"
    if old_read_only="$(zr_remote_read_only "$old")" && [[ "$old_read_only" == 0 ]]; then
        [[ "$force" == 1 ]] \
            || zr_die 1 "the primary $old still answers and accepts writes. Stop it first (docker compose stop on that node) or make sure it cannot come back as primary, then run promote.sh again; use --force only if you are certain."
        echo "WARNING: $old still accepts writes; promoting anyway (--force)." >&2
    fi

    echo "Applying the changes already received from $master..."
    echo 'STOP SLAVE IO_THREAD;' | zr_sql local || zr_die 2 "cannot stop replication in container '$ZR_CONTAINER'."
    # Read the received position after the IO thread stopped: anything that
    # arrived before the stop must be applied too.
    status="$(zr_slave_status)" || zr_die 2 "cannot query MariaDB in container '$ZR_CONTAINER'."
    received="$(zr_field Gtid_IO_Pos "$status")"
    if [[ -n "$received" ]]; then
        waited="$(echo "SELECT MASTER_GTID_WAIT('$(zr_quote "$received")', $ZR_WAIT_SECONDS);" | zr_sql local -N)" \
            || zr_die 2 "cannot query MariaDB in container '$ZR_CONTAINER'."
        if [[ "$waited" != 0 ]]; then
            zr_print_replication "$(zr_slave_status)"
            [[ "$force" == 1 ]] \
                || zr_die 1 "changes received from the primary (up to GTID $received) were not applied within ${ZR_WAIT_SECONDS} s; fix the SQL error above, or use --force to promote without them."
            echo "WARNING: promoting without every received change (--force)." >&2
        fi
    fi
fi

echo "Promoting $ZR_NODE_NAME..."
printf 'STOP SLAVE;\nRESET SLAVE ALL;\nSET GLOBAL read_only=OFF;\n' | zr_sql local \
    || zr_die 1 "could not make this node writable."
zr_ensure_repl_user local || zr_die 1 "could not create the replication user on this node."
mark_promoted
promote_env
echo "Promoted $ZR_NODE_NAME to primary."
next_steps
