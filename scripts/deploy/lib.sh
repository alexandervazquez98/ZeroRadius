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

# Compose files check (#384). A command using other compose files than the
# running stack was started with recreates its services with a different
# configuration.

# Every container of the stack (container_name in docker-compose*.yml).
STACK_CONTAINERS=(radius-db radius-backend radius-frontend radius-server radius-syslog
    radius-backup radius-oxidized radius-ansible radius-mysqld-exporter radius-radius-exporter)

# compose_abs PATH: absolute, with the physical path of its directory.
compose_abs() {
    local path="$1" dir
    [[ "$path" == /* ]] || path="$PWD/$path"
    dir="$(cd "${path%/*}/" 2>/dev/null && pwd -P)" || dir="${path%/*}"
    printf '%s/%s' "${dir%/}" "${path##*/}"
}

# compose_list FILE...: the files as the running-stack label lists them
# (comma-separated, in order), relative to the checkout when inside it.
compose_list() {
    local file out="" root
    root="$(pwd -P)"
    for file in "$@"; do
        file="$(compose_abs "$file")"
        out+="${out:+,}${file#"$root"/}"
    done
    printf '%s' "$out"
}

# compose_probe CMD...: runs a wrapper such as "bash scripts/start.sh" with
# `docker` replaced by a function that only prints its arguments.
compose_probe() (
    # shellcheck disable=SC2329  # called by the wrapper
    docker() { printf 'zr-arg:%s\n' "$@"; }
    export -f docker
    "$@" </dev/null 2>/dev/null | sed -n 's/^zr-arg://p'
)

# read_compose_command: from the command in DC, sets COMPOSE_FILES (the files
# it uses, in order), COMPOSE_BEFORE (the words up to "compose") and
# COMPOSE_OPTIONS (its other options). Fails when they cannot be told.
read_compose_command() {
    local i start=0 word args=()
    COMPOSE_FILES=()
    COMPOSE_OPTIONS=()
    COMPOSE_BEFORE=(docker compose)
    for ((i = 0; i < ${#DC[@]}; i++)); do
        case "${DC[i]}" in
            compose | docker-compose | */docker-compose)
                start=$((i + 1))
                break
                ;;
        esac
    done
    if ((start > 0)); then
        COMPOSE_BEFORE=("${DC[@]:0:start}")
        ((start == ${#DC[@]})) || args=("${DC[@]:start}")
    else
        while IFS= read -r word; do
            args+=("$word")
        done < <(compose_probe "${DC[@]}")
        [[ "${args[0]:-}" == compose ]] || return 1
        args=("${args[@]:1}")
    fi
    for ((i = 0; i < ${#args[@]}; i++)); do
        word="${args[i]}"
        case "$word" in
            -f | --file) i=$((i + 1)); COMPOSE_FILES+=("${args[i]:-}") ;;
            --file=*) COMPOSE_FILES+=("${word#*=}") ;;
            *) COMPOSE_OPTIONS+=("$word") ;;
        esac
    done
    ((${#COMPOSE_FILES[@]} == 0)) || return 0
    # No -f: COMPOSE_FILE (environment or .env), else compose's default files.
    word="${COMPOSE_FILE:-$(env_value COMPOSE_FILE "")}"
    if [[ -n "$word" ]]; then
        IFS="${COMPOSE_PATH_SEPARATOR:-:}" read -ra COMPOSE_FILES <<<"$word"
        return 0
    fi
    for word in compose.yaml compose.yml docker-compose.yaml docker-compose.yml; do
        [[ -f "$word" ]] && COMPOSE_FILES=("$word") && break
    done
    ((${#COMPOSE_FILES[@]} > 0)) || return 1
    for word in compose.override.yml compose.override.yaml docker-compose.override.yml docker-compose.override.yaml; do
        [[ -f "$word" ]] && COMPOSE_FILES+=("$word") && break
    done
    return 0
}

# compose_files_check SETTING: compares the compose files of the command in DC
# (set by the SETTING environment variable) with the label of every running
# container of the stack. Returns 1, printing both lists and the value to use,
# when they differ, unless DEPLOY_ALLOW_COMPOSE_CHANGE=1. Containers can hold
# different lists, because compose recreates only what changed: then a command
# set on purpose in SETTING that matches one of them continues with a warning. Without a running
# container or a label it only warns. Runs in the checkout.
compose_files_check() {
    local setting="$1" c out label file list i running=0 chosen="" differs=no matches=no accepted=no verdict
    local lists=() owners=() files=()
    for c in "${STACK_CONTAINERS[@]}"; do
        out="$(t docker inspect -f '{{.State.Status}}|{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$c" 2>/dev/null)" || continue
        case "${out%%|*}" in
            running | restarting | paused) running=$((running + 1)) ;;
            *) continue ;;
        esac
        label=""
        [[ "$out" != *"|"* ]] || label="${out#*|}"
        [[ -n "$label" ]] || continue
        IFS=, read -ra files <<<"$label"
        list="$(compose_list "${files[@]}")"
        for ((i = 0; i < ${#lists[@]}; i++)); do
            [[ "${lists[i]}" != "$list" ]] || break
        done
        lists[i]="$list"
        owners[i]="${owners[i]:+${owners[i]} }$c"
    done
    if ((running == 0)); then
        echo "WARNING: no running container of this stack: the compose files cannot be compared; continuing"
        return 0
    fi
    if ((${#lists[@]} == 0)); then
        echo "WARNING: the running containers have no com.docker.compose.project.config_files label: the compose files cannot be compared; continuing"
        return 0
    fi

    if read_compose_command; then
        chosen="$(compose_list "${COMPOSE_FILES[@]}")"
    fi
    for list in "${lists[@]}"; do
        if [[ "$list" == "$chosen" ]]; then matches=yes; else differs=yes; fi
    done
    [[ "$differs" == yes ]] || return 0
    if [[ "${DEPLOY_ALLOW_COMPOSE_CHANGE:-}" == 1 ]]; then
        verdict="WARNING: the compose files differ from those of the running stack."
    elif [[ "$matches" == yes && -n "${!setting:-}" ]]; then
        accepted=yes
        verdict="WARNING: some running containers were started with other compose files; they are recreated with those of $setting if their configuration changes."
    else
        verdict="ERROR: the compose files differ from those of the running stack."
    fi

    {
        echo "$verdict"
        echo "  running stack:"
        for ((i = 0; i < ${#lists[@]}; i++)); do
            echo "    ${owners[i]}: ${lists[i]}"
        done
        echo "  chosen command (${DC[*]}):"
        echo "    ${chosen:-cannot tell which compose files it uses}"
        [[ "$accepted" == no ]] || return 0
        echo "  To keep the running configuration, use the command of the list your server should have:"
        for list in "${lists[@]}"; do
            IFS=, read -ra files <<<"$list"
            out="${COMPOSE_BEFORE[*]:-docker compose}"
            for file in "${files[@]}"; do
                out+=" -f $file"
            done
            [[ ${#COMPOSE_OPTIONS[@]} -eq 0 ]] || out+=" ${COMPOSE_OPTIONS[*]}"
            if [[ "$list" == *[[:space:]\"\$\`\\]* ]]; then
                echo "    (a file path has spaces or shell characters, which $setting cannot hold: $list)"
            else
                echo "    $setting=\"$out\""
            fi
        done
        echo "  To change the compose files on purpose: DEPLOY_ALLOW_COMPOSE_CHANGE=1"
    } >&2
    if [[ "${DEPLOY_ALLOW_COMPOSE_CHANGE:-}" == 1 ]]; then
        echo "DEPLOY_ALLOW_COMPOSE_CHANGE=1: continuing with other compose files"
        return 0
    fi
    return 1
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
