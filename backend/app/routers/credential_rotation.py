"""
Credential rotation router (#270): local emergency accounts of the NAS.

Staff with a dedicated role reveal the account (audited); the first reveal
schedules its rotation 8 hours later. A superadmin rotates many devices with a
dry run followed by an explicit confirmation. Jobs are executed by the
primary's worker (``app.services.credential_rotation``). No list ever holds a
secret. The router is hidden (404) while the ``credential_rotation`` module is
disabled.
"""

from __future__ import annotations

import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import (
    AdminUser,
    CredentialRotationJob,
    Nas,
    NasCategory,
    NasLocalAccount,
    NasManagement,
    NasSecretRotation,
)
from app.services import ansible_engine, radius_secret_rotation
from app.services.audit import log_audit
from app.services.credential_rotation import (
    DEFAULT_RATE_SECONDS,
    REVEAL_ROTATE_AFTER,
    supported_nas_ids,
)
from app.services.modules import require_module, should_run_module_workers
from app.services.update_orders import naive_utc
from app.services.vault import get_vault

READERS = (Role.ADMIN, Role.SUPERADMIN, Role.HELPDESK, Role.AUDITOR)
REVEALERS = (Role.ADMIN, Role.SUPERADMIN, Role.HELPDESK)
PRIMARY_ONLY = "Credential rotation runs only on the primary node"

router = APIRouter(
    prefix="/credential-rotation",
    tags=["credential-rotation"],
    dependencies=[require_module("credential_rotation")],
)


def _now() -> datetime.datetime:
    return naive_utc(datetime.datetime.now(datetime.timezone.utc))


class AccountOut(BaseModel):
    nas_id: int
    name: str
    nasname: str
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    platform: str
    supported: bool
    state: str
    generation: int
    last_rotated_at: Optional[datetime.datetime] = None
    first_revealed_at: Optional[datetime.datetime] = None
    rotate_due_at: Optional[datetime.datetime] = None
    last_error: Optional[str] = None


class RevealOut(BaseModel):
    nas_id: int
    username: str
    password: str
    rotate_due_at: datetime.datetime


class JobRequest(BaseModel):
    scope: Literal["all", "category", "nas"]
    category_id: Optional[int] = None
    nas_ids: Optional[list[int]] = Field(None, max_length=500)
    rate_seconds: int = Field(DEFAULT_RATE_SECONDS, ge=0, le=3600)
    target: Literal["local_account", "radius_secret"] = "local_account"


class RadiusSecretOut(BaseModel):
    nas_id: int
    name: str
    nasname: str
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    platform: Optional[str] = None
    eligible: bool
    reason: Optional[str] = None
    state: str
    last_rotated_at: Optional[datetime.datetime] = None
    last_error: Optional[str] = None


class JobOut(BaseModel):
    id: int
    kind: str
    scope: str
    target: str = "local_account"
    category_id: Optional[int] = None
    nas_ids: list[int]
    rate_seconds: int
    state: str
    results: Optional[list[dict]] = None
    requested_by: str
    dry_run_job_id: Optional[int] = None
    error: Optional[str] = None
    created_at: datetime.datetime
    started_at: Optional[datetime.datetime] = None
    finished_at: Optional[datetime.datetime] = None

    model_config = {"from_attributes": True}


class JobList(BaseModel):
    total: int
    items: list[JobOut]


