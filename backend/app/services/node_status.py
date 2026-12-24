"""
Node status (#158): green / yellow / red for every node that sent a heartbeat.

Each node reports once a minute through the store-and-forward path; the
primary stores the latest heartbeat of every node in `node_heartbeats`.
Rules (thresholds from the environment, invalid values fall back to the
default with a warning):

- red: the last heartbeat was sent more than NODE_STALE_SECONDS ago (180).
  Staleness compares the heartbeat's own `sent_at` with now, so a heartbeat
  replayed late after an outage does not look fresh;
- red: more than one fresh node reports the primary role (#179), so writes
  may be split between them;
- yellow: replication lag above NODE_LAG_WARN_SECONDS (60), queue backlog
  above NODE_BACKLOG_WARN (100), or Status-Server `failed`;
- yellow: the node runs another version than the primary (#249). Checked only
  when exactly one fresh primary reports a version and the node reports one;
  nodes older than the version field report none and are not flagged;
- yellow: the last dictionaries did not load on the node, so it uses the
  previous ones, or a node on the version of the primary uses other dictionaries
  (#378). After a change in the panel the difference is expected for
  DICTIONARY_GRACE plus one DICT_REPLICA_DELAY per replica;
- green otherwise.

The backups of a node (#335) are reported apart in `backup`: they never change
the color, because update orders depend on it.

The primary's backend also rewrites `ha_beacon` (row 1) every few seconds;
replication carries it to the replicas, which compute their lag from it.
"""

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import HaBeacon, NodeHeartbeat
from app.services.dictionary_store import last_change
from app.services.node_backup import backup_info

logger = logging.getLogger(__name__)

DEFAULT_STALE_SECONDS = 180
DEFAULT_LAG_WARN_SECONDS = 60
DEFAULT_BACKLOG_WARN = 100
# Check interval, replication lag, restart and one heartbeat, with room; plus the
# turn of each replica (radius/dictionaries.pl).
DICTIONARY_GRACE = timedelta(minutes=4)


def _positive_int(name: str, default: int) -> int:
    value = os.getenv(name, "").strip()
    if value.isdigit() and int(value) > 0:
        return int(value)
    if value:
        logger.warning("%s=%r is invalid; using %d", name, value, default)
    return default


def get_thresholds() -> dict[str, int]:
    return {
        "stale_seconds": _positive_int("NODE_STALE_SECONDS", DEFAULT_STALE_SECONDS),
        "lag_warn_seconds": _positive_int(
            "NODE_LAG_WARN_SECONDS", DEFAULT_LAG_WARN_SECONDS
        ),
        "backlog_warn": _positive_int("NODE_BACKLOG_WARN", DEFAULT_BACKLOG_WARN),
    }


