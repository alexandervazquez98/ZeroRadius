#!/usr/bin/env bash
# ZeroRadius replica update agent (#252, staged CD epic #204).
#
#   scripts/deploy/update-agent.sh [--dry-run]
#
# Runs on a REPLICA, as a oneshot systemd service started by a timer every
# 30 s (scripts/deploy/install-update-agent.sh); it can also be run by hand.
# It acts only on an update order that a superadmin created on the primary
# for this node (#251), read from the local replicated database. Docker
# access stays on this host: the panel only writes rows.
#
#   1. Reads the latest pending or running order of NODE_NAME together with
#      the replicated beacon. An order is expired when its expires_at is not
#      after ha_beacon.beat_at (primary clock on both sides, never this
#      node's clock): it is ignored.
#   2. pending: validates the order (tag like vX.Y.Z, version equal to the tag
#      without v, the tag exists in origin and resolves to the recorded commit
#      SHA, clean worktree, and the compose command uses the same compose files
#      as the running containers, #384) and reports `claim`. A refused order is reported
#      `failed`, logged, and nothing else changes. The agent never starts on
#      `pending`: it waits until the replicated order shows `running`, which
#      the primary sets after the next heartbeat carries the claim.
#   3. running with our claim: tags the running images as rollback-v<running
#      version>, checks out the tag, builds, `up -d --wait`, then the health
#      gate until UPDATE_AGENT_HEALTH_TIMEOUT: containers running and not
#      unhealthy, replication IO/SQL running with a lag below
#      UPDATE_AGENT_MAX_LAG, Status-Server answers, and a heartbeat from this
#      node on the new version sent after the update started. No migration or
#      downgrade is run: the schema arrives by replication.
#   4. On a failed gate (or SIGINT/SIGTERM/SIGHUP, e.g. a systemd stop) the
#      rollback images go back to :latest, the previous checkout is restored
#      and the stack is started without building. An update interrupted by a
#      crash or reboot leaves .update-agent/progress (order id, running
#      version, previous checkout and image names, written once the rollback
#      images are tagged); the next run rolls it back before anything else.
#      A lock left by a killed run is reclaimed when its pid is gone.
#
# The result of each order is written to .update-agent/report as one line
# `<order_id>:<state>` (claim, succeeded, rolled_back, failed); the radius
# container reads it read-only and sends it in the heartbeat.
#
# Every run that does something ends with:
#   RESULT: ...   exit 0  claimed / updated / nothing to do after the gate
#                 exit 3  rolled_back to vY: <why>
#                 exit 1  failed: <why> (read the lines above it)
#                 exit 2  refused (not a replica, lock held, bad setting, or
#                         an order that failed validation; nothing changed)
# A run with nothing to do prints at most one line and exits 0.
#
# Settings (environment):
#   UPDATE_AGENT_ROOT              checkout to update (default: this script's repo)
#   UPDATE_AGENT_COMPOSE           compose command of this server, as the stack
#                                  was started (default "bash scripts/start.sh",
#                                  which applies the replica overlay)
#   DEPLOY_ALLOW_COMPOSE_CHANGE    1 = update although the compose files differ
#                                  from those of the running stack
#   UPDATE_AGENT_HEALTH_TIMEOUT    seconds the gate waits (default 300); at
#                                  least HEARTBEAT_INTERVAL (.env, default 60)
#                                  + UPDATE_AGENT_HEARTBEAT_MARGIN (default 60)
#                                  or the run is refused
#   UPDATE_AGENT_POLL_INTERVAL     seconds between gate checks (default 5)
#   UPDATE_AGENT_MAX_LAG           replication lag limit in seconds (default 60)
#
# Everything runs inside functions, so the checkout replacing this file
# during the run does not change the code bash executes.

set -uo pipefail

# Shared helpers, read in full before the checkout can replace the file.
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

CONTAINERS=(radius-server radius-syslog)
GATE_CONTAINERS=(radius-db radius-server radius-syslog)

usage() {
    echo "usage: scripts/deploy/update-agent.sh [--dry-run]" >&2
    exit 2
}

# write_report STATE: atomically sets .update-agent/report to "<order>:<state>".
write_report() {
    local tmp="$REPORT_DIR/report.tmp.$$"
    if [[ "$DRY" == yes ]]; then
        log "dry run: would report $ORDER_ID:$1"
        return 0
    fi
    if printf '%s:%s\n' "$ORDER_ID" "$1" >"$tmp" && mv -f "$tmp" "$REPORT_DIR/report"; then
        return 0
    fi
    rm -f "$tmp"
    echo "WARNING: could not write $REPORT_DIR/report" >&2
    return 1
}