@router.get("/accounts", response_model=list[AccountOut])
async def list_accounts(
    category_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """State of the local account of every managed NAS (never a secret)."""
    query = (
        select(Nas, NasManagement, NasCategory.name, NasLocalAccount)
        .join(NasManagement, NasManagement.nas_id == Nas.id)
        .outerjoin(NasCategory, NasCategory.id == Nas.category_id)
        .outerjoin(NasLocalAccount, NasLocalAccount.nas_id == Nas.id)
        .order_by(Nas.id)
    )
    if category_id is not None:
        query = query.where(Nas.category_id == category_id)
    items = []
    for nas, mgmt, category_name, account in (await db.execute(query)).all():
        items.append(
            AccountOut(
                nas_id=nas.id,
                name=nas.shortname or nas.nasname,
                nasname=nas.nasname,
                category_id=nas.category_id,
                category_name=category_name,
                platform=mgmt.model,
                supported=mgmt.credential_profile_id is not None
                and ansible_engine.platform_of(mgmt.model) is not None,
                state=account.state if account is not None else "none",
                generation=account.generation if account is not None else 0,
                last_rotated_at=account.last_rotated_at if account is not None else None,
                first_revealed_at=account.first_revealed_at if account is not None else None,
                rotate_due_at=account.rotate_due_at if account is not None else None,
                last_error=account.last_error if account is not None else None,
            )
        )
    return items


@router.get("/radius-secrets", response_model=list[RadiusSecretOut])
async def list_radius_secrets(
    category_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Eligibility and rotation state of the RADIUS secret of every NAS (never a secret)."""
    query = (
        select(Nas, NasManagement, NasCategory.name, NasSecretRotation)
        .outerjoin(NasManagement, NasManagement.nas_id == Nas.id)
        .outerjoin(NasCategory, NasCategory.id == Nas.category_id)
        .outerjoin(NasSecretRotation, NasSecretRotation.nas_id == Nas.id)
        .order_by(Nas.id)
    )
    if category_id is not None:
        query = query.where(Nas.category_id == category_id)
    problem = radius_secret_rotation.radius_servers()[1]
    items = []
    for nas, mgmt, category_name, rotation in (await db.execute(query)).all():
        reason = radius_secret_rotation.ineligible_reason(nas, mgmt, problem, rotation)
        items.append(
            RadiusSecretOut(
                nas_id=nas.id,
                name=nas.shortname or nas.nasname,
                nasname=nas.nasname,
                category_id=nas.category_id,
                category_name=category_name,
                platform=mgmt.model if mgmt is not None else None,
                eligible=reason is None,
                reason=reason,
                state=rotation.state if rotation is not None else "none",
                last_rotated_at=rotation.last_rotated_at if rotation is not None else None,
                last_error=rotation.last_error if rotation is not None else None,
            )
        )
    return items


@router.post("/nas/{nas_id}/reveal", response_model=RevealOut)
async def reveal_account(
    nas_id: int,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*REVEALERS),
):
    """Show the current local account. The view is audited and, the first
    time, schedules the rotation 8 hours later (later views never extend it)."""
    if not should_run_module_workers():
        # A view writes the audit and the rotation schedule: primary only.
        raise HTTPException(status_code=409, detail=PRIMARY_ONLY)
    account = await db.get(NasLocalAccount, nas_id)
    if account is None or not account.username_enc or not account.password_enc:
        raise HTTPException(status_code=404, detail="This NAS has no managed local account")
    nas = await db.get(Nas, nas_id)
    vault = get_vault()
    username = vault.decrypt(account.username_enc)
    password = vault.decrypt(account.password_enc)
    now = _now()
    if account.first_revealed_at is None:
        account.first_revealed_at = now
        account.rotate_due_at = now + REVEAL_ROTATE_AFTER
    await log_audit(
        db,
        admin_user=current_user.username,
        action="local_credential_reveal",
        table_affected="nas_local_accounts",
        target_user=(nas.shortname or nas.nasname) if nas else str(nas_id),
        new_value={"nas_id": nas_id, "generation": account.generation},
        commit=False,
    )
    due = account.rotate_due_at
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return RevealOut(nas_id=nas_id, username=username, password=password, rotate_due_at=due)


@router.post("/jobs", response_model=JobOut, status_code=201)
async def create_dry_run(
    body: JobRequest,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """Queue a dry run (nothing is changed) over all, a category or some NAS."""
    if not should_run_module_workers():
        raise HTTPException(status_code=409, detail=PRIMARY_ONLY)
    if body.scope == "all":
        nas_ids = await supported_nas_ids(db)
    elif body.scope == "category":
        if body.category_id is None:
            raise HTTPException(status_code=422, detail="category_id is required for scope category")
        nas_ids = await supported_nas_ids(db, category_id=body.category_id)
    else:
        if not body.nas_ids:
            raise HTTPException(status_code=422, detail="nas_ids is required for scope nas")
        wanted = list(dict.fromkeys(body.nas_ids))
        nas_ids = await supported_nas_ids(db, nas_ids=wanted)
        if rejected := [i for i in wanted if i not in nas_ids]:
            raise HTTPException(
                status_code=422, detail=f"NAS without credentials or unsupported: {rejected}"
            )
    if not nas_ids:
        raise HTTPException(status_code=422, detail="No NAS in scope")

    job = CredentialRotationJob(
        kind="dry_run",
        scope=body.scope,
        target=body.target,
        category_id=body.category_id if body.scope == "category" else None,
        nas_ids=nas_ids,
        rate_seconds=body.rate_seconds,
        state="pending",
        requested_by=current_user.username,
        created_at=_now(),
    )
    db.add(job)
    await db.flush()
    await log_audit(
        db,
        admin_user=current_user.username,
        action="credential_rotation_dry_run_request",
        table_affected="credential_rotation_jobs",
        target_user=str(job.id),
        new_value={"scope": job.scope, "target": job.target, "nas_count": len(nas_ids)},
        commit=False,
    )
    await db.commit()
    return job


@router.get("/jobs", response_model=JobList)
async def list_jobs(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    total = (await db.execute(select(func.count(CredentialRotationJob.id)))).scalar_one()
    rows = (
        await db.execute(
            select(CredentialRotationJob)
            .order_by(CredentialRotationJob.id.desc())
            .offset(skip)
            .limit(limit)
        )
    ).scalars().all()
    return {"total": total, "items": rows}


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    job = await db.get(CredentialRotationJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/confirm", response_model=JobOut, status_code=201)
async def confirm_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """Rotate the NAS that passed a finished dry run."""
    if not should_run_module_workers():
        raise HTTPException(status_code=409, detail=PRIMARY_ONLY)
    dry = await db.get(CredentialRotationJob, job_id)
    if dry is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if dry.kind != "dry_run" or dry.state != "done":
        raise HTTPException(status_code=409, detail="Only a finished dry run can be confirmed")
    already = (
        await db.execute(
            select(CredentialRotationJob.id).where(CredentialRotationJob.dry_run_job_id == dry.id)
        )
    ).first()
    if already is not None:
        raise HTTPException(status_code=409, detail="This dry run was already confirmed")
    passed = [r["nas_id"] for r in (dry.results or []) if r.get("status") == "passed"]
    if not passed:
        raise HTTPException(status_code=422, detail="No NAS passed the dry run")

    job = CredentialRotationJob(
        kind="rotate",
        scope="nas",
        target=dry.target,
        category_id=dry.category_id,
        nas_ids=passed,
        rate_seconds=dry.rate_seconds,
        state="pending",
        requested_by=current_user.username,
        dry_run_job_id=dry.id,
        created_at=_now(),
    )
    db.add(job)
    await db.flush()
    await log_audit(
        db,
        admin_user=current_user.username,
        action="credential_rotation_confirm",
        table_affected="credential_rotation_jobs",
        target_user=str(job.id),
        new_value={"dry_run_job_id": dry.id, "nas_ids": passed},
        commit=False,
    )
    await db.commit()
    return job


class RadiusSecretRevealOut(BaseModel):
    nas_id: int
    current: str
    new: Optional[str] = None
    previous: Optional[str] = None


async def _manual_rotation(db: AsyncSession, nas_id: int) -> tuple[Nas, NasSecretRotation]:
    if not should_run_module_workers():
        raise HTTPException(status_code=409, detail=PRIMARY_ONLY)
    nas = await db.get(Nas, nas_id)
    rotation = await db.get(NasSecretRotation, nas_id)
    if nas is None or rotation is None or rotation.state != "manual":
        raise HTTPException(status_code=409, detail="This NAS is not waiting for a manual review")
    return nas, rotation


@router.post("/radius-secrets/{nas_id}/reveal", response_model=RadiusSecretRevealOut)
async def reveal_radius_secrets(
    nas_id: int,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """Secrets a NAS in manual review may hold (current, new, previous), audited."""
    nas, rotation = await _manual_rotation(db, nas_id)
    vault = get_vault()
    out = RadiusSecretRevealOut(
        nas_id=nas.id,
        current=nas.secret,
        new=vault.decrypt(rotation.pending_secret_enc) if rotation.pending_secret_enc else None,
        previous=vault.decrypt(rotation.previous_secret_enc) if rotation.previous_secret_enc else None,
    )
    await log_audit(db, admin_user=current_user.username, action="radius_secret_reveal",
                    table_affected="nas_secret_rotations", target_user=nas.shortname or nas.nasname,
                    new_value={"nas_id": nas.id})
    response.headers["Cache-Control"] = "no-store"
    return out


class RadiusSecretResolveIn(BaseModel):
    outcome: Literal["new", "previous"] = Field(description="Secret the device ended with")


@router.post("/radius-secrets/{nas_id}/resolve")
async def resolve_radius_secret(
    nas_id: int,
    body: RadiusSecretResolveIn,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """Close a manual review once the device and the NAS secret agree again."""
    nas, rotation = await _manual_rotation(db, nas_id)
    now = _now()
    if body.outcome == "new":
        rotation.state = "done"
        rotation.last_rotated_at = now
    else:
        rotation.state = "reverted"
    rotation.updated_at = now
    rotation.pending_secret_enc = None
    rotation.previous_secret_enc = None
    rotation.last_error = None
    await log_audit(db, admin_user=current_user.username, action="radius_secret_resolve",
                    table_affected="nas_secret_rotations", target_user=nas.shortname or nas.nasname,
                    new_value={"nas_id": nas.id, "outcome": body.outcome})
    return {"nas_id": nas.id, "state": rotation.state}
