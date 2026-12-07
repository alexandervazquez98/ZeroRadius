# shellcheck shell=bash
# shellcheck disable=SC2016,SC2034  # container-side strings; vars read by callers
#
# ZeroRadius HA — helpers shared by the replica scripts (#155). Sourced only.
#
# Every database call is a `docker exec` into this node's MariaDB container.
# Passwords are read inside the container from its environment (the node's
# .env) or sent on stdin as SQL; they never appear on a command line.

ZR_CONTAINER="${ZR_CONTAINER:-radius-db}"
ZR_WAIT_SECONDS="${ZR_WAIT_SECONDS:-60}"
ZR_POLL_INTERVAL="${ZR_POLL_INTERVAL:-2}"
# Seconds a replica waits before reconnecting to its primary (MariaDB: 60).
ZR_CONNECT_RETRY=10
ZR_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ZR_ENV_FILE="${ZR_ENV_FILE:-$ZR_ROOT/.env}"
# In the database volume: a promoted replica whose containers were not
# recreated yet still starts writable (database/node-role.sh, #180).
ZR_PROMOTED_MARKER=/var/lib/mysql/zr-promoted-primary

zr_die() {
    local code="$1"
    shift
    echo "ERROR: $*" >&2
    exit "$code"
}

# Loads this node's settings as the running database container sees them:
# ZR_NODE_ROLE, ZR_NODE_NAME, ZR_PRIMARY_HOST, ZR_PRIMARY_PORT, ZR_DATABASE,
# ZR_REPL_USER, ZR_REPL_PASSWORD.
zr_load_env() {
    local inner raw line
    # Single quotes: expanded by the container's shell, not this one.
    inner='printf '\''NODE_ROLE=%s\nNODE_NAME=%s\nDB_PRIMARY_HOST=%s\nDB_PRIMARY_PORT=%s\nMYSQL_DATABASE=%s\nDB_REPLICATION_USER=%s\nDB_REPLICATION_PASSWORD=%s\n'\'' "${NODE_ROLE:-primary}" "${NODE_NAME:-node-1}" "${DB_PRIMARY_HOST:-}" "${DB_PRIMARY_PORT:-}" "${MYSQL_DATABASE:-}" "${DB_REPLICATION_USER:-}" "${DB_REPLICATION_PASSWORD:-}"'
    raw="$(docker exec "$ZR_CONTAINER" sh -c "$inner" 2>/dev/null)" \
        || zr_die 2 "cannot reach the database container '$ZR_CONTAINER' (is the stack running?)."
    while IFS= read -r line; do
        case "$line" in
            NODE_ROLE=*) ZR_NODE_ROLE="${line#*=}" ;;
            NODE_NAME=*) ZR_NODE_NAME="${line#*=}" ;;
            DB_PRIMARY_HOST=*) ZR_PRIMARY_HOST="${line#*=}" ;;
            DB_PRIMARY_PORT=*) ZR_PRIMARY_PORT="${line#*=}" ;;
            MYSQL_DATABASE=*) ZR_DATABASE="${line#*=}" ;;
            DB_REPLICATION_USER=*) ZR_REPL_USER="${line#*=}" ;;
            DB_REPLICATION_PASSWORD=*) ZR_REPL_PASSWORD="${line#*=}" ;;
        esac
    done <<<"$raw"
    ZR_NODE_ROLE="${ZR_NODE_ROLE:-primary}"
    ZR_PRIMARY_PORT="${ZR_PRIMARY_PORT:-3306}"
    ZR_REPL_USER="${ZR_REPL_USER:-zr_repl}"
    [[ "$ZR_PRIMARY_PORT" =~ ^[0-9]+$ ]] \
        || zr_die 1 "DB_PRIMARY_PORT='$ZR_PRIMARY_PORT' is invalid: use a port number."
}

