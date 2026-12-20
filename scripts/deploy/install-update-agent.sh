#!/usr/bin/env bash
# Installs the ZeroRadius replica update agent (#252) as a systemd timer.
#
#   sudo scripts/deploy/install-update-agent.sh [--uninstall]
#
# Run with sudo from the checkout of the REPLICA. The service runs as the user
# that invoked sudo (SUDO_USER), who must be in the docker group. It writes
# zr-update-agent.service and zr-update-agent.timer to /etc/systemd/system,
# creates .update-agent/ (owned by that user, mode 755: the radius container
# reads it read-only) and enables the timer. --uninstall disables the timer
# and removes both units; .update-agent/ is left in place.
#
# Settings (environment, for tests): UPDATE_AGENT_ROOT (default: this
# script's repo), UPDATE_AGENT_SYSTEMD_DIR (default
# /etc/systemd/system), SYSTEMCTL (default systemctl).

set -uo pipefail

# Shared helpers, read in full before anything else runs.
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() {
    echo "usage: sudo scripts/deploy/install-update-agent.sh [--uninstall]" >&2
    exit 2
}

# render FILE: the unit template with @USER@ and @ROOT@ filled in.
render() {
    sed -e "s|@USER@|$AGENT_USER|g" -e "s|@ROOT@|$ROOT|g" "$SRC/$1"
}

uninstall() {
    "$SYSTEMCTL" disable --now zr-update-agent.timer || true
    rm -f "$UNIT_DIR/zr-update-agent.service" "$UNIT_DIR/zr-update-agent.timer"
    "$SYSTEMCTL" daemon-reload || true
    echo "Update agent removed. $ROOT/.update-agent was left in place."
}

main() {
    local arg mode=install
    for arg in "$@"; do
        case "$arg" in
            --uninstall) mode=uninstall ;;
            -h | --help) usage ;;
            *) refuse "unknown argument $arg" ;;
        esac
    done

    SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/systemd"
    ROOT="${UPDATE_AGENT_ROOT:-$(cd "$SRC/../../.." && pwd)}"
    UNIT_DIR="${UPDATE_AGENT_SYSTEMD_DIR:-/etc/systemd/system}"
    SYSTEMCTL="${SYSTEMCTL:-systemctl}"
    cd "$ROOT" || refuse "cannot enter $ROOT"

    if [[ "$mode" == uninstall ]]; then
        uninstall
        exit 0
    fi

    # The units are rendered with sed: refuse what it would mangle.
    [[ "$ROOT" =~ ^[A-Za-z0-9._/-]+$ ]] \
        || refuse "the checkout path '$ROOT' has characters outside A-Z a-z 0-9 . _ / -; move it to a plain path"
    AGENT_USER="${SUDO_USER:-}"
    [[ -n "$AGENT_USER" && "$AGENT_USER" != root ]] \
        || refuse "run it with sudo from the operator's account, not as root: the agent runs as that user"
    id -nG "$AGENT_USER" | tr ' ' '\n' | grep -qx docker \
        || refuse "$AGENT_USER is not in the docker group (sudo usermod -aG docker $AGENT_USER, then log in again)"
    [[ "$(env_value NODE_ROLE primary)" == replica ]] \
        || refuse "this node is not a replica (NODE_ROLE in $ROOT/.env): the primary uses scripts/deploy/deploy.sh"

    mkdir -p "$UNIT_DIR" || refuse "cannot create $UNIT_DIR"
    render zr-update-agent.service >"$UNIT_DIR/zr-update-agent.service" || refuse "cannot write the service unit"
    render zr-update-agent.timer >"$UNIT_DIR/zr-update-agent.timer" || refuse "cannot write the timer unit"
    mkdir -p .update-agent
    chown "$AGENT_USER" .update-agent 2>/dev/null || refuse "cannot give .update-agent to $AGENT_USER"
    chmod 755 .update-agent
    "$SYSTEMCTL" daemon-reload || refuse "systemctl daemon-reload failed"
    "$SYSTEMCTL" enable --now zr-update-agent.timer || refuse "cannot enable zr-update-agent.timer"
    echo "Update agent installed for $AGENT_USER in $ROOT."
    echo "The radius container must be recreated once to mount .update-agent (as $AGENT_USER):"
    echo "  cd $ROOT && bash scripts/start.sh up -d"
    echo "Check it with: systemctl status zr-update-agent.timer; journalctl -u zr-update-agent"
    exit 0
}

# main always exits, so bash reads nothing after this line.
main "$@"
