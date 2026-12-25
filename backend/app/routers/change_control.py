"""
Change control router (#272): change records and the config commits they cover.

Module ``change_control``: every route answers 404 while it is disabled.
Admins write; auditors only read.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Literal, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import (
    AdminUser,
    ChangeCheckpoint,
    ChangeRecord,
    ChangeRecordNas,
    ConfigCommit,
    Nas,
    NasManagement,
)
from app.routers.device_access import ADMINS, contains
from app.schemas.schemas import (
    ChangeCheckpointOut,
    ChangeDeviceOut,
    ChangeRecordCreate,
    ChangeRecordList,
    ChangeRecordOut,
    ChangeReport,
    CheckpointRequest,
    CommitLinkRequest,
    ConfigCommitList,
    ConfigCommitOut,
)
from app.services import change_author, change_control, checkpoints, oxidized
from app.services.audit import log_audit
from app.services.config_history import nas_label
from app.services.modules import require_module
from app.services.update_orders import naive_utc

READERS = (*ADMINS, Role.AUDITOR)

router = APIRouter(
    prefix="/changes",
    tags=["change-control"],
    dependencies=[require_module("change_control")],
)


async def _records_out(db: AsyncSession, records: Sequence[ChangeRecord]) -> list[ChangeRecordOut]:
    ids = [r.id for r in records]
    starts = {r.id: r.window_start for r in records}
    taken: dict[int, dict[str, ChangeCheckpointOut]] = defaultdict(dict)
    for point, change_id in (
        await db.execute(
            select(ChangeCheckpoint, ChangeRecordNas.change_id)
            .join(ChangeRecordNas, ChangeRecordNas.id == ChangeCheckpoint.change_nas_id)
            .where(ChangeRecordNas.change_id.in_(ids))
        )
    ).tuples():
        taken[point.change_nas_id][point.phase] = ChangeCheckpointOut(
            state=point.state,
            requested_by=point.requested_by,
            requested_at=point.requested_at,
            finished_at=point.finished_at,
            commit=point.commit,
            error=point.error,
            late=point.phase == "before"
            and change_control.is_late(point.finished_at or point.requested_at, starts[change_id]),
        )
    devices: dict[int, list[ChangeDeviceOut]] = defaultdict(list)
    for row in (
        await db.execute(
            select(ChangeRecordNas).where(ChangeRecordNas.change_id.in_(ids)).order_by(ChangeRecordNas.nas_name)
        )
    ).scalars():
        devices[row.change_id].append(
            ChangeDeviceOut(nas_id=row.nas_id, nas_name=row.nas_name, **taken[row.id])
        )
    counts = dict(
        (
            await db.execute(
                select(ConfigCommit.change_id, func.count())
                .where(ConfigCommit.change_id.in_(ids))
                .group_by(ConfigCommit.change_id)
            )
        ).tuples().all()
    )
    return [
        ChangeRecordOut(
            id=r.id,
            type=r.type,
            reason=r.reason,
            ticket=r.ticket,
            window_start=r.window_start,
            window_end=r.window_end,
            created_by=r.created_by,
            created_at=r.created_at,
            cancelled_by=r.cancelled_by,
            cancelled_at=r.cancelled_at,
            late=change_control.is_late(r.created_at, r.window_start),
            devices=devices[r.id],
            commit_count=counts.get(r.id, 0),
        )
        for r in records
    ]


@router.get("", response_model=ChangeRecordList)
async def list_changes(
    q: Optional[str] = Query(None, max_length=128),
    nas_id: Optional[int] = None,
    active: Optional[bool] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Change records, latest window first. ``q`` searches reason, ticket,
    type, author and NAS name; ``active`` false keeps the cancelled ones."""
    base = select(ChangeRecord)
    if nas_id is not None:
        base = base.where(
            ChangeRecord.id.in_(select(ChangeRecordNas.change_id).where(ChangeRecordNas.nas_id == nas_id))
        )
    if active is not None:
        base = base.where(
            ChangeRecord.cancelled_at.is_(None) if active else ChangeRecord.cancelled_at.is_not(None)
        )
    if q and q.strip():
        text = q.strip()
        columns = (ChangeRecord.reason, ChangeRecord.ticket, ChangeRecord.type, ChangeRecord.created_by)
        in_devices = select(ChangeRecordNas.change_id).where(or_(*contains(text, (ChangeRecordNas.nas_name,))))
        base = base.where(or_(*contains(text, columns), ChangeRecord.id.in_(in_devices)))
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    records = (
        await db.execute(
            base.order_by(ChangeRecord.window_start.desc(), ChangeRecord.id.desc()).offset(skip).limit(limit)
        )
    ).scalars().all()
    return ChangeRecordList(items=await _records_out(db, records), total=total)