# zr_sql TARGET [FLAGS]: runs the SQL on stdin as root.
#   TARGET  "local" (this node) or "HOST:PORT" (another node)
#   FLAGS   extra client flags, e.g. -N for bare values
zr_sql() {
    local target="$1" flags="${2:-}"
    if [[ "$target" == local ]]; then
        docker exec -i "$ZR_CONTAINER" \
            sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot '"$flags"
    else
        docker exec -i -e "ZR_HOST=${target%:*}" -e "ZR_PORT=${target##*:}" "$ZR_CONTAINER" \
            sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot -h"$ZR_HOST" -P"$ZR_PORT" --connect-timeout=5 '"$flags"
    fi
}

# SQL string literal body: doubles quotes and backslashes.
zr_quote() {
    printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e "s/'/''/g"
}

# zr_field NAME TEXT: value of the first "NAME: value" line, trimmed.
zr_field() {
    printf '%s\n' "$2" | sed -n -E "s/^[[:space:]]*$1: ?//p" | head -n 1 | sed -E 's/[[:space:]]+$//'
}

zr_slave_status() {
    echo 'SHOW SLAVE STATUS\G' | zr_sql local
}

# Prints read_only of HOST:PORT (0 or 1); exits 2 when it cannot connect.
zr_remote_read_only() {
    local value
    value="$(echo 'SELECT @@read_only;' | zr_sql "$1" -N 2>/dev/null)" || return 2
    [[ "$value" == 0 || "$value" == 1 ]] || return 2
    echo "$value"
}

# Creates or updates the replication account on TARGET ("local" or HOST:PORT).
zr_ensure_repl_user() {
    local user pass
    user="$(zr_quote "$ZR_REPL_USER")"
    pass="$(zr_quote "$ZR_REPL_PASSWORD")"
    zr_sql "$1" <<SQL
CREATE USER IF NOT EXISTS '$user'@'%' IDENTIFIED BY '$pass';
ALTER USER '$user'@'%' IDENTIFIED BY '$pass';
GRANT REPLICATION SLAVE ON *.* TO '$user'@'%';
SQL
}

# CHANGE MASTER statement to follow HOST on PORT by GTID.
zr_change_master_sql() {
    cat <<SQL
CHANGE MASTER TO MASTER_HOST='$(zr_quote "$1")', MASTER_PORT=$2, MASTER_USER='$(zr_quote "$ZR_REPL_USER")', MASTER_PASSWORD='$(zr_quote "$ZR_REPL_PASSWORD")', MASTER_USE_GTID=slave_pos, MASTER_CONNECT_RETRY=$ZR_CONNECT_RETRY;
SQL
}

# Prints the replication state from a SHOW SLAVE STATUS text.
zr_print_replication() {
    local status="$1" io_error sql_error
    echo "Primary: $(zr_field Master_Host "$status")"
    echo "IO thread: $(zr_field Slave_IO_Running "$status")"
    echo "SQL thread: $(zr_field Slave_SQL_Running "$status")"
    io_error="$(zr_field Last_IO_Error "$status")"
    sql_error="$(zr_field Last_SQL_Error "$status")"
    [[ -z "$io_error" ]] || echo "IO error: $io_error"
    [[ -z "$sql_error" ]] || echo "SQL error: $sql_error"
}

zr_is_replicating() {
    [[ "$(zr_field Slave_IO_Running "$1")" == Yes && "$(zr_field Slave_SQL_Running "$1")" == Yes ]]
}

# Waits up to ZR_WAIT_SECONDS for both replication threads to run.
# Leaves the last status in ZR_LAST_STATUS; returns 1 on timeout.
zr_wait_replicating() {
    local tries step=$ZR_POLL_INTERVAL
    [[ "$step" =~ ^[0-9]+$ ]] || step=2
    tries=$(( ZR_WAIT_SECONDS / (step > 0 ? step : 1) + 1 ))
    while (( tries-- > 0 )); do
        ZR_LAST_STATUS="$(zr_slave_status 2>/dev/null)" || ZR_LAST_STATUS=""
        zr_is_replicating "$ZR_LAST_STATUS" && return 0
        (( tries > 0 && step > 0 )) && sleep "$step"
    done
    return 1
}

# Prints the header comment of the calling script (its --help).
zr_usage() {
    awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"
}
