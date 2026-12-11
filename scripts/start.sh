#!/usr/bin/env bash
#
# ZeroRadius — cross-platform Docker Compose launcher
#
# Auto-detects the OS and applies the correct compose override:
#   Linux  → docker-compose.linux.yml  (host networking for radius)
#   Other  → docker-compose.yml only   (bridge networking)
#
# With NODE_ROLE=replica (environment or .env) it also applies
# docker-compose.replica.yml: an HA replica runs db, radius and syslog.
#
# Usage:
#   ./scripts/start.sh up -d
#   ./scripts/start.sh logs -f radius
#   ./scripts/start.sh ps
#   ./scripts/start.sh down
#

set -euo pipefail

# Resolve the project root (parent directory of scripts/)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

cd "$PROJECT_ROOT"

# Build compose file array
COMPOSE_FILES=(-f docker-compose.yml)

# Auto-detect platform
OS="$(uname -s)"

if [[ "$OS" == "Linux" ]]; then
    COMPOSE_FILES+=(-f docker-compose.linux.yml)
    echo "🐧 Linux detected — using host networking for radius-server"
else
    echo "🖥️ ${OS} detected — using bridge networking (default)"
fi

# HA node role (#154): a replica runs db, radius and syslog. NODE_ROLE comes from
# the environment, else from .env, else primary.
if [[ -z "${NODE_ROLE:-}" && -f .env ]]; then
    NODE_ROLE="$(sed -n 's/^NODE_ROLE=//p' .env | tail -n 1 | tr -d "\"' \r")"
fi
NODE_ROLE="${NODE_ROLE:-primary}"
case "$NODE_ROLE" in
    primary) ;;
    replica)
        COMPOSE_FILES+=(-f docker-compose.replica.yml)
        echo "HA replica node — running db, radius and syslog (no panel or backend)"
        ;;
    *)
        echo "ERROR: NODE_ROLE='$NODE_ROLE' is invalid: use 'primary' or 'replica'." >&2
        exit 1
        ;;
esac

# Execute docker compose with the resolved file list
docker compose "${COMPOSE_FILES[@]}" "$@"
