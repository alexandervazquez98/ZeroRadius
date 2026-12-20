"""
Nodes router (#158): view of the HA nodes and their last heartbeat.
Topology changes are never made from the panel. Version updates are not
topology changes: a superadmin may authorize updating one replica to the
primary's release (#251); the rules live in app.services.update_orders.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limiter import limiter
from app.core.rbac import Role, require_roles
from app.core.security import verify_password
from app.db.session import get_db
from app.models.models import AdminUser, NodeHeartbeat, PrimaryHealth, UpdateOrder
from app.schemas.schemas import (
    NodesResponse,
    UpdateOrderPasswordRequest,
    UpdateOrderResponse,
)
from app.services.audit import log_audit
from app.services.node_status import build_nodes, list_nodes
from app.services.update_orders import (
    blocked_reason,
    effective_state,
    load_context,
    naive_utc,
    order_dict,
    order_ttl,
)

router = APIRouter(prefix="/nodes", tags=["nodes"])


@router.get("", response_model=NodesResponse)
@limiter.limit("60/minute")
async def get_nodes(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.ADMIN, Role.SUPERADMIN),
):
    """
    One entry per node that sent a heartbeat, with `status` (green / yellow /
    red) and `reasons`, plus the thresholds used. Replicas also carry
    `update` (state, target version, order, offer or the reason none is
    offered, #251) and the response carries `primary_health` (the soak clock).
    Requires admin or superadmin.
    """
    return await list_nodes(db)


def _check_password(user: AdminUser, password: str) -> None:
    if not verify_password(password, user.hashed_password):
        raise HTTPException(status_code=403, detail="Incorrect password")


def _audit_value(order: UpdateOrder) -> dict:
    return {
        "order_id": order.id,
        "node": order.node_name,
        "version": order.version,
        "tag": order.tag,
        "sha": order.commit_sha,
    }


@router.post(
    "/update-orders/{order_id}/cancel",
    response_model=UpdateOrderResponse,
)
@limiter.limit("10/minute")
async def cancel_update_order(
    request: Request,
    order_id: int,
    body: UpdateOrderPasswordRequest,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """Cancel a pending update order. Superadmin only, password re-entry."""
    _check_password(current_user, body.password)
    await _end_auth_transaction(db)
    # Locked: the #252 agent may be moving the same order to running.
    order = await db.get(UpdateOrder, order_id, with_for_update=True)
    if order is None:
        raise HTTPException(status_code=404, detail="Update order not found")
    now = naive_utc()
    state = effective_state(order, now)
    if state != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"Only a pending order can be cancelled; this one is {state.replace('_', ' ')}",
        )
    order.state = "cancelled"
    order.updated_at = now
    await log_audit(
        db,
        admin_user=current_user.username,
        action="update_order_cancel",
        table_affected="update_orders",
        target_user=order.node_name,
        new_value=_audit_value(order),
        commit=False,
    )
    await db.commit()
    return order_dict(order, now)


async def _end_auth_transaction(db: AsyncSession) -> None:
    """
    End the read-only transaction the token lookup started. On MariaDB
    (REPEATABLE READ) its first read fixed the snapshot: a lock taken later
    waits for a concurrent authorization, but plain reads after it would
    still see the snapshot from before that authorization committed. After
    this, every read starts a snapshot that follows the lock. Commit, not
    rollback: nothing was written, and with expire_on_commit=False the
    loaded current user stays usable (a rollback would expire it).
    """
    await db.commit()


@router.post(
    "/{node_name}/update-orders",
    response_model=UpdateOrderResponse,
    status_code=201,
)
@limiter.limit("10/minute")
async def authorize_update_order(
    request: Request,
    node_name: str,
    body: UpdateOrderPasswordRequest,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """
    Authorize updating one replica to the primary's running release.
    Superadmin only, password re-entry. Refused with 409 and the rule that
    failed (soak, one update at a time, freshness, version, deployment
    record); see app.services.update_orders.
    """
    _check_password(current_user, body.password)
    await _end_auth_transaction(db)
    # Serialize concurrent authorizations on the soak row (no-op on SQLite).
    await db.execute(
        select(PrimaryHealth).where(PrimaryHealth.id == 1).with_for_update()
    )
    rows = (await db.execute(select(NodeHeartbeat))).scalars().all()
    nodes = build_nodes(rows)
    node = next((n for n in nodes if n["node_name"] == node_name), None)
    if node is None:
        raise HTTPException(status_code=404, detail=f"Node {node_name} not found")
    ctx = await load_context(db, nodes)
    reason = blocked_reason(node, ctx)
    if reason:
        raise HTTPException(status_code=409, detail=reason[:1].upper() + reason[1:])
    now = naive_utc()
    order = UpdateOrder(
        node_name=node_name,
        version=ctx.primary_version,
        tag=ctx.deployment.tag,
        commit_sha=ctx.deployment.commit_sha,
        authorized_by=current_user.username,
        authorized_at=now,
        expires_at=now + order_ttl(),
        state="pending",
        updated_at=now,
    )
    db.add(order)
    await db.flush()
    await log_audit(
        db,
        admin_user=current_user.username,
        action="update_order_authorize",
        table_affected="update_orders",
        target_user=node_name,
        new_value=_audit_value(order),
        commit=False,
    )
    await db.commit()
    return order_dict(order, now)
