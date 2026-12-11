# Database topology of this RADIUS node (HA epic, #154). Sourced by
# docker-entrypoint.sh; POSIX sh.
#
#   NODE_ROLE        primary (default) | replica
#   DB_LOCAL_HOST    database this node reads from (default: DB_HOST)
#   DB_PRIMARY_HOST  database that receives writes (default on a primary:
#                    DB_LOCAL_HOST; required on a replica). Use a stable name,
#                    not an IP, so a promotion only moves the name.
#   DB_PRIMARY_PORT  port of DB_PRIMARY_HOST (default: DB_PORT)
#
# Reads (authorize, NAS lookups) go to the local database through the `sql`
# module. Writes leave only through the store-and-forward queue
# (sites/buffered-sql), which uses `sql_primary`.

zr_db_fail() {
    echo "ERROR: $1" >&2
    return 1
}

zr_db_valid_host() {
    printf '%s' "$2" | grep -Eq '^[A-Za-z0-9._:-]{1,253}$' \
        || zr_db_fail "$1='$2' is invalid: use a host name or IP address."
}

zr_db_valid_port() {
    case "$2" in
        ''|*[!0-9]*) zr_db_fail "$1='$2' is invalid: use a port number (1-65535)." ;;
        *) [ "$2" -ge 1 ] && [ "$2" -le 65535 ] \
            || zr_db_fail "$1='$2' is invalid: use a port number (1-65535)." ;;
    esac
}

zr_resolve_db_role() {
    NODE_ROLE="${NODE_ROLE:-primary}"
    case "$NODE_ROLE" in
        primary|replica) ;;
        *) zr_db_fail "NODE_ROLE='$NODE_ROLE' is invalid: use 'primary' or 'replica'."; return 1 ;;
    esac

    DB_HOST="${DB_HOST:-db}"
    DB_PORT="${DB_PORT:-3306}"
    DB_LOCAL_HOST="${DB_LOCAL_HOST:-$DB_HOST}"
    if [ -z "${DB_PRIMARY_HOST:-}" ]; then
        if [ "$NODE_ROLE" = replica ]; then
            zr_db_fail "DB_PRIMARY_HOST is required when NODE_ROLE=replica."
            return 1
        fi
        DB_PRIMARY_HOST="$DB_LOCAL_HOST"
    fi
    DB_PRIMARY_PORT="${DB_PRIMARY_PORT:-$DB_PORT}"

    zr_db_valid_host DB_LOCAL_HOST "$DB_LOCAL_HOST" || return 1
    zr_db_valid_host DB_PRIMARY_HOST "$DB_PRIMARY_HOST" || return 1
    zr_db_valid_port DB_PORT "$DB_PORT" || return 1
    zr_db_valid_port DB_PRIMARY_PORT "$DB_PRIMARY_PORT" || return 1

    # The sql module reads $ENV{DB_HOST}: point it at the local database.
    DB_HOST="$DB_LOCAL_HOST"
    export NODE_ROLE DB_HOST DB_PORT DB_LOCAL_HOST DB_PRIMARY_HOST DB_PRIMARY_PORT
}

# zr_write_sql_primary SRC DEST: the `sql` module as instance `sql_primary`,
# connected to the primary. Its pool starts empty and opens connections on
# demand, so FreeRADIUS starts while the primary is unreachable; the queue
# keeps records until a write succeeds.
zr_write_sql_primary() {
    sed -e 's/^sql {/sql sql_primary {/' \
        -e 's/\$ENV{DB_HOST}/$ENV{DB_PRIMARY_HOST}/' \
        -e 's/\$ENV{DB_PORT}/$ENV{DB_PRIMARY_PORT}/' \
        -e 's/^\([[:space:]]*\)start = [0-9]*$/\1start = 0/' \
        -e 's/^\([[:space:]]*\)min = [0-9]*$/\1min = 0/' \
        "$1" > "$2"
}
