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
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import AdminUser, AutomationRun, Nas, NasManagement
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
    return run


@router.get("/runs", response_model=RunList)
async def list_runs(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Run records, newest first (without the output)."""
    total = (await db.execute(select(func.count(AutomationRun.id)))).scalar_one()
    rows = (
        await db.execute(
            select(AutomationRun).order_by(AutomationRun.id.desc()).offset(skip).limit(limit)
        )
    ).scalars().all()
    return {"total": total, "items": rows}


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    run = await db.get(AutomationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return run