# report_content: the current report line, empty when there is none.
report_content() {
    local line=""
    [[ -f "$REPORT_DIR/report" ]] && IFS= read -r line <"$REPORT_DIR/report"
    printf '%s' "${line%$'\r'}"
}

restore_latest() {
    local img
    for img in "${IMAGES[@]}"; do
        docker tag "$img:rollback-v$CURRENT" "$img:latest" || return 1
    done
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
    # Nothing was changed yet: the claim stays, the next run starts again.
    [[ "${PROGRESS_SET:-no}" == yes ]] && rm -f "$REPORT_DIR/progress"
    finish 1 "failed: interrupted (SIG$1); v${CURRENT:-?} is still running"
}

# rollback WHY: images back to :latest, previous checkout, start without
# building; reports rolled_back (exit 3) or failed (exit 1).
rollback() {
    local why="$1"
    trap '' INT TERM HUP
    log "rolling back: $why"
    if ! restore_latest; then
        write_report failed
        if [[ "${RECOVERING:-no}" == yes ]]; then
            # Crash before the rollback tags existed: nothing was changed but
            # the checkout. Do not retry forever.
            git checkout -q "$OLD_REF" 2>/dev/null
            rm -f "$REPORT_DIR/progress"
        fi
        finish 1 "failed: $why; could not retag the rollback-v$CURRENT images"
    fi
    if ! git checkout -q "$OLD_REF"; then
        write_report failed
        finish 1 "failed: $why; could not check out $OLD_REF again"
    fi
    if ! "${DC[@]}" up -d --no-build --wait; then
        write_report failed
        finish 1 "failed: $why; the rollback images did not start"
    fi
    write_report rolled_back
    rm -f "$REPORT_DIR/progress"
    finish 3 "rolled_back to v$CURRENT: $why"
}