@router.post("", response_model=ChangeRecordOut, status_code=201)
async def create_change(
    body: ChangeRecordCreate,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Record a change. Only an emergency can be recorded once it started."""
    now = naive_utc()
    if body.type != "emergency" and change_control.is_late(now, body.window_start):
        raise HTTPException(status_code=422, detail="Only an emergency change can be recorded after it started")
    nas_ids = set(body.nas_ids)
    devices = (await db.execute(select(Nas).where(Nas.id.in_(nas_ids)))).scalars().all()
    if len(devices) != len(nas_ids):
        raise HTTPException(status_code=422, detail="Unknown NAS")
    record = ChangeRecord(
        **body.model_dump(exclude={"nas_ids"}), created_by=current_user.username, created_at=now
    )
    db.add(record)
    await db.flush()
    db.add_all(ChangeRecordNas(change_id=record.id, nas_id=n.id, nas_name=nas_label(n)) for n in devices)
    await log_audit(
        db,
        admin_user=current_user.username,
        action="change_create",
        table_affected="change_records",
        target_user=str(record.id),
        new_value={**body.model_dump(mode="json"), "nas_ids": sorted(nas_ids)},
        commit=False,
    )
    await db.commit()
    await change_control.reconcile_record(db, record.id)
    await db.refresh(record)
    return (await _records_out(db, [record]))[0]


@router.post("/{change_id}/cancel", response_model=ChangeRecordOut)
async def cancel_change(
    change_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Cancel a record. Its commits go to another record that covers them, or
    become unregistered."""
    await change_control.lock_links(db)
    record = await db.get(ChangeRecord, change_id, with_for_update=True)
    if record is None:
        raise HTTPException(status_code=404, detail="Change record not found")
    if record.cancelled_at is not None:
        raise HTTPException(status_code=409, detail="The change record is already cancelled")
    record.cancelled_at = naive_utc()
    record.cancelled_by = current_user.username
    released = await change_control.release_commits(db, change_id)
    await log_audit(
        db,
        admin_user=current_user.username,
        action="change_cancel",
        table_affected="change_records",
        target_user=str(change_id),
        new_value={"unlinked_commits": [c.commit for c in released]},
        commit=False,
    )
    await db.commit()
    await change_control.reconcile(db, released)
    await db.refresh(record)
    return (await _records_out(db, [record]))[0]


@router.post("/{change_id}/checkpoints", response_model=ChangeRecordOut, status_code=202)
async def take_checkpoints(
    change_id: int,
    body: CheckpointRequest,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Back up the NAS of a record now and keep the version each one has (#357).

    The answer only says what was asked; the result arrives with the run. A NAS
    that cannot be backed up gets a failed checkpoint with the reason."""
    # One request at a time per record: each NAS has one checkpoint per phase.
    record = await db.get(ChangeRecord, change_id, with_for_update=True)
    if record is None:
        raise HTTPException(status_code=404, detail="Change record not found")
    if record.cancelled_at is not None:
        raise HTTPException(status_code=409, detail="The change record is cancelled")
    rows = (
        await db.execute(
            select(ChangeRecordNas, NasManagement, ChangeCheckpoint)
            .outerjoin(NasManagement, NasManagement.nas_id == ChangeRecordNas.nas_id)
            .outerjoin(
                ChangeCheckpoint,
                and_(ChangeCheckpoint.change_nas_id == ChangeRecordNas.id, ChangeCheckpoint.phase == body.phase),
            )
            .where(ChangeRecordNas.change_id == change_id, ChangeRecordNas.nas_id.is_not(None))
            .order_by(ChangeRecordNas.nas_name)
        )
    ).tuples().all()
    if body.nas_ids is None:
        rows = [r for r in rows if r[2] is None or r[2].state == "failed"]
    else:
        wanted = set(body.nas_ids)
        rows = [r for r in rows if r[0].nas_id in wanted]
        if len(rows) != len(wanted):
            raise HTTPException(status_code=422, detail="The change record does not include this NAS")
        if body.phase == "before" and any(r[2] is not None and r[2].state == "ok" for r in rows):
            raise HTTPException(status_code=409, detail="The checkpoint before the change is already taken")
    if await asyncio.to_thread(oxidized.container_state) != "running":
        raise HTTPException(status_code=503, detail=oxidized.NOT_RUNNING)
    now = naive_utc()
    pending: dict[int, ChangeCheckpoint] = {}
    for device, mgmt, point in rows:
        if point is None:
            point = ChangeCheckpoint(change_nas_id=device.id, phase=body.phase)
            db.add(point)
        refusal = oxidized.backup_refusal(mgmt)
        point.state = "failed" if refusal else "pending"
        point.error = refusal
        point.requested_by = current_user.username
        point.requested_at = now
        point.finished_at = now if refusal else None
        point.commit = point.run = None
        if not refusal:
            pending[device.nas_id] = point
    await log_audit(
        db,
        admin_user=current_user.username,
        action="change_checkpoint",
        table_affected="change_checkpoints",
        target_user=str(change_id),
        new_value={"phase": body.phase, "nas": [device.nas_name for device, _, _ in rows]},
        commit=False,
    )
    # Stored before asking: the result may arrive before the answer.
    await db.commit()
    refused = await asyncio.to_thread(checkpoints.ask_all, list(pending))
    for nas_id, reason in refused.items():
        await db.execute(
            update(ChangeCheckpoint)
            .where(
                ChangeCheckpoint.id == pending[nas_id].id,
                ChangeCheckpoint.state == "pending",
                ChangeCheckpoint.requested_at == now,
            )
            .values(state="failed", error=reason, finished_at=naive_utc())
            .execution_options(synchronize_session=False)
        )
    if refused:
        await db.commit()
    db.expire_all()
    record = await db.get(ChangeRecord, change_id)
    return (await _records_out(db, [record]))[0]


@router.get("/report", response_model=ChangeReport)
async def change_report(
    weeks: int = Query(12, ge=1, le=52),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Share of the configuration changes of each week that have a record."""
    return ChangeReport(
        target_percent=change_control.TARGET_PERCENT,
        weeks=await change_control.weekly_report(db, weeks, naive_utc()),
    )


@router.get("/commits", response_model=ConfigCommitList)
async def list_commits(
    registered: Optional[bool] = None,
    change_id: Optional[int] = None,
    author: Optional[Literal["automatic", "user", "ai"]] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Configuration changes stored while the module is enabled, newest first.
    ``author`` keeps those with at least one author of that type."""
    base = select(ConfigCommit)
    if registered is not None:
        base = base.where(
            ConfigCommit.change_id.is_not(None) if registered else ConfigCommit.change_id.is_(None)
        )
    if change_id is not None:
        base = base.where(ConfigCommit.change_id == change_id)
    if author is not None:
        base = base.where(change_author.has_type(author))
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    rows = (
        await db.execute(
            base.order_by(ConfigCommit.committed_at.desc(), ConfigCommit.id.desc()).offset(skip).limit(limit)
        )
    ).scalars().all()
    return ConfigCommitList(items=[ConfigCommitOut.model_validate(r) for r in rows], total=total)


@router.post("/commits/{commit_id}/link", response_model=ConfigCommitOut)
async def link_commit(
    commit_id: int,
    body: CommitLinkRequest,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Link a commit by hand to a record of the same NAS, whatever its window."""
    await change_control.lock_links(db)
    record = await db.get(ChangeRecord, body.change_id, with_for_update=True)
    commit = await db.get(ConfigCommit, commit_id, with_for_update=True)
    if commit is None:
        raise HTTPException(status_code=404, detail="Commit not found")
    if record is None:
        raise HTTPException(status_code=404, detail="Change record not found")
    if record.cancelled_at is not None:
        raise HTTPException(status_code=409, detail="The change record is cancelled")
    included = commit.nas_id is not None and await db.scalar(
        select(ChangeRecordNas.id).where(
            ChangeRecordNas.change_id == record.id, ChangeRecordNas.nas_id == commit.nas_id
        )
    )
    if not included:
        raise HTTPException(status_code=422, detail="The change record does not include this NAS")
    previous = commit.change_id
    commit.change_id = record.id
    commit.linked_by = current_user.username
    await log_audit(
        db,
        admin_user=current_user.username,
        action="change_link",
        table_affected="config_commits",
        target_user=commit.nas_name,
        old_value={"change_id": previous},
        new_value={"change_id": record.id, "commit": commit.commit},
        commit=False,
    )
    await db.commit()
    await db.refresh(commit)
    return ConfigCommitOut.model_validate(commit)
