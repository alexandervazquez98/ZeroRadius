#!/bin/bash
# Oxidized exec hook (#266): report one node's run to ZeroRadius.
# Oxidized passes the run in OX_* variables; the token is read from a file so
# it never appears in a command line.
DIR=/home/oxidized/.config/oxidized
exec curl -sS -m 20 -o /dev/null --fail \
    -H "@$DIR/zr-token-header" \
    --data-urlencode "node=${OX_NODE_NAME:-}" \
    --data-urlencode "event=${OX_EVENT:-}" \
    --data-urlencode "status=${OX_JOB_STATUS:-}" \
    --data-urlencode "job_time=${OX_JOB_TIME:-}" \
    --data-urlencode "err_type=${OX_ERR_TYPE:-}" \
    --data-urlencode "err_reason=${OX_ERR_REASON:-}" \
    --data-urlencode "commitref=${OX_REPO_COMMITREF:-}" \
    "${ZR_BACKEND_URL:-http://backend:8000}/internal/oxidized/events"
