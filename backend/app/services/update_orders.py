"""
Replica update orders (#251, staged CD epic #204).

A superadmin authorizes updating one replica to the primary's release. The
primary records the order; the replica's update agent (#252) picks it up
through DB replication. Every rule is decided here, server side:

- the replica has a fresh heartbeat and runs another version than the primary;
- soak: the primary has been green on its version for UPDATE_SOAK_MINUTES
  (default 60). The primary's beacon loop keeps that clock in `primary_health`
  (`refresh_primary_health`); it restarts on a new version or when the primary
  is not green;
- the primary's tag and commit SHA come from the latest `deployments` row of
  its version (written by scripts/deploy/deploy.sh);
- one at a time: no order may be pending (not expired) or running, and a
  failed / rolled back update of another node must be resolved first;
- an order not started within UPDATE_ORDER_TTL_MINUTES (default 30) is
  expired. Expiry is computed on read from `expires_at` (primary clock, UTC);
  nothing is written when it passes.

The primary writes `pending` and `cancelled`. The agent never writes the
table: it reports `claim`, `succeeded`, `rolled_back` or `failed` through its
heartbeat (`node_heartbeats.update_order_id` / `update_state`), and the
primary's beacon loop applies each report with a conditional UPDATE
(`apply_update_reports`): claim moves pending (not expired) to `running`,
succeeded / rolled_back move running to that state, failed moves pending or
running to `failed`. A `running` order with no final report after
UPDATE_RUNNING_TIMEOUT_MINUTES (default 120) is set `failed` by the primary,
so a dead agent cannot block every other node.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Deployment, NodeHeartbeat, PrimaryHealth, UpdateOrder
from app.services.node_status import _iso, _positive_int, _utc, build_nodes

DEFAULT_SOAK_MINUTES = 60
DEFAULT_ORDER_TTL_MINUTES = 30
DEFAULT_RUNNING_TIMEOUT_MINUTES = 120

ACTIVE_STATES = ("pending", "running")
FAILED_STATES = ("failed", "rolled_back")
# Latest order of the node (for the target version) -> state shown on the page.
SHOWN_STATE = {
    "pending": "updating",
    "running": "updating",
    "succeeded": "updated",
    "rolled_back": "rolled back",
    "failed": "failed",
    "cancelled": "cancelled",
    "expired": "expired",
}


def soak_seconds() -> int:
    return _positive_int("UPDATE_SOAK_MINUTES", DEFAULT_SOAK_MINUTES) * 60


def order_ttl() -> timedelta:
    return timedelta(
        minutes=_positive_int("UPDATE_ORDER_TTL_MINUTES", DEFAULT_ORDER_TTL_MINUTES)
    )


def running_timeout() -> timedelta:
    return timedelta(
        minutes=_positive_int(
            "UPDATE_RUNNING_TIMEOUT_MINUTES", DEFAULT_RUNNING_TIMEOUT_MINUTES
        )
    )


def naive_utc(now: Optional[datetime] = None) -> datetime:
    """Database datetimes are naive UTC."""
    value = _utc(now) if now else datetime.now(timezone.utc)
    return value.replace(tzinfo=None)


def effective_state(order: Any, now: datetime) -> str:
    """The stored state, with `pending` past its expiry shown as `expired`."""
    if order.state == "pending" and _utc(order.expires_at) <= _utc(now):
        return "expired"
    return order.state


def _primary_of(nodes: list[dict]) -> Optional[dict]:
    """The single primary that is still reporting (not red), if exactly one."""
    live = [n for n in nodes if n["node_role"] == "primary" and n["status"] != "red"]
    return live[0] if len(live) == 1 else None


# ---------------------------------------------------------------- soak ---


async def refresh_primary_health(
    db: AsyncSession, now: Optional[datetime] = None
) -> None:
    """Upsert `primary_health` row 1 (called by the primary's beacon loop).

    Green with the same version keeps `healthy_since`; green on another
    version, or green again after a non-green tick, sets it to now; anything
    else clears it.
    """
    stamp = naive_utc(now)
    rows = (await db.execute(select(NodeHeartbeat))).scalars().all()
    nodes = build_nodes(rows, now=_utc(stamp))
    primary = _primary_of(nodes)
    green = primary is not None and primary["status"] == "green" and primary["version"]
    version = primary["version"] if primary else None

    row = await db.get(PrimaryHealth, 1)
    if row is None:
        row = PrimaryHealth(id=1, version=version, healthy_since=None, updated_at=stamp)
        db.add(row)
    if green:
        if row.healthy_since is None or row.version != version:
            row.healthy_since = stamp
    else:
        row.healthy_since = None
    row.version = version
    row.updated_at = stamp
    await db.commit()


# ------------------------------------------------------------- reports ---


async def apply_update_reports(
    db: AsyncSession, now: Optional[datetime] = None
) -> None:
    """Apply the update agents' reports (#252) and time out dead updates.

    Every transition is a conditional UPDATE matching the order id and the
    reporting node, so a stale or foreign report, a cancel and a claim can
    never both win. Reapplying the same reports changes nothing.
    """
    stamp = naive_utc(now)
    rows = (
        await db.execute(
            select(
                NodeHeartbeat.node_name,
                NodeHeartbeat.update_order_id,
                NodeHeartbeat.update_state,
            ).where(
                NodeHeartbeat.update_order_id.is_not(None),
                NodeHeartbeat.update_state.is_not(None),
            )
        )
    ).all()
    for node, order_id, report in rows:
        where = [UpdateOrder.id == order_id, UpdateOrder.node_name == node]
        if report == "claim":
            where += [UpdateOrder.state == "pending", UpdateOrder.expires_at > stamp]
            target = "running"
        elif report in ("succeeded", "rolled_back"):
            where += [UpdateOrder.state == "running"]
            target = report
        elif report == "failed":
            where += [UpdateOrder.state.in_(ACTIVE_STATES)]
            target = "failed"
        else:
            continue
        await db.execute(
            update(UpdateOrder).where(*where).values(state=target, updated_at=stamp)
        )
    await db.execute(
        update(UpdateOrder)
        .where(
            UpdateOrder.state == "running",
            UpdateOrder.updated_at < stamp - running_timeout(),
        )
        .values(state="failed", updated_at=stamp)
    )
    await db.commit()


# ------------------------------------------------------------- context ---


@dataclass
class UpdateContext:
    now: datetime
    soak: int
    primary: Optional[dict]
    healthy_since: Optional[datetime]
    deployment: Optional[Deployment]
    orders: list[UpdateOrder] = field(default_factory=list)  # oldest first

    @property
    def primary_version(self) -> Optional[str]:
        return self.primary["version"] if self.primary else None

    def state_of(self, order: UpdateOrder) -> str:
        return effective_state(order, self.now)

    @property
    def active(self) -> Optional[UpdateOrder]:
        for order in reversed(self.orders):
            if self.state_of(order) in ACTIVE_STATES:
                return order
        return None

    @property
    def latest(self) -> Optional[UpdateOrder]:
        return self.orders[-1] if self.orders else None

    def latest_for(self, node_name: str) -> Optional[UpdateOrder]:
        for order in reversed(self.orders):
            if order.node_name == node_name:
                return order
        return None

    @property
    def healthy_seconds(self) -> Optional[int]:
        if self.healthy_since is None:
            return None
        return max(0, int((_utc(self.now) - _utc(self.healthy_since)).total_seconds()))


async def load_context(
    db: AsyncSession, nodes: list[dict], now: Optional[datetime] = None
) -> UpdateContext:
    stamp = _utc(now) if now else datetime.now(timezone.utc)
    primary = _primary_of(nodes)
    row = await db.get(PrimaryHealth, 1)
    healthy_since = None
    # The beacon row only counts while the primary is green right now on the
    # version the row was measured for: a stopped beacon loop cannot keep
    # the soak alive.
    if (
        row is not None
        and row.healthy_since is not None
        and primary is not None
        and primary["status"] == "green"
        and primary["version"]
        and row.version == primary["version"]
    ):
        healthy_since = row.healthy_since
    deployment = None
    if primary is not None and primary["version"]:
        deployment = (
            await db.execute(
                select(Deployment)
                .where(
                    Deployment.version == primary["version"],
                    Deployment.result == "deployed",
                )
                .order_by(Deployment.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    orders = (
        (await db.execute(select(UpdateOrder).order_by(UpdateOrder.id))).scalars().all()
    )
    return UpdateContext(
        now=stamp,
        soak=soak_seconds(),
        primary=primary,
        healthy_since=healthy_since,
        deployment=deployment,
        orders=list(orders),
    )


# --------------------------------------------------------------- rules ---


def blocked_reason(node: dict, ctx: UpdateContext) -> Optional[str]:
    """First rule that stops an order for this node, or None when allowed."""
    name = node["node_name"]
    if node["node_role"] != "replica":
        return f"{name} is not a replica"
    if node["status"] == "red":
        return f"{name} has no fresh heartbeat (status red)"
    if ctx.primary is None or not ctx.primary_version:
        return "no primary is reporting a version"
    if not node["version"]:
        return f"{name} does not report its version"
    if node["version"] == ctx.primary_version:
        return f"{name} already runs {ctx.primary_version}"
    if ctx.healthy_since is None:
        return f"the primary is not healthy on {ctx.primary_version}: the soak clock is not running"
    if ctx.healthy_seconds < ctx.soak:
        return (
            f"soak not reached: the primary has been healthy on {ctx.primary_version} "
            f"for {ctx.healthy_seconds // 60} min of the {ctx.soak // 60} min required"
        )
    if ctx.deployment is None:
        return (
            f"no deployment record for {ctx.primary_version}: "
            "deploy the primary with scripts/deploy/deploy.sh first"
        )
    if ctx.deployment.replica_incompatible:
        return (
            f"v{ctx.primary_version} cannot be applied to replicas by an update order: "
            f"{ctx.deployment.replica_incompatible}. "
            "Update each replica by hand: docs/ha-guide.md (manual replica update)."
        )
    active = ctx.active
    if active is not None:
        return (
            f"update order #{active.id} for {active.node_name} is "
            f"{ctx.state_of(active).replace('_', ' ')}: one update at a time"
        )
    latest = ctx.latest
    if (
        latest is not None
        and ctx.state_of(latest) in FAILED_STATES
        and latest.node_name != name
    ):
        return (
            f"the last update, on {latest.node_name}, ended "
            f"{latest.state.replace('_', ' ')}: update {latest.node_name} again "
            "or resolve it before updating other nodes"
        )
    return None


def update_info(node: dict, ctx: UpdateContext) -> Optional[dict]:
    """The `update` object of GET /nodes for one node (None for non-replicas)."""
    if node["node_role"] != "replica":
        return None
    name = node["node_name"]
    primary_version = ctx.primary_version
    shown: Optional[UpdateOrder] = None
    offer = None
    reason: Optional[str] = None

    active = ctx.active
    if active is not None and active.node_name == name:
        state, shown = "updating", active
    elif not primary_version:
        state = "unknown"
        reason = blocked_reason(node, ctx)
    elif node["version"] == primary_version:
        state = "up to date"
    else:
        latest = ctx.latest_for(name)
        if latest is not None and latest.version == primary_version:
            shown = latest
            state = SHOWN_STATE[ctx.state_of(latest)]
        else:
            state = "update available"
        reason = blocked_reason(node, ctx)
        if reason is None and ctx.deployment is not None:
            offer = {
                "version": primary_version,
                "tag": ctx.deployment.tag,
                "commit_sha": ctx.deployment.commit_sha,
            }

    return {
        "state": state,
        "target_version": shown.version if shown else primary_version,
        "order_id": shown.id if shown else None,
        "order_state": ctx.state_of(shown) if shown else None,
        "authorized_by": shown.authorized_by if shown else None,
        "authorized_at": _iso(shown.authorized_at) if shown else None,
        "expires_at": _iso(shown.expires_at) if shown else None,
        "offer": offer,
        "blocked_reason": reason,
    }


def primary_health_info(ctx: UpdateContext) -> dict:
    return {
        "version": ctx.primary_version,
        "healthy_since": _iso(ctx.healthy_since) if ctx.healthy_since else None,
        "healthy_seconds": ctx.healthy_seconds,
        "soak_seconds": ctx.soak,
    }


def order_dict(order: UpdateOrder, now: datetime) -> dict:
    return {
        "id": order.id,
        "node_name": order.node_name,
        "version": order.version,
        "tag": order.tag,
        "commit_sha": order.commit_sha,
        "authorized_by": order.authorized_by,
        "authorized_at": _iso(order.authorized_at),
        "expires_at": _iso(order.expires_at),
        "state": effective_state(order, now),
    }
