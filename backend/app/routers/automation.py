"""
Automation engine router (#274): request Ansible runs and read their records.

Runs are executed by the primary's worker (``app.services.ansible_engine``).
The whole router is hidden (404) while the ``credential_rotation`` module is
disabled. A run record never holds credentials.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import AdminUser, AutomationRun, Nas, NasManagement
from app.routers.device_access import contains
from app.services import ansible_engine
from app.services.audit import log_audit
from app.services.modules import require_module, should_run_module_workers
from app.services.update_orders import naive_utc

READERS = (Role.ADMIN, Role.SUPERADMIN, Role.AUDITOR)

router = APIRouter(
    prefix="/automation",
    tags=["automation"],
    dependencies=[require_module("credential_rotation")],
)


class RunRequest(BaseModel):
    playbook: str = Field(..., max_length=64)
    nas_ids: list[int] = Field(..., min_length=1, max_length=100)
    purpose: str = Field(..., min_length=1, max_length=200)


class RunOut(BaseModel):
    id: int
    run_uuid: str
    playbook: str
    purpose: str
    requested_by: str
    state: str
    target_nas_ids: list[int]
    # Device names in the order of target_nas_ids.
    target_names: list[str] = []
    host_results: Optional[list[dict]] = None
    error: Optional[str] = None
    created_at: datetime.datetime
    started_at: Optional[datetime.datetime] = None
    finished_at: Optional[datetime.datetime] = None

    model_config = {"from_attributes": True}


class RunDetail(RunOut):
    output: Optional[str] = None


class RunList(BaseModel):
    total: int
    items: list[RunOut]


async def _with_names(db: AsyncSession, runs: list[AutomationRun], schema: type[RunOut]) -> list[RunOut]:
    """Runs with the current name of each device; a deleted one keeps the name of its result."""
    ids = {i for run in runs for i in run.target_nas_ids}
    rows = await db.execute(select(Nas.id, Nas.shortname, Nas.nasname).where(Nas.id.in_(ids)))
    names = {nas_id: shortname or nasname for nas_id, shortname, nasname in rows.all()}
    out = []
    for run in runs:
        recorded = {h.get("nas_id"): h.get("name") for h in run.host_results or []}
        item = schema.model_validate(run)
        item.target_names = [
            names.get(i) or recorded.get(i) or f"NAS {i} (deleted)" for i in run.target_nas_ids
        ]
        out.append(item)
    return out


async def _search(db: AsyncSession, q: str):
    """Runs whose own fields match, or that targeted a NAS whose name or address does."""
    if q.startswith("#") and q[1:].isdecimal():
        return AutomationRun.id == int(q[1:])
    matches = contains(
        q, (AutomationRun.playbook, AutomationRun.purpose, AutomationRun.requested_by, AutomationRun.state)
    )
    nas_ids = set(
        (await db.execute(select(Nas.id).where(or_(*contains(q, (Nas.shortname, Nas.nasname)))))).scalars()
    )
    if nas_ids:
        # Targets are a JSON list: compared here, the same on every database.
        rows = await db.execute(select(AutomationRun.id, AutomationRun.target_nas_ids))
        matches.append(AutomationRun.id.in_([i for i, targets in rows.all() if nas_ids.intersection(targets)]))
    return or_(*matches)


@router.post("/runs", response_model=RunDetail, status_code=201)
async def create_run(
    body: RunRequest,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """Queue a playbook run on the selected NAS (primary node only)."""
    if not should_run_module_workers():
        raise HTTPException(status_code=409, detail="Automation runs only on the primary node")
    if body.playbook not in ansible_engine.GENERIC_PLAYBOOKS:
        raise HTTPException(status_code=422, detail=f"Unknown playbook: {body.playbook[:64]}")
    nas_ids = list(dict.fromkeys(body.nas_ids))
    known = set((await db.execute(select(Nas.id).where(Nas.id.in_(nas_ids)))).scalars())
    if missing := [i for i in nas_ids if i not in known]:
        raise HTTPException(status_code=422, detail=f"Unknown NAS: {missing}")
    managed = set(
        (
            await db.execute(
                select(NasManagement.nas_id).where(
                    NasManagement.nas_id.in_(nas_ids),
                    NasManagement.credential_profile_id.is_not(None),
                )
            )
        ).scalars()
    )
    if unmanaged := [i for i in nas_ids if i not in managed]:
        raise HTTPException(
            status_code=422, detail=f"NAS without management data or credentials: {unmanaged}"
        )

    run = AutomationRun(
        run_uuid=str(uuid.uuid4()),
        playbook=body.playbook,
        purpose=body.purpose.strip(),
        requested_by=current_user.username,
        state="pending",
        target_nas_ids=nas_ids,
        created_at=naive_utc(datetime.datetime.now(datetime.timezone.utc)),
    )
    db.add(run)
    await db.flush()
    await log_audit(
        db,
        admin_user=current_user.username,
        action="automation_run_request",
        table_affected="automation_runs",
        target_user=run.run_uuid,
        new_value={"playbook": run.playbook, "nas_ids": nas_ids, "purpose": run.purpose},
        commit=False,
    )
    await db.commit()
    return (await _with_names(db, [run], RunDetail))[0]


@router.get("/runs", response_model=RunList)
async def list_runs(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    q: Optional[str] = Query(None, max_length=128),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Run records, newest first (without the output). ``q`` searches the devices,
    playbook, purpose, requester and state; ``#7`` is run 7."""
    count, stmt = select(func.count(AutomationRun.id)), select(AutomationRun)
    if q and q.strip():
        where = await _search(db, q.strip())
        count, stmt = count.where(where), stmt.where(where)
    total = (await db.execute(count)).scalar_one()
    rows = (
        await db.execute(stmt.order_by(AutomationRun.id.desc()).offset(skip).limit(limit))
    ).scalars().all()
    return {"total": total, "items": await _with_names(db, list(rows), RunOut)}


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    run = await db.get(AutomationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return (await _with_names(db, [run], RunDetail))[0]