def _utc(value: datetime) -> datetime:
    """Database values are naive UTC; make them aware for comparisons."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return _utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _evaluate(row: Any, now: datetime, limits: dict[str, int]) -> tuple[str, list[str]]:
    age = (now - _utc(row.sent_at)).total_seconds()
    if age > limits["stale_seconds"]:
        return "red", [
            f"unreachable: no heartbeat for more than {limits['stale_seconds']} s"
        ]

    reasons: list[str] = []
    lag = row.replication_lag_seconds
    if lag is not None and lag > limits["lag_warn_seconds"]:
        reasons.append(f"replication lag {lag} s")
    backlog = row.queue_backlog
    if backlog is not None and backlog > limits["backlog_warn"]:
        reasons.append(f"queue backlog {backlog} records")
    if row.status_server == "failed":
        reasons.append("Status-Server not answering")
    return ("yellow" if reasons else "green"), reasons


def _dictionary_turn() -> timedelta:
    # 0 is valid (no turns) and needs no extra time; the default covers it.
    if os.getenv("DICT_REPLICA_DELAY", "").strip() == "0":
        return timedelta(0)
    return timedelta(seconds=_positive_int("DICT_REPLICA_DELAY", 60))


def _dictionaries(row: Any) -> tuple[Optional[str], Optional[str]]:
    """(fingerprint, state) of the dictionaries in use; (None, None) if unknown."""
    fingerprint, _, state = (getattr(row, "dictionary_report", None) or "").partition(":")
    return (fingerprint, state) if fingerprint and state else (None, None)


def build_nodes(
    rows: Iterable[Any],
    now: Optional[datetime] = None,
    dictionaries_changed_at: Optional[datetime] = None,
) -> list[dict]:
    """Rows -> status dicts, primary first, then by node name."""
    now = _utc(now) if now else datetime.now(timezone.utc)
    limits = get_thresholds()
    rows = list(rows)
    evaluated = [(row, *_evaluate(row, now, limits)) for row in rows]
    # Primaries still reporting: a stale old primary is already red.
    live_primaries = [
        row.node_name
        for row, status, _ in evaluated
        if row.node_role == "primary"
        and (now - _utc(row.sent_at)).total_seconds() <= limits["stale_seconds"]
    ]
    primary_version = primary_dictionaries = None
    if len(live_primaries) == 1:
        primary = next(row for row in rows if row.node_name == live_primaries[0])
        primary_version = primary.app_version
        primary_dictionaries, _ = _dictionaries(primary)
    dictionaries_settled = (
        dictionaries_changed_at is None
        or now - _utc(dictionaries_changed_at)
        > DICTIONARY_GRACE
        + _dictionary_turn() * sum(row.node_role == "replica" for row in rows)
    )
    nodes = []
    for row, status, reasons in evaluated:
        if len(live_primaries) > 1 and row.node_name in live_primaries:
            others = ", ".join(n for n in live_primaries if n != row.node_name)
            status = "red"
            reasons = [f"another primary is also reporting: {others}"] + reasons
        version = row.app_version
        # Rows from before #252 (or test doubles) may lack the report columns.
        report_id = getattr(row, "update_order_id", None)
        report_state = getattr(row, "update_state", None)
        if status != "red" and primary_version and version and version != primary_version:
            status = "yellow"
            reasons = reasons + [
                f"version {version} differs from primary {primary_version}"
            ]
        fingerprint, dictionary_state = _dictionaries(row)
        if status != "red" and dictionary_state in ("kept", "failed"):
            status = "yellow"
            reasons = reasons + [
                "the current dictionaries do not load: see the radius-server log"
            ]
        elif (
            status != "red"
            and fingerprint
            and primary_dictionaries
            and fingerprint != primary_dictionaries
            and version == primary_version
            and dictionaries_settled
        ):
            status = "yellow"
            reasons = reasons + ["dictionaries differ from the primary"]
        nodes.append(
            {
                "node_name": row.node_name,
                "node_role": row.node_role,
                "status": status,
                "reasons": reasons,
                "sent_at": _iso(row.sent_at),
                "received_at": _iso(row.received_at),
                "first_seen_at": _iso(row.first_seen_at),
                "replication_lag_seconds": row.replication_lag_seconds,
                "queue_backlog": row.queue_backlog,
                "status_server": row.status_server,
                "version": version,
                "update_report": (
                    {"order_id": report_id, "state": report_state}
                    if report_id is not None and report_state
                    else None
                ),
                "backup": backup_info(row, now),
            }
        )
    nodes.sort(key=lambda n: (n["node_role"] != "primary", n["node_name"]))
    return nodes


async def list_nodes(db: AsyncSession) -> dict:
    # Imported here: update_orders builds on build_nodes.
    from app.services.update_orders import (
        load_context,
        primary_health_info,
        update_info,
    )

    rows = (await db.execute(select(NodeHeartbeat))).scalars().all()
    nodes = build_nodes(rows, dictionaries_changed_at=await last_change(db))
    ctx = await load_context(db, nodes)
    for node in nodes:
        node["update"] = update_info(node, ctx)
    return {
        "nodes": nodes,
        "thresholds": get_thresholds(),
        "primary_health": primary_health_info(ctx),
    }


async def write_beacon(db: AsyncSession) -> None:
    """Upsert ha_beacon row 1 with the primary's current UTC time."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.merge(HaBeacon(id=1, beat_at=now))
    await db.commit()
