"""
Config backup router (#266).

``/internal/oxidized/*`` serves the Oxidized container only: its node source
(``http`` source) and its run results (``exec`` hook). They need the
``X-ZR-Oxidized-Token`` header and a request from the Oxidized container, and
are never published by the panel's proxy. ``/config-backup/status`` is the
panel's view of the last backup per NAS.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Query, Request, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import (
    AdminUser,
    CredentialProfile,
    Nas,
    NasBackupStatus,
    NasCategory,
    NasManagement,
)
from app.schemas.schemas import BackupStatusList, BackupStatusOut
from app.services import oxidized
from app.services.audit import log_audit
from app.services.device_access import (
    DEFAULT_PORTS,
    effective_mgmt_ip,
    redact_credentials,
)
from app.services.modules import require_module
from app.services.update_orders import naive_utc
from app.services.vault import get_vault

logger = logging.getLogger(__name__)

STALE_AFTER_HOURS = 24
ACTOR = "oxidized"
EVENTS = {"node_success", "node_fail", "post_store"}


def _require_oxidized(
    request: Request, x_zr_oxidized_token: Optional[str] = Header(default=None)
) -> None:
    if not oxidized.token_matches(x_zr_oxidized_token):
        raise HTTPException(status_code=401, detail="Unauthorized")
    client = request.client.host if request.client else None
    if client not in oxidized.oxidized_addresses():
        raise HTTPException(status_code=403, detail="Forbidden")


internal = APIRouter(
    prefix="/internal/oxidized",
    tags=["config-backup"],
    include_in_schema=False,
    dependencies=[require_module("config_backup"), Depends(_require_oxidized)],
)


@internal.get("/nodes")
async def oxidized_nodes(response: Response, db: AsyncSession = Depends(get_db)):
    """Oxidized ``http`` source: one entry per NAS to back up, with credentials."""
    vault = get_vault()
    nodes = []
    for nas, mgmt, profile in (await db.execute(oxidized.eligible_nodes())).all():
        ip = effective_mgmt_ip(nas, mgmt)
        if ip is None:
            continue
        node = {
            "name": oxidized.node_name(nas.id),
            "ip": ip,
            "model": mgmt.model,
            "input": mgmt.protocol,
            "username": vault.decrypt(profile.username_enc),
            "password": vault.decrypt(profile.password_enc),
            f"{mgmt.protocol}_port": mgmt.port or DEFAULT_PORTS[mgmt.protocol],
        }
        if profile.enable_secret_enc:
            node["enable"] = vault.decrypt(profile.enable_secret_enc)
        nodes.append(node)
    await log_audit(
        db,
        admin_user=ACTOR,
        action="credential_read",
        table_affected="credential_profiles",
        target_user=ACTOR,
        new_value={"nas_count": len(nodes), "purpose": "config backup node list"},
    )
    response.headers["Cache-Control"] = "no-store"
    return nodes


async def _status_row(db: AsyncSession, nas_id: int) -> NasBackupStatus:
    """The NAS's status row, locked. Oxidized sends node_success and
    post_store at the same time, so two requests may both try to create it."""
    if await db.get(NasBackupStatus, nas_id) is None:
        try:
            async with db.begin_nested():
                db.add(NasBackupStatus(nas_id=nas_id))
        except IntegrityError:
            pass  # created by the concurrent request
    return (
        await db.execute(
            select(NasBackupStatus)
            .where(NasBackupStatus.nas_id == nas_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


@internal.post("/events", status_code=204)
async def oxidized_event(
    node: str = Form(...),
    event: str = Form(...),
    status: Optional[str] = Form(None),
    err_type: Optional[str] = Form(None),
    err_reason: Optional[str] = Form(None),
    commitref: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
):
    """Oxidized ``exec`` hook: record the result of one node's run."""
    if event not in EVENTS:
        raise HTTPException(status_code=422, detail=f"Unknown event: {event[:32]}")
    nas_id = oxidized.nas_id_of(node)
    if nas_id is None or await db.get(Nas, nas_id) is None:
        raise HTTPException(status_code=404, detail="Unknown node")
    row = await _status_row(db, nas_id)
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    if event == "node_success":
        row.last_status = "ok"
        row.last_attempt_at = now
        row.last_success_at = now
        row.last_error = None
    elif event == "node_fail":
        row.last_status = "failed"
        row.last_attempt_at = now
        text = ": ".join(p for p in (err_type, err_reason) if p) or "Backup failed"
        row.last_error = (await redact_credentials(db, nas_id, text))[:255]
    else:  # post_store: the config changed and was committed
        if commitref:
            row.last_commit = commitref[:64]
    await db.commit()
    return Response(status_code=204)


panel = APIRouter(
    prefix="/config-backup",
    tags=["config-backup"],
    dependencies=[require_module("config_backup")],
)


@panel.get("/status", response_model=BackupStatusList)
async def backup_status(
    category_id: Optional[int] = None,
    stale: Optional[bool] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.ADMIN, Role.SUPERADMIN),
):
    """Last backup of every NAS with backups enabled; ``stale`` after 24 h."""
    cutoff = naive_utc(
        datetime.datetime.now(datetime.timezone.utc)
        - datetime.timedelta(hours=STALE_AFTER_HOURS)
    )
    is_stale = or_(NasBackupStatus.last_success_at.is_(None), NasBackupStatus.last_success_at < cutoff)
    base = (
        select(Nas, NasManagement, NasBackupStatus, NasCategory.name)
        .join(NasManagement, NasManagement.nas_id == Nas.id)
        .outerjoin(NasBackupStatus, NasBackupStatus.nas_id == Nas.id)
        .outerjoin(NasCategory, NasCategory.id == Nas.category_id)
        .where(NasManagement.backup_enabled.is_(True))
    )
    if category_id is not None:
        base = base.where(Nas.category_id == category_id)
    stale_count = (
        await db.execute(select(func.count()).select_from(base.where(is_stale).subquery()))
    ).scalar_one()
    if stale is True:
        base = base.where(is_stale)
    elif stale is False:
        base = base.where(and_(NasBackupStatus.last_success_at.is_not(None), ~is_stale))
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    rows = (await db.execute(base.order_by(Nas.nasname, Nas.id).offset(skip).limit(limit))).all()
    items = []
    for nas, mgmt, st, category in rows:
        last_success = st.last_success_at if st else None
        items.append(
            BackupStatusOut(
                nas_id=nas.id,
                nasname=nas.nasname,
                shortname=nas.shortname,
                category_name=category,
                backup_enabled=mgmt.backup_enabled,
                has_credentials=mgmt.credential_profile_id is not None,
                last_attempt_at=st.last_attempt_at if st else None,
                last_success_at=last_success,
                last_status=st.last_status if st else None,
                last_error=st.last_error if st else None,
                last_commit=st.last_commit if st else None,
                stale=last_success is None or last_success < cutoff,
            )
        )
    service = await asyncio.to_thread(oxidized.container_state)
    return BackupStatusList(
        items=items,
        total=total,
        stale_count=stale_count,
        stale_after_hours=STALE_AFTER_HOURS,
        service=service,
    )