# recover: a progress file means a run died mid-update; roll it back first.
# Its content is "<order> <version> <ref> <image>...": nothing is read from
# the running containers, which may be half recreated.
recover() {
    local line fields
    IFS= read -r line <"$REPORT_DIR/progress"
    read -ra fields <<<"$line"
    ORDER_ID="${fields[0]:-}"
    CURRENT="${fields[1]:-}"
    OLD_REF="${fields[2]:-}"
    IMAGES=()
    ((${#fields[@]} > 3)) && IMAGES=("${fields[@]:3}")
    if [[ ! "$ORDER_ID" =~ ^[0-9]+$ || ! "$CURRENT" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ || -z "$OLD_REF" || ${#IMAGES[@]} -ne ${#CONTAINERS[@]} ]]; then
        log "$REPORT_DIR/progress is unreadable; moved to progress.bad (check the stack by hand)"
        if [[ "$DRY" != yes ]]; then
            [[ "$ORDER_ID" =~ ^[0-9]+$ ]] && write_report failed
            mv -f "$REPORT_DIR/progress" "$REPORT_DIR/progress.bad"
        fi
        finish 1 "failed: $REPORT_DIR/progress is unreadable"
    fi
    if [[ "$(report_content)" == "$ORDER_ID:succeeded" ]]; then
        rm -f "$REPORT_DIR/progress"
        return 0
    fi
    if [[ "$DRY" == yes ]]; then
        echo "dry run: would roll back order $ORDER_ID to v$CURRENT ($OLD_REF)"
        exit 0
    fi
    RECOVERING=yes
    rollback "an earlier run of order $ORDER_ID was interrupted"
}

# read_order: sets ORDER_ID, STATE, VERSION, ORDER_TAG, SHA, LIVE (1 = not
# expired by the beacon). Returns 1 when there is no open order for this node.
read_order() {
    local out
    if ! out="$(printf "SELECT o.id, o.state, o.version, o.tag, o.commit_sha, IFNULL(o.expires_at > b.beat_at, 0) FROM update_orders o LEFT JOIN ha_beacon b ON b.id = 1 WHERE o.node_name = '%s' AND o.state IN ('pending', 'running') ORDER BY o.id DESC LIMIT 1;\n" \
        "$(sql_quote "$NODE_NAME")" | db_query 2>/dev/null)"; then
        finish 1 "failed: cannot read the update orders from radius-db"
    fi
    [[ -n "$out" ]] || return 1
    IFS=$'\t' read -r ORDER_ID STATE VERSION ORDER_TAG SHA LIVE <<<"$out"
    [[ "$ORDER_ID" =~ ^[0-9]+$ ]] || finish 1 "failed: unreadable order row from radius-db"
    return 0
}

# validate_order: 0 when the order may run; otherwise REASON says why not.
validate_order() {
    REASON=""
    if [[ ! "$ORDER_TAG" =~ ^v([0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
        REASON="tag '$ORDER_TAG' is not a release tag like v1.2.3"
        return 1
    fi
    TARGET="${BASH_REMATCH[1]}"
    if [[ "$VERSION" != "$TARGET" ]]; then
        REASON="version '$VERSION' is not the tag $ORDER_TAG without v"
        return 1
    fi
    if ! git fetch -q --tags origin; then
        REASON="cannot fetch tags from origin"
        return 2
    fi
    local sha
    if ! sha="$(git rev-parse -q --verify "refs/tags/$ORDER_TAG^{commit}")"; then
        REASON="tag $ORDER_TAG not found in origin"
        return 1
    fi
    if [[ "$sha" != "$SHA" ]]; then
        REASON="tag $ORDER_TAG is at $sha, the order recorded $SHA"
        return 1
    fi
    if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
        REASON="the checkout has uncommitted changes"
        return 1
    fi
    if ! compose_files_check UPDATE_AGENT_COMPOSE; then
        REASON="the compose files differ from those of the running stack (see above)"
        return 1
    fi
    return 0
}

# replication_check: prints the first failing replication check, 1 on failure.
replication_check() {
    local out io sql lag
    out="$(printf 'SHOW REPLICA STATUS\\G\n' | db_query_labeled 2>/dev/null)"
    io="$(printf '%s\n' "$out" | sed -n 's/^[[:space:]]*Slave_IO_Running:[[:space:]]*//p' | head -n 1)"
    sql="$(printf '%s\n' "$out" | sed -n 's/^[[:space:]]*Slave_SQL_Running:[[:space:]]*//p' | head -n 1)"
    lag="$(printf '%s\n' "$out" | sed -n 's/^[[:space:]]*Seconds_Behind_Master:[[:space:]]*//p' | head -n 1)"
    if [[ "$io" != Yes || "$sql" != Yes ]]; then
        echo "replication: IO ${io:-unknown}, SQL ${sql:-unknown}"
        return 1
    fi
    if [[ ! "$lag" =~ ^[0-9]+$ ]] || ((lag > MAX_LAG)); then
        echo "replication: lag ${lag:-unknown} s (limit $MAX_LAG s)"
        return 1
    fi
    return 0
}

# gate_check: prints the first failing check and returns 1; 0 when all pass.
gate_check() {
    containers_check "${GATE_CONTAINERS[@]}" || return 1
    replication_check || return 1
    if ! status_server_check; then
        echo "Status-Server not answering"
        return 1
    fi
    if [[ "$(heartbeat_version "$NODE_NAME" "$STARTED_AT")" != "$TARGET" ]]; then
        echo "heartbeat: no heartbeat from $NODE_NAME on $TARGET since the update started"
        return 1
    fi
    return 0
}

health_gate() {
    local reason="" deadline=$((SECONDS + TIMEOUT))
    while :; do
        if reason="$(gate_check)"; then
            return 0
        fi
        if ((SECONDS >= deadline)); then
            GATE_REASON="$reason"
            return 1
        fi
        sleep "${UPDATE_AGENT_POLL_INTERVAL:-5}"
    done
}

# claim_order: validates a pending order and reports the claim (or the refusal).
claim_order() {
    validate_order
    local rc=$?
    if ((rc == 2)); then
        # Transient: no report, the next run tries again (the order still expires).
        finish 1 "failed: $REASON; will retry"
    fi
    if ((rc != 0)); then
        log "order $ORDER_ID refused: $REASON"
        write_report failed
        finish 2 "refused order $ORDER_ID: $REASON"
    fi
    write_report claim
    if [[ "$DRY" == yes ]]; then
        echo "dry run: nothing was changed"
        exit 0
    fi
    finish 0 "claimed order $ORDER_ID ($ORDER_TAG)"
}

run_update() {
    local c img id rc
    validate_order
    rc=$?
    if ((rc == 2)); then
        finish 1 "failed: $REASON; will retry"
    fi
    if ((rc != 0)); then
        log "order $ORDER_ID refused: $REASON"
        write_report failed
        finish 2 "refused order $ORDER_ID: $REASON"
    fi
    CURRENT="$(t docker exec radius-server cat /usr/local/lib/zr/VERSION 2>/dev/null | tr -d '[:space:]')"
    [[ "$CURRENT" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] \
        || finish 1 "failed: cannot read the running version from radius-server (is the stack up?)"
    OLD_REF="$(git symbolic-ref -q --short HEAD || git rev-parse HEAD)"
    echo "Update plan for $NODE_NAME (replica):"
    echo "  order:     $ORDER_ID"
    echo "  version:   v$CURRENT -> $ORDER_TAG"
    echo "  rollback:  images tagged rollback-v$CURRENT"
    echo "  compose:   ${DC[*]}"
    if [[ "$DRY" == yes ]]; then
        echo "dry run: nothing was changed"
        exit 0
    fi

    STARTED_AT="$(date -u '+%Y-%m-%d %H:%M:%S')"
    if [[ "$CURRENT" == "$TARGET" ]]; then
        log "v$TARGET is already running; checking the gate"
        GATE_REASON=""
        if health_gate; then
            write_report succeeded
            finish 0 "updated to $ORDER_TAG (was v$CURRENT; nothing to change)"
        fi
        write_report failed
        finish 1 "failed: v$TARGET is already running but the health check failed: $GATE_REASON"
    fi

    IMAGES=()
    for c in "${CONTAINERS[@]}"; do
        if ! img="$(docker inspect -f '{{.Config.Image}}' "$c" 2>/dev/null)" \
            || ! id="$(docker inspect -f '{{.Image}}' "$c" 2>/dev/null)" \
            || ! docker tag "$id" "$(image_base "$img"):rollback-v$CURRENT"; then
            write_report failed
            finish 1 "failed: cannot tag the image of $c; v$CURRENT is still running"
        fi
        IMAGES+=("$(image_base "$img")")
    done
    log "tagged the running images as rollback-v$CURRENT"
    # Only now is there something to roll back to: record what recovery needs.
    if ! printf '%s %s %s %s\n' "$ORDER_ID" "$CURRENT" "$OLD_REF" "${IMAGES[*]}" >"$REPORT_DIR/progress.tmp" \
        || ! mv -f "$REPORT_DIR/progress.tmp" "$REPORT_DIR/progress"; then
        rm -f "$REPORT_DIR/progress.tmp"
        write_report failed
        finish 1 "failed: cannot write $REPORT_DIR/progress; v$CURRENT is still running"
    fi
    PROGRESS_SET=yes
    CHANGED=yes

    if ! git checkout -q --detach "$ORDER_TAG"; then
        trap '' INT TERM HUP
        restore_latest
        rm -f "$REPORT_DIR/progress"
        write_report failed
        finish 1 "failed: cannot check out $ORDER_TAG; v$CURRENT is still running"
    fi
    log "building $ORDER_TAG"
    if ! bg "${DC[@]}" build; then
        trap '' INT TERM HUP
        # Services that did build moved :latest; the running containers still
        # use the old images, and so will the next recreate.
        if ! restore_latest; then
            write_report failed
            finish 1 "failed: build failed and the rollback-v$CURRENT images could not be retagged as latest"
        fi
        git checkout -q "$OLD_REF"
        rm -f "$REPORT_DIR/progress"
        write_report failed
        finish 1 "failed: build failed; v$CURRENT is still running"
    fi

    STARTED_AT="$(date -u '+%Y-%m-%d %H:%M:%S')"
    log "starting the stack"
    bg "${DC[@]}" up -d --wait || rollback "start failed: docker compose up returned an error"

    log "health gate (up to $TIMEOUT s)"
    GATE_REASON=""
    health_gate || rollback "health check failed: $GATE_REASON"
    write_report succeeded
    rm -f "$REPORT_DIR/progress"
    finish 0 "updated to $ORDER_TAG (was v$CURRENT)"
}

# take_lock: mkdir lock holding the owner's pid. A lock whose owner is gone
# (SIGKILL, power loss) is stale: it is moved aside (atomic, so only one of
# several racing runs wins) and taken again.
take_lock() {
    local lock=.update-agent.lock pid="" tries=0
    while ! mkdir "$lock" 2>/dev/null; do
        # The owner writes its pid right after mkdir: give it a moment.
        pid=""
        for _ in 1 2 3; do
            [[ -f "$lock/pid" ]] && IFS= read -r pid <"$lock/pid"
            [[ -n "$pid" ]] && break
            sleep 0.2
        done
        if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
            refuse "another update agent run is active (pid $pid; remove $ROOT/.update-agent.lock if it is not)"
        fi
        ((++tries < 5)) || refuse "cannot take $ROOT/.update-agent.lock"
        if mv "$lock" "$lock.stale.$$" 2>/dev/null; then
            log "removing the stale lock of a run that is gone (pid ${pid:-unknown})"
            rm -rf "$lock.stale.$$"
        fi
    done
    echo "$$" >"$lock/pid"
}

main() {
    local arg
    DRY=no
    for arg in "$@"; do
        case "$arg" in
            --dry-run) DRY=yes ;;
            -h | --help) usage ;;
            *) refuse "unknown argument $arg" ;;
        esac
    done

    ROOT="${UPDATE_AGENT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
    cd "$ROOT" || refuse "cannot enter $ROOT"
    REPORT_DIR="$ROOT/.update-agent"
    read -ra DC <<<"${UPDATE_AGENT_COMPOSE:-bash scripts/start.sh}"

    # As scripts/start.sh: NODE_ROLE from the environment wins over .env.
    [[ "${NODE_ROLE:-$(env_value NODE_ROLE primary)}" == replica ]] \
        || refuse "this node is not a replica: the update agent only runs on replicas (the primary uses scripts/deploy/deploy.sh)"
    NODE_NAME="$(env_value NODE_NAME node-1)"
    local interval margin poll
    interval="$(env_value HEARTBEAT_INTERVAL 60)"
    margin="${UPDATE_AGENT_HEARTBEAT_MARGIN:-60}"
    TIMEOUT="${UPDATE_AGENT_HEALTH_TIMEOUT:-300}"
    MAX_LAG="${UPDATE_AGENT_MAX_LAG:-60}"
    poll="${UPDATE_AGENT_POLL_INTERVAL:-5}"
    [[ "$interval$margin$TIMEOUT$MAX_LAG$poll" =~ ^[0-9]+$ ]] \
        || refuse "HEARTBEAT_INTERVAL and the UPDATE_AGENT_* timings must be whole seconds"
    ((TIMEOUT >= interval + margin)) \
        || refuse "UPDATE_AGENT_HEALTH_TIMEOUT ($TIMEOUT s) must be at least HEARTBEAT_INTERVAL + $margin s ($((interval + margin)) s): the gate waits for a heartbeat on the new version"

    [[ ! -e .deploy.lock ]] || refuse "a deploy is running (remove $ROOT/.deploy.lock if it is not)"
    take_lock
    trap 'rm -rf "$ROOT/.update-agent.lock"' EXIT
    CHANGED=no
    PROGRESS_SET=no
    CHILD=""
    CURRENT=""
    trap 'on_signal INT' INT
    trap 'on_signal TERM' TERM
    trap 'on_signal HUP' HUP

    if [[ ! -d "$REPORT_DIR" || ! -w "$REPORT_DIR" ]]; then
        echo "ERROR: $REPORT_DIR is missing or not writable by this user." >&2
        echo "Run: sudo scripts/deploy/install-update-agent.sh" >&2
        exit 1
    fi

    [[ ! -f "$REPORT_DIR/progress" ]] || recover

    read_order || exit 0
    case "$STATE" in
        pending)
            if [[ "$LIVE" != 1 ]]; then
                log "order $ORDER_ID is expired by the beacon; ignoring it"
                exit 0
            fi
            if [[ "$(report_content)" == "$ORDER_ID:"* ]]; then
                log "order $ORDER_ID: waiting for the primary ($(report_content))"
                exit 0
            fi
            claim_order
            ;;
        running)
            case "$(report_content)" in
                "$ORDER_ID:claim") run_update ;;
                "$ORDER_ID:"*)
                    log "order $ORDER_ID: waiting for the primary to apply $(report_content)"
                    exit 0
                    ;;
                *)
                    write_report failed
                    finish 1 "failed: the agent has no claim for order $ORDER_ID"
                    ;;
            esac
            ;;
    esac
    exit 0
}

# main always exits, so bash reads nothing after this line, even if the
# checkout rewrites this file meanwhile.
main "$@"
