#!/usr/bin/env bash
# ZeroRadius primary deploy runner (#250, staged CD epic #204).
#
#   scripts/deploy/deploy.sh [--dry-run] [--yes] vX.Y.Z
#
# Applies a release tag on the PRIMARY node, run by the operator from the
# checkout (~/zeroradius). Replicas are updated by their own update agent.
#
#   1. Checks: primary node, clean worktree, tag exists, newer than the
#      running version, no other deploy running.
#   2. Database dump when the release adds a migration (syslog_events left
#      out unless DEPLOY_BACKUP_SYSLOG=yes).
#   3. Tags the running images as rollback-v<running version>.
#   4. Checks out the tag, builds, starts the backend first when there is a
#      migration, then the rest (compose recreates only what changed).
#   5. Health gate, until DEPLOY_HEALTH_TIMEOUT: containers running and not
#      unhealthy, backend /health ok and reporting the tag's version (the
#      running process, not the bind-mounted files), Alembic at the release
#      head, Status-Server answers (unless disabled), and a heartbeat from
#      this node carrying the new version sent after the deploy started.
#      Once it passes, the deploy is recorded in the `deployments` table
#      (tag, commit SHA), which the replica update orders read (#251); a
#      failed write only prints a warning.
#   6. On a failed gate: with a migration, `alembic downgrade` to the revision
#      the database had before (run by the new backend); then the rollback
#      images go back to :latest, the previous checkout is restored and the
#      stack is started without building. The dump is never restored
#      automatically: a failed downgrade stops and prints its path.
#      Ctrl-C, SIGTERM or SIGHUP (a dropped SSH session) after the images were
#      tagged also rolls back; run it under tmux or nohup all the same.
#
# The last line of the output is the result:
#   RESULT: deployed vX (was vY)        exit 0
#   RESULT: rolled_back to vY: <why>    exit 3
#   RESULT: failed: <why>               exit 1  (read the lines above it)
# A refused run (bad argument or failed check) changes nothing and exits 2.
#
# Settings (environment):
#   DEPLOY_COMPOSE         compose command of this server, as the stack was
#                          started (default "bash scripts/start.sh"); e.g.
#                          "docker compose -f docker-compose.yml -f docker-compose.linux.yml"
#   DEPLOY_HEALTH_TIMEOUT  seconds the health gate waits (default 300). It must
#                          be at least HEARTBEAT_INTERVAL (.env, default 60)
#                          + DEPLOY_HEARTBEAT_MARGIN (default 60), or the
#                          gate could never see a heartbeat: refused.
#   DEPLOY_POLL_INTERVAL   seconds between gate checks (default 5)
#   DEPLOY_BACKUP_DIR      where the dump goes (default ~/zr-deploy-backups)
#   DEPLOY_BACKUP_SYSLOG   yes = include syslog_events in the dump (slow on
#                          a large table)
#   DEPLOY_ROOT            checkout to deploy (default: this script's repo)
#
# Everything runs inside functions, so the checkout replacing this file
# during the run does not change the code bash executes.

set -uo pipefail

CONTAINERS=(radius-backend radius-frontend radius-server radius-syslog)
GATE_CONTAINERS=(radius-db "${CONTAINERS[@]}")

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

