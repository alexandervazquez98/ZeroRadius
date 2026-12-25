"""
Metrics router (#159): Prometheus text exposition of the HA node status, the
backup state and the NetDevOps modules (#281, app.services.netdevops_metrics),
for the Prometheus on the separate monitoring host.

`GET /metrics` needs `Authorization: Bearer <METRICS_TOKEN>`. With METRICS_TOKEN
unset or empty the endpoint is disabled (404). It is not rate limited: a scrape
every 15 s must never be refused.

The text format is rendered by hand: the series are a handful of gauges, and
this avoids a new dependency (prometheus_client) in the backend image.
"""

import hmac
import os
from datetime import datetime, timezone
from typing import Iterable, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.models.models import NodeHeartbeat
from app.services import netdevops_metrics
from app.services.backup_status import BackupStatus, get_backup_status, parse_time
from app.services.node_status import build_nodes

router = APIRouter(tags=["metrics"])

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

Sample = tuple[dict[str, str], float]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _family(name: str, help_text: str, samples: Iterable[Sample]) -> list[str]:
    lines = [f"# HELP {name} {help_text}", f"# TYPE {name} gauge"]
    for labels, value in samples:
        if labels:
            rendered = ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items())
            lines.append(f"{name}{{{rendered}}} {_number(value)}")
        else:
            lines.append(f"{name} {_number(value)}")
    return lines


def _epoch(value: Optional[str]) -> Optional[float]:
    parsed = parse_time(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def render_metrics(
    nodes: list[dict], backup: BackupStatus, now: datetime
) -> str:
    """Nodes (from build_nodes) and backup status -> Prometheus text."""
    age, lag, backlog, status_server = [], [], [], []
    for node in nodes:
        name = node["node_name"]
        sent = datetime.strptime(node["sent_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        age.append(
            ({"node": name, "role": node["node_role"]}, (now - sent).total_seconds())
        )
        if node["replication_lag_seconds"] is not None:
            lag.append(({"node": name}, node["replication_lag_seconds"]))
        if node["queue_backlog"] is not None:
            backlog.append(({"node": name}, node["queue_backlog"]))
        if node["status_server"] == "ok":
            status_server.append(({"node": name}, 1))
        elif node["status_server"] == "failed":
            status_server.append(({"node": name}, 0))

    success, run_ok = [], []
    for kind in ("full", "binlogs"):
        run = getattr(backup, kind)
        if run is None:
            continue
        run_ok.append(({"kind": kind}, 1 if run.ok else 0))
        epoch = _epoch(run.last_success)
        if epoch is not None:
            success.append(({"kind": kind}, epoch))

    lines: list[str] = []
    lines += _family(
        "zr_node_heartbeat_age_seconds",
        "Seconds since the node sent its last heartbeat.",
        age,
    )
    lines += _family(
        "zr_node_replication_lag_seconds",
        "Replication lag of a replica node in seconds.",
        lag,
    )
    lines += _family(
        "zr_node_queue_backlog",
        "Records waiting in the node's store-and-forward queue.",
        backlog,
    )
    lines += _family(
        "zr_node_status_server_up",
        "1 when the node's FreeRADIUS Status-Server answers, 0 when it does not.",
        status_server,
    )
    lines += _family(
        "zr_backup_last_success_timestamp_seconds",
        "Unix time of the last successful backup run, by kind (full or binlogs).",
        success,
    )
    lines += _family(
        "zr_backup_last_run_ok",
        "1 when the last backup run of this kind succeeded, 0 when it failed.",
        run_ok,
    )
    lines += _family(
        "zr_backup_recorded",
        "1 when a full backup result is recorded, 0 when none is.",
        [({}, 1 if backup.full is not None else 0)],
    )
    return "\n".join(lines) + "\n"


def require_metrics_token(authorization: Optional[str] = Header(default=None)) -> None:
    expected = os.getenv("METRICS_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=404, detail="Not Found")
    scheme, _, presented = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        presented.strip().encode(), expected.encode()
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing metrics token",
            headers={"WWW-Authenticate": "Bearer"},
        )


@router.get(
    "/metrics",
    include_in_schema=False,
    dependencies=[Depends(require_metrics_token)],
)
async def get_metrics(db: AsyncSession = Depends(get_db)):
    now = datetime.now(timezone.utc)
    rows = (await db.execute(select(NodeHeartbeat))).scalars().all()
    body = render_metrics(build_nodes(rows, now), get_backup_status(now=now), now)
    lines: list[str] = []
    for name, help_text, samples in await netdevops_metrics.collect(db):
        lines += _family(name, help_text, samples)
    body += "".join(f"{line}\n" for line in lines)
    return Response(content=body, media_type=CONTENT_TYPE)
