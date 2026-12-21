#!/usr/bin/env bash
# Helpers shared by deploy.sh (#250) and update-agent.sh (#252). Sourced, never
# run: each script reads this file in full at start, before it checks out
# another release, so a checkout replacing it during the run changes nothing.

log() { printf '==> %s\n' "$*"; }

refuse() {
    echo "ERROR: $*" >&2
    exit 2
}

finish() {
    local code="$1"
    shift
    echo "RESULT: $*"
    exit "$code"
}

# env_value KEY DEFAULT: last KEY=value of the node's .env, without CR,
# surrounding spaces or quotes (as scripts/start.sh reads it).
env_value() {
    local value=""
    [[ -f .env ]] && value="$(sed -n "s/^[[:space:]]*$1=//p" .env | tail -n 1 | tr -d '\r')"
    value="$(printf '%s' "$value" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\\1/")"
    printf '%s' "${value:-$2}"
}

# t CMD...: runs CMD with a time limit when coreutils timeout exists, so a
# hung docker call cannot stall the gate past its deadline.
t() {
    if command -v timeout >/dev/null 2>&1; then
        timeout "${DEPLOY_CALL_TIMEOUT:-30}" "$@"
    else
        "$@"
    fi
}

# bg CMD...: runs CMD in the background and waits for it, so a signal is
# handled at once instead of after a long build or start.
bg() {
    "$@" &
    CHILD=$!
    wait "$CHILD"
    local rc=$?
    CHILD=""
    return "$rc"
}

# image_base IMAGE: the name without its tag (a registry port is kept).
image_base() {
    local name="${1##*/}"
    if [[ "$name" == *:* ]]; then
        printf '%s' "${1%:*}"
    else
        printf '%s' "$1"
    fi
}

sql_quote() {
    printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e "s/'/''/g"
}

# replica_incompatible_reason TAG: prints the reason of the marker line
# `**Replica-incompatible:** <reason>` (#253) found in the `## [TAG]` section of
# CHANGELOG.md as committed at TAG, cut to 255 characters (the column size).
# Prints nothing when the file, the section or the marker is missing. Only the
# release's own section counts: it ends at the next `## [` heading.
replica_incompatible_reason() {
    local reason
    reason="$(git show "$1:CHANGELOG.md" 2>/dev/null | awk -v head="## [$1]" '
        index($0, head) == 1 { sec = 1; next }
        /^## \[/ { sec = 0 }
        sec && /^\*\*Replica-incompatible:\*\*[ \t]+[^ \t\r]/ {
            sub(/^\*\*Replica-incompatible:\*\*[ \t]+/, "")
            sub(/[ \t\r]+$/, "")
            print
            exit
        }')" || true
    reason="${reason:0:255}"
    # In a non-UTF-8 locale the cut counts bytes and can split a character,
    # which MariaDB would reject: drop an incomplete trailing sequence.
    if command -v iconv >/dev/null 2>&1; then
        reason="$(printf '%s' "$reason" | iconv -c -f UTF-8 -t UTF-8 2>/dev/null)" || true
    fi
    printf '%s' "$reason"
}

# db_query: runs the SQL on stdin in the node's database (password and
# database name are expanded inside the container, never on this command line).
db_query() {
    # shellcheck disable=SC2016
    t docker exec -i radius-db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot -N "$MYSQL_DATABASE"'
}

# db_query_labeled: like db_query but keeps column names, which vertical (\G)
# output needs: with -N MariaDB prints only the values, without "Name:" labels.
db_query_labeled() {
    # shellcheck disable=SC2016
    t docker exec -i radius-db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot "$MYSQL_DATABASE"'
}

# containers_check NAME...: prints the first container that is not running,
# or is unhealthy/starting, and returns 1; returns 0 when all are fine.
containers_check() {
    local c state status health
    for c in "$@"; do
        state="$(t docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$c" 2>/dev/null)"
        status="${state%% *}"
        health="${state#* }"
        if [[ "$status" != running ]]; then
            echo "containers: $c is ${status:-missing}"
            return 1
        fi
        if [[ "$health" == unhealthy || "$health" == starting ]]; then
            echo "containers: $c is $health"
            return 1
        fi
    done
    return 0
}

# status_server_check: 0 when radius-server answers Status-Server or the
# probe is disabled (no RADIUS_STATUS_SECRET).
status_server_check() {
    local out
    # shellcheck disable=SC2016
    out="$(t docker exec radius-server sh -c 'if [ -z "${RADIUS_STATUS_SECRET:-}" ]; then echo disabled; elif printf "Message-Authenticator = 0x00\n" | radclient -t 3 -r 1 "127.0.0.1:${RADIUS_STATUS_PORT:-18121}" status "$RADIUS_STATUS_SECRET" >/dev/null 2>&1; then echo ok; else echo failed; fi' 2>/dev/null)"
    [[ "$out" == ok || "$out" == disabled ]]
}

# heartbeat_version NODE SINCE: app_version of NODE's heartbeat sent at or
# after SINCE (UTC, this node's clock).
heartbeat_version() {
    printf "SELECT app_version FROM node_heartbeats WHERE node_name = '%s' AND sent_at >= '%s';\n" \
        "$(sql_quote "$1")" "$2" | db_query 2>/dev/null
}