usage() {
    echo "usage: scripts/deploy/deploy.sh [--dry-run] [--yes] vX.Y.Z" >&2
    exit 2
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

# shellcheck disable=SC2329  # called by the INT/TERM/HUP traps
on_signal() {
    trap '' INT TERM HUP
    if [[ -n "${CHILD:-}" ]]; then
        kill "$CHILD" 2>/dev/null
        wait "$CHILD" 2>/dev/null
        CHILD=""
    fi
    if [[ "${CHANGED:-no}" == yes ]]; then
        rollback "interrupted (SIG$1)"
    fi
    [[ "${DUMP_DONE:-no}" == no && -n "${DUMP_FILE:-}" ]] && rm -f "$DUMP_FILE"
    finish 1 "failed: interrupted (SIG$1); v${CURRENT:-?} is still running"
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

restore_latest() {
    local img
    for img in "${IMAGES[@]}"; do
        docker tag "$img:rollback-v$CURRENT" "$img:latest" || return 1
    done
}

sql_quote() {
    printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e "s/'/''/g"
}

# Prints "<status> <version>" from the running backend's /health.
backend_health() {
    t docker exec radius-backend python -c 'import json, urllib.request; h = json.load(urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=5)); print(h.get("status"), h.get("version"))' 2>/dev/null
}

# Version of the running backend, before the deploy. Releases before #250
# return no version in /health: then main.py, bind-mounted from the checkout,
# which is still the running code at this point.
running_version() {
    local out
    out="$(backend_health)"
    out="${out#* }"
    if [[ -z "$out" || "$out" == None ]]; then
        out="$(t docker exec radius-backend sed -n 's/^    version="\([0-9.]*\)",$/\1/p' /app/app/main.py 2>/dev/null | head -n 1)"
    fi
    printf '%s' "$out"
}

alembic_rev() {
    t docker exec radius-backend python -m scripts.alembic "$1" 2>/dev/null | awk 'NF { print $1; exit }'
}

dump_database() {
    # shellcheck disable=SC2016  # expanded by the container's shell
    local file="$1" ignore='--ignore-table="$MYSQL_DATABASE".syslog_events'
    [[ "${DEPLOY_BACKUP_SYSLOG:-}" == yes ]] && ignore=""
    (umask 077 && mkdir -p "$(dirname "$file")") || return 1
    # Single quotes: the password and database name are expanded inside the
    # container, never on this command line.
    # shellcheck disable=SC2016
    if ! (umask 077 && docker exec radius-db sh -c \
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb-dump -uroot --single-transaction --routines --triggers '"$ignore"' "$MYSQL_DATABASE"' \
        | gzip >"$file"); then
        rm -f "$file"
        return 1
    fi
    if ! gzip -dc "$file" | tail -n 1 | grep -q '^-- Dump completed'; then
        rm -f "$file"
        return 1
    fi
    chmod 600 "$file"
}

# Prints the first failing check and returns 1; returns 0 when all pass.
gate_check() {
    local c state status health out current head
    for c in "${GATE_CONTAINERS[@]}"; do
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

    out="$(backend_health)"
    if [[ "${out%% *}" != ok ]]; then
        echo "backend /health: ${out%% *}"
        [[ -n "$out" ]] || echo "backend /health: no answer"
        return 1
    fi
    if [[ "${out#* }" != "$TARGET" ]]; then
        echo "app version: running ${out#* }, expected $TARGET"
        return 1
    fi

    current="$(alembic_rev current)"
    head="$(alembic_rev heads)"
    if [[ -z "$current" || "$current" != "$head" ]]; then
        echo "Alembic: database at ${current:-unknown}, release head ${head:-unknown}"
        return 1
    fi

    # shellcheck disable=SC2016
    out="$(t docker exec radius-server sh -c 'if [ -z "${RADIUS_STATUS_SECRET:-}" ]; then echo disabled; elif printf "Message-Authenticator = 0x00\n" | radclient -t 3 -r 1 "127.0.0.1:${RADIUS_STATUS_PORT:-18121}" status "$RADIUS_STATUS_SECRET" >/dev/null 2>&1; then echo ok; else echo failed; fi' 2>/dev/null)"
    if [[ "$out" != ok && "$out" != disabled ]]; then
        echo "Status-Server not answering"
        return 1
    fi

    # shellcheck disable=SC2016
    out="$(printf "SELECT app_version FROM node_heartbeats WHERE node_name = '%s' AND sent_at >= '%s';\n" \
        "$(sql_quote "$NODE_NAME")" "$STARTED_AT" \
        | t docker exec -i radius-db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot -N "$MYSQL_DATABASE"' 2>/dev/null)"
    if [[ "$out" != "$TARGET" ]]; then
        echo "heartbeat: no heartbeat from $NODE_NAME on $TARGET since the deploy started"
        return 1
    fi
    return 0
}

health_gate() {
    local reason="" deadline=$((SECONDS + ${DEPLOY_HEALTH_TIMEOUT:-300}))
    while :; do
        if reason="$(gate_check)"; then
            return 0
        fi
        if ((SECONDS >= deadline)); then
            GATE_REASON="$reason"
            return 1
        fi
        sleep "${DEPLOY_POLL_INTERVAL:-5}"
    done
}

# Records this deploy for the replica update orders (#251): the backend has no
# git access, so the tag and commit SHA of the primary's running release come
# from this table. A failure only warns: the node is already running the release.
record_deployment() {
    local sha
    if ! sha="$(git rev-parse "$TAG^{commit}")"; then
        echo "WARNING: cannot read the commit of $TAG; the deployments table was not updated" >&2
        return 0
    fi
    # shellcheck disable=SC2016  # expanded by the container's shell
    if ! printf "INSERT INTO deployments (node_name, version, tag, commit_sha, deployed_at, result) VALUES ('%s', '%s', '%s', '%s', UTC_TIMESTAMP(6), 'deployed');\n" \
        "$(sql_quote "$NODE_NAME")" "$(sql_quote "$TARGET")" "$(sql_quote "$TAG")" "$(sql_quote "$sha")" \
        | t docker exec -i radius-db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot -N "$MYSQL_DATABASE"' >/dev/null; then
        echo "WARNING: could not record $TAG in the deployments table; replica update orders will not be offered until it is recorded" >&2
    fi
    return 0
}

rollback() {
    local why="$1"
    trap '' INT TERM HUP
    log "rolling back: $why"
    if [[ "$MIGRATION" == yes ]]; then
        log "downgrading the database to $OLD_REV"
        if ! docker exec radius-backend python -m scripts.alembic downgrade "$OLD_REV" \
            && ! "${DC[@]}" run --rm --no-deps backend python -m scripts.alembic downgrade "$OLD_REV"; then
            echo "The database could not be downgraded to $OLD_REV; the $TAG images are still in place."
            echo "Restore the dump taken before the deploy: $DUMP_FILE (docs/deployment.md 6.5)."
            finish 1 "failed: $why; downgrade to $OLD_REV failed"
        fi
    fi
    restore_latest || finish 1 "failed: $why; could not retag the rollback-v$CURRENT images"
    git checkout -q "$OLD_REF" || finish 1 "failed: $why; could not check out $OLD_REF again"
    if ! "${DC[@]}" up -d --no-build --wait; then
        finish 1 "failed: $why; the rollback images did not start"
    fi
    finish 3 "rolled_back to v$CURRENT: $why"
}

main() {
    local dry_run=no yes=no arg answer c img id
    TAG=""
    for arg in "$@"; do
        case "$arg" in
            --dry-run) dry_run=yes ;;
            --yes) yes=yes ;;
            -h | --help) usage ;;
            -*) refuse "unknown option $arg" ;;
            *) [[ -z "$TAG" ]] || usage; TAG="$arg" ;;
        esac
    done
    [[ -n "$TAG" ]] || usage
    [[ "$TAG" =~ ^v([0-9]+\.[0-9]+\.[0-9]+)$ ]] || refuse "'$TAG': use a release tag like v1.2.3"
    TARGET="${BASH_REMATCH[1]}"

    ROOT="${DEPLOY_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
    cd "$ROOT" || refuse "cannot enter $ROOT"
    read -ra DC <<<"${DEPLOY_COMPOSE:-bash scripts/start.sh}"

    mkdir .deploy.lock 2>/dev/null || refuse "another deploy is running (remove $ROOT/.deploy.lock if it is not)"
    trap 'rmdir "$ROOT/.deploy.lock" 2>/dev/null' EXIT
    CHANGED=no
    DUMP_DONE=no
    CHILD=""
    trap 'on_signal INT' INT
    trap 'on_signal TERM' TERM
    trap 'on_signal HUP' HUP

    # As scripts/start.sh: NODE_ROLE from the environment wins over .env.
    [[ "${NODE_ROLE:-$(env_value NODE_ROLE primary)}" == primary ]] \
        || refuse "this node is a replica: replicas are updated by their update agent, not by this script"
    NODE_NAME="$(env_value NODE_NAME node-1)"
    local interval margin timeout
    interval="$(env_value HEARTBEAT_INTERVAL 60)"
    margin="${DEPLOY_HEARTBEAT_MARGIN:-60}"
    timeout="${DEPLOY_HEALTH_TIMEOUT:-300}"
    [[ "$interval$margin$timeout" =~ ^[0-9]+$ ]] \
        || refuse "HEARTBEAT_INTERVAL, DEPLOY_HEARTBEAT_MARGIN and DEPLOY_HEALTH_TIMEOUT must be whole seconds"
    ((timeout >= interval + margin)) \
        || refuse "DEPLOY_HEALTH_TIMEOUT ($timeout s) must be at least HEARTBEAT_INTERVAL + $margin s ($((interval + margin)) s): the gate waits for a heartbeat on the new version"
    [[ -z "$(git status --porcelain --untracked-files=no)" ]] \
        || refuse "the checkout has uncommitted changes; commit or stash them first"
    git fetch -q --tags origin || refuse "cannot fetch tags from origin"
    git rev-parse -q --verify "refs/tags/$TAG^{commit}" >/dev/null || refuse "tag $TAG not found in origin"

    CURRENT="$(running_version)"
    [[ -n "$CURRENT" ]] || refuse "cannot read the running version from radius-backend (is the stack up?)"
    [[ "$CURRENT" != "$TARGET" ]] || refuse "v$TARGET is already running"
    [[ "$(printf '%s\n%s\n' "$CURRENT" "$TARGET" | sort -V | tail -n 1)" == "$TARGET" ]] \
        || refuse "$TAG is older than the running v$CURRENT; use the rollback procedure (docs/deployment.md 6.5)"

    OLD_REF="$(git symbolic-ref -q --short HEAD || git rev-parse HEAD)"
    MIGRATION=no
    [[ -n "$(git diff --name-only --diff-filter=A HEAD "$TAG" -- backend/alembic/versions/)" ]] && MIGRATION=yes
    OLD_REV="$(alembic_rev current)"
    [[ "$MIGRATION" == no || -n "$OLD_REV" ]] || refuse "cannot read the database revision from radius-backend"
    DUMP_FILE=""
    [[ "$MIGRATION" == yes ]] \
        && DUMP_FILE="${DEPLOY_BACKUP_DIR:-$HOME/zr-deploy-backups}/db-pre-$TAG-$(date -u +%Y%m%dT%H%M%SZ).sql.gz"

    echo "Deploy plan for $NODE_NAME (primary):"
    echo "  version:   v$CURRENT -> $TAG"
    if [[ "$MIGRATION" == yes ]]; then
        echo "  migration: yes (database at $OLD_REV)"
        echo "  dump:      $DUMP_FILE"
    else
        echo "  migration: no"
    fi
    echo "  rollback:  images tagged rollback-v$CURRENT"
    echo "  compose:   ${DC[*]}"
    if [[ "$dry_run" == yes ]]; then
        echo "dry run: nothing was changed"
        exit 0
    fi
    if [[ "$yes" != yes ]]; then
        printf 'Deploy %s on this primary? [y/N] ' "$TAG"
        read -r answer || answer=""
        [[ "$answer" == y || "$answer" == Y ]] || refuse "cancelled"
    fi

    if [[ "$MIGRATION" == yes ]]; then
        log "dumping the database to $DUMP_FILE"
        dump_database "$DUMP_FILE" || finish 1 "failed: database dump failed; v$CURRENT is still running"
    fi
    DUMP_DONE=yes

    # Tag the image each container runs (its ID): :latest may already point
    # at something else after a manual or failed build.
    IMAGES=()  # image name per container, without tag
    for c in "${CONTAINERS[@]}"; do
        if ! img="$(docker inspect -f '{{.Config.Image}}' "$c" 2>/dev/null)" \
            || ! id="$(docker inspect -f '{{.Image}}' "$c" 2>/dev/null)"; then
            finish 1 "failed: cannot read the image of $c; v$CURRENT is still running"
        fi
        IMAGES+=("$(image_base "$img")")
        docker tag "$id" "$(image_base "$img"):rollback-v$CURRENT" \
            || finish 1 "failed: cannot tag $(image_base "$img"):rollback-v$CURRENT; v$CURRENT is still running"
    done
    log "tagged the running images as rollback-v$CURRENT"
    CHANGED=yes

    git checkout -q --detach "$TAG" || finish 1 "failed: cannot check out $TAG; v$CURRENT is still running"
    log "building $TAG"
    if ! bg "${DC[@]}" build; then
        trap '' INT TERM HUP
        # Services that did build moved :latest; the running containers still
        # use the old images, and so will the next recreate.
        restore_latest || finish 1 "failed: build failed and the rollback-v$CURRENT images could not be retagged as latest"
        git checkout -q "$OLD_REF"
        finish 1 "failed: build failed; v$CURRENT is still running"
    fi

    STARTED_AT="$(date -u '+%Y-%m-%d %H:%M:%S')"
    if [[ "$MIGRATION" == yes ]]; then
        log "starting the backend (applies the migration)"
        bg "${DC[@]}" up -d --wait backend || rollback "start failed: the backend did not come up"
    fi
    log "starting the stack"
    bg "${DC[@]}" up -d --wait || rollback "start failed: docker compose up returned an error"

    log "health gate (up to ${DEPLOY_HEALTH_TIMEOUT:-300} s)"
    GATE_REASON=""
    health_gate || rollback "health check failed: $GATE_REASON"
    record_deployment
    [[ -n "$DUMP_FILE" ]] && echo "Database dump kept at $DUMP_FILE"
    finish 0 "deployed $TAG (was v$CURRENT)"
}

# main always exits, so bash reads nothing after this line, even if the
# checkout rewrites this file meanwhile.
main "$@"
