"""
Device access router (#265): credential profiles and NAS management data.

Module ``device_access``: every route answers 404 while it is disabled and
503 while it is enabled without a usable vault key. Credentials are
write-only: no response carries a password or enable secret, and audit
entries record only which fields changed.
"""

from __future__ import annotations

import csv
import io
import logging
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import String, and_, case, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limiter import limiter
from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import AccessPolicyAssignment, AdminUser, CredentialProfile, Nas, NasCategory, NasManagement, NasSshHostKey
from app.routers.nas import (
    BULK_MAX_BYTES,
    BULK_MAX_ROWS,
    _clean_row,
    _delimiter,
    _escape_like,
    _existing_by_nasname,
    _header,
    _validation_message,
)
from app.schemas.schemas import (
    CredentialProfileCreate,
    CredentialProfileOut,
    CredentialProfileUpdate,
    NasBulkRowError,
    NasManagementBulk,
    NasManagementBulkResult,
    NasManagementCsvResult,
    NasManagementIn,
    NasManagementList,
    NasManagementOut,
    NasManagementRowWarning,
    PendingSshHostKey,
    ServiceAccountOut,
    SshHostKeyAccept,
    SshHostKeyAcceptResult,
    SshHostKeyAcceptResults,
    SshHostKeyOut,
    check_https_model,
)
from app.services import ansible_engine, ssh_host_keys
from app.services.audit import log_audit
from app.services.device_access import (
    SOURCE_RADIUS,
    CredentialsUnavailable,
    effective_mgmt_ip,
    effective_port,
    radius_password,
    service_accounts,
)
from app.services.modules import require_module
from app.services.update_orders import naive_utc
from app.services.vault import VaultKeyError, get_vault, vault_key_problem

logger = logging.getLogger(__name__)


def _require_vault() -> None:
    problem = vault_key_problem()
    if problem:
        raise HTTPException(status_code=503, detail=f"Vault key not configured: {problem}")


router = APIRouter(
    prefix="/device-access",
    tags=["device-access"],
    dependencies=[require_module("device_access"), Depends(_require_vault)],
)

ADMINS = (Role.ADMIN, Role.SUPERADMIN)

# (field, max length, required). Checked here, not by pydantic, so a rejected
# secret is never echoed back in the error.
_SECRET_LIMITS = {"username": 128, "password": 256, "enable_secret": 256}

CSV_COLUMNS = [
    "nasname", "vendor", "model", "mgmt_ip", "protocol", "port",
    "credential_profile", "backup_enabled",
]
CSV_REQUIRED = {"nasname", "vendor", "model"}
# Bulk fields that may be omitted but not set to null (port and profile may:
# null resets them to the default / no profile).
_BULK_NOT_NULL = ("vendor", "model", "protocol", "backup_enabled")
_TRUE = {"yes", "y", "true", "1", "si", "sí"}
_FALSE = {"no", "n", "false", "0", ""}


# ── credential profiles ───────────────────────────────────────────────────────


def _check_secret(field: str, value: Optional[str], *, required: bool) -> None:
    limit = _SECRET_LIMITS[field]
    if value is None or value == "":
        if required:
            raise HTTPException(status_code=422, detail=f"{field} is required")
        return
    if len(value) > limit:
        raise HTTPException(status_code=422, detail=f"{field} must be at most {limit} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise HTTPException(status_code=422, detail=f"{field} is not valid text") from None


async def _check_radius_user(db: AsyncSession, username: str, password: Optional[str]) -> None:
    """A profile may only point at a usable service account (#303)."""
    if password:
        raise HTTPException(
            status_code=422, detail="A profile that uses a RADIUS user does not store a password"
        )
    try:
        await radius_password(db, username)
    except CredentialsUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


async def _nas_counts(db: AsyncSession) -> dict[int, int]:
    rows = await db.execute(
        select(NasManagement.credential_profile_id, func.count())
        .where(NasManagement.credential_profile_id.is_not(None))
        .group_by(NasManagement.credential_profile_id)
    )
    return {pid: n for pid, n in rows.all()}


def _decrypt(token: str) -> str:
    try:
        return get_vault().decrypt(token)
    except VaultKeyError as exc:
        # The key changed and no longer opens stored credentials.
        raise HTTPException(status_code=503, detail=str(exc)) from None


def _profile_out(p: CredentialProfile, nas_count: int) -> CredentialProfileOut:
    return CredentialProfileOut(
        id=p.id,
        name=p.name,
        description=p.description,
        username=_decrypt(p.username_enc),
        source=p.source,
        has_password=p.source != SOURCE_RADIUS and bool(p.password_enc),
        has_enable_secret=bool(p.enable_secret_enc),
        nas_count=nas_count,
        updated_at=p.updated_at,
        updated_by=p.updated_by,
    )


async def _name_taken(db: AsyncSession, name: str, exclude_id: Optional[int] = None) -> bool:
    stmt = select(CredentialProfile.id).where(CredentialProfile.name == name)
    if exclude_id is not None:
        stmt = stmt.where(CredentialProfile.id != exclude_id)
    return (await db.execute(stmt)).first() is not None


@router.get("/credential-profiles", response_model=list[CredentialProfileOut])
@limiter.limit("60/minute")
async def list_credential_profiles(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Credential profiles by name. Never returns a password or enable secret."""
    counts = await _nas_counts(db)
    profiles = (
        await db.execute(select(CredentialProfile).order_by(CredentialProfile.name))
    ).scalars().all()
    return [_profile_out(p, counts.get(p.id, 0)) for p in profiles]


@router.get("/service-accounts", response_model=list[ServiceAccountOut])
@limiter.limit("60/minute")
async def list_service_accounts(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """RADIUS users to choose from in a profile. Never returns a password."""
    accounts = await service_accounts(db)
    active = select(AccessPolicyAssignment.username).where(AccessPolicyAssignment.is_active == 1)
    out = []
    for username, problem in accounts:
        # Compared by the database, as RADIUS does.
        found = await db.execute(active.where(AccessPolicyAssignment.username == username).limit(1))
        out.append(
            ServiceAccountOut(username=username, problem=problem, has_policy=found.first() is not None)
        )
    return out


@router.post("/credential-profiles", response_model=CredentialProfileOut, status_code=201)
@limiter.limit("30/minute")
async def create_credential_profile(
    request: Request,
    body: CredentialProfileCreate,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    radius = body.source == SOURCE_RADIUS
    _check_secret("username", body.username, required=True)
    _check_secret("password", body.password, required=not radius)
    _check_secret("enable_secret", body.enable_secret, required=False)
    if radius:
        await _check_radius_user(db, body.username, body.password)
    if await _name_taken(db, body.name):
        raise HTTPException(status_code=409, detail="A credential profile with this name exists")
    vault = get_vault()
    profile = CredentialProfile(
        name=body.name,
        description=body.description,
        username_enc=vault.encrypt(body.username),
        # An encrypted empty string, so an older version can still read the row.
        password_enc=vault.encrypt("" if radius else body.password),
        source=body.source,
        enable_secret_enc=vault.encrypt(body.enable_secret) if body.enable_secret else None,
        updated_at=naive_utc(),
        updated_by=current_user.username,
    )
    db.add(profile)
    fields = ["username", "source" if radius else "password"] + (["enable_secret"] if body.enable_secret else [])
    await log_audit(
        db,
        admin_user=current_user.username,
        action="credential_profile_create",
        table_affected="credential_profiles",
        target_user=body.name,
        new_value={"fields": fields, "source": body.source},
        commit=False,
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="A credential profile with this name exists")
    return _profile_out(profile, 0)


@router.put("/credential-profiles/{profile_id}", response_model=CredentialProfileOut)
@limiter.limit("30/minute")
async def update_credential_profile(
    request: Request,
    profile_id: int,
    body: CredentialProfileUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """Change a profile. An omitted secret is kept; ``enable_secret: ""`` clears it."""
    sent = body.model_fields_set
    if "username" in sent:
        _check_secret("username", body.username, required=True)
    if "enable_secret" in sent:
        _check_secret("enable_secret", body.enable_secret, required=False)
    profile = await db.get(CredentialProfile, profile_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Credential profile not found")
    if "name" in sent and body.name is None:
        raise HTTPException(status_code=422, detail="name cannot be empty")
    source = body.source if "source" in sent else profile.source
    vault = get_vault()
    if source == SOURCE_RADIUS:
        username = body.username if "username" in sent else _decrypt(profile.username_enc)
        await _check_radius_user(db, username, body.password)
    elif "password" in sent or profile.source == SOURCE_RADIUS:
        # Going back to a stored password needs one.
        _check_secret("password", body.password, required=True)
    if "name" in sent and body.name != profile.name and await _name_taken(db, body.name, profile_id):
        raise HTTPException(status_code=409, detail="A credential profile with this name exists")

    old_name = profile.name
    changed: list[str] = []
    if "name" in sent and body.name != profile.name:
        profile.name = body.name
        changed.append("name")
    if "description" in sent and body.description != profile.description:
        profile.description = body.description
        changed.append("description")
    if "username" in sent:
        profile.username_enc = vault.encrypt(body.username)
        changed.append("username")
    if source != profile.source:
        profile.source = source
        changed.append("source")
        if source == SOURCE_RADIUS:
            profile.password_enc = vault.encrypt("")
    if source != SOURCE_RADIUS and "password" in sent:
        profile.password_enc = vault.encrypt(body.password)
        changed.append("password")
    if "enable_secret" in sent:
        profile.enable_secret_enc = vault.encrypt(body.enable_secret) if body.enable_secret else None
        changed.append("enable_secret")
    profile.updated_at = naive_utc()
    profile.updated_by = current_user.username
    await log_audit(
        db,
        admin_user=current_user.username,
        action="credential_profile_update",
        table_affected="credential_profiles",
        target_user=old_name,
        new_value={"fields": changed, "source": profile.source},
        commit=False,
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="A credential profile with this name exists")
    counts = await _nas_counts(db)
    return _profile_out(profile, counts.get(profile.id, 0))


@router.delete("/credential-profiles/{profile_id}", status_code=204)
@limiter.limit("30/minute")
async def delete_credential_profile(
    request: Request,
    profile_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    profile = await db.get(CredentialProfile, profile_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Credential profile not found")
    in_use = (await _nas_counts(db)).get(profile_id, 0)
    if in_use:
        raise HTTPException(
            status_code=409,
            detail=f"The profile is assigned to {in_use} NAS; assign them another profile first",
        )
    name = profile.name
    await db.delete(profile)
    await log_audit(
        db,
        admin_user=current_user.username,
        action="credential_profile_delete",
        table_affected="credential_profiles",
        target_user=name,
        commit=False,
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="The profile was assigned meanwhile; retry")
    return Response(status_code=204)


# ── NAS management data ───────────────────────────────────────────────────────


def _mgmt_out(
    nas: Nas,
    mgmt: Optional[NasManagement],
    category_name: Optional[str],
    profile_name: Optional[str],
    host_key: Optional[NasSshHostKey],
) -> NasManagementOut:
    return NasManagementOut(
        host_key=SshHostKeyOut.model_validate(host_key) if host_key else None,
        nas_id=nas.id,
        nasname=nas.nasname,
        shortname=nas.shortname,
        category_id=nas.category_id,
        category_name=category_name,
        managed=mgmt is not None,
        vendor=mgmt.vendor if mgmt else None,
        model=mgmt.model if mgmt else None,
        mgmt_ip=mgmt.mgmt_ip if mgmt else None,
        effective_mgmt_ip=effective_mgmt_ip(nas, mgmt),
        protocol=mgmt.protocol if mgmt else None,
        port=mgmt.port if mgmt else None,
        effective_port=effective_port(mgmt),
        credential_profile_id=mgmt.credential_profile_id if mgmt else None,
        credential_profile_name=profile_name,
        backup_enabled=mgmt.backup_enabled if mgmt else None,
        automation_supported=ansible_engine.platform_of(mgmt.model) is not None if mgmt else None,
        updated_at=mgmt.updated_at if mgmt else None,
        updated_by=mgmt.updated_by if mgmt else None,
    )


def _model_warning(model: Optional[str]) -> Optional[str]:
    """Why Automation will ignore a NAS with this model; saving it is still allowed."""
    if model is None or ansible_engine.platform_of(model) is not None:
        return None
    return f"{model}: {ansible_engine.UNSUPPORTED_MODEL}"


def _joined():
    return (
        select(Nas, NasManagement, NasCategory.name, CredentialProfile.name, NasSshHostKey)
        .outerjoin(NasSshHostKey, NasSshHostKey.nas_id == Nas.id)
        .outerjoin(NasManagement, NasManagement.nas_id == Nas.id)
        .outerjoin(NasCategory, NasCategory.id == Nas.category_id)
        .outerjoin(CredentialProfile, CredentialProfile.id == NasManagement.credential_profile_id)
    )


# Searchable columns, never a secret. Also used by the Config Backup page.
NAS_COLUMNS = (Nas.shortname, Nas.nasname, NasCategory.name)
MANAGEMENT_COLUMNS = (
    NasManagement.vendor,
    NasManagement.model,
    NasManagement.mgmt_ip,
    NasManagement.protocol,
    case(
        (NasManagement.port.is_not(None), cast(NasManagement.port, String(5))),
        (NasManagement.protocol == "telnet", "23"),
        (NasManagement.protocol == "ssh", "22"),
        (NasManagement.protocol == "https", "443"),
    ),
    CredentialProfile.name,
)


def contains(q: str, columns) -> list:
    """One case-insensitive substring condition per column."""
    pattern = f"%{_escape_like(q)}%"
    return [column.ilike(pattern, escape="\\") for column in columns]


def _search(q: str):
    """Match on what the NAS table shows."""
    matches = contains(q, NAS_COLUMNS + MANAGEMENT_COLUMNS)
    # The backup column shows Yes or No: only the whole word selects it.
    if q.lower() in ("yes", "no"):
        matches.append(and_(NasManagement.nas_id.is_not(None),
                            NasManagement.backup_enabled.is_(q.lower() == "yes")))
    return or_(*matches)


async def _one(db: AsyncSession, nas_id: int) -> NasManagementOut:
    row = (await db.execute(_joined().where(Nas.id == nas_id))).first()
    return _mgmt_out(*row)


def _check_https(protocol: str, model: str) -> None:
    try:
        check_https_model(protocol, model)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


async def _check_profile(db: AsyncSession, profile_id: Optional[int]) -> None:
    if profile_id is not None and await db.get(CredentialProfile, profile_id) is None:
        raise HTTPException(status_code=422, detail="credential_profile_id not found")


@router.get("/nas", response_model=NasManagementList)
@limiter.limit("60/minute")
async def list_nas_management(
    request: Request,
    category_id: Optional[int] = None,
    q: Optional[str] = Query(None, max_length=128),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Every NAS with its management data; unmanaged NAS have ``managed: false``.

    ``q`` searches the columns of the table and combines with ``category_id``;
    ``total`` counts the filtered NAS.
    """
    stmt = _joined().order_by(Nas.nasname, Nas.id)
    if category_id is not None:
        stmt = stmt.where(Nas.category_id == category_id)
    if q and q.strip():
        stmt = stmt.where(_search(q.strip()))
    count = stmt.with_only_columns(func.count(), maintain_column_froms=True).order_by(None)
    total = (await db.execute(count)).scalar_one()
    rows = (await db.execute(stmt.offset(skip).limit(limit))).all()
    return NasManagementList(items=[_mgmt_out(*r) for r in rows], total=total,
                             automation_platforms=list(ansible_engine.PLATFORM_ORDER))


@router.put("/nas/{nas_id}", response_model=NasManagementOut)
@limiter.limit("60/minute")
async def put_nas_management(
    request: Request,
    nas_id: int,
    body: NasManagementIn,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Create or replace the management data of one NAS. The NAS itself is not changed."""
    nas = await db.get(Nas, nas_id)
    if nas is None:
        raise HTTPException(status_code=404, detail="NAS not found")
    await _check_profile(db, body.credential_profile_id)
    mgmt = await db.get(NasManagement, nas_id)
    old = _audit_fields(mgmt) if mgmt else None
    if mgmt is None:
        mgmt = NasManagement(nas_id=nas_id)
        db.add(mgmt)
    for field, value in body.model_dump().items():
        setattr(mgmt, field, value)
    mgmt.updated_at = naive_utc()
    mgmt.updated_by = current_user.username
    await log_audit(
        db,
        admin_user=current_user.username,
        action="nas_management_update",
        table_affected="nas_management",
        target_user=nas.nasname,
        old_value=old,
        new_value=_audit_fields(mgmt),
        commit=False,
    )
    await db.commit()
    return await _one(db, nas_id)


def _audit_fields(m: NasManagement) -> dict:
    return {
        "vendor": m.vendor,
        "model": m.model,
        "mgmt_ip": m.mgmt_ip,
        "protocol": m.protocol,
        "port": m.port,
        "credential_profile_id": m.credential_profile_id,
        "backup_enabled": m.backup_enabled,
    }


@router.delete("/nas/{nas_id}", status_code=204)
@limiter.limit("60/minute")
async def delete_nas_management(
    request: Request,
    nas_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Remove the management data of one NAS; the NAS is kept."""
    mgmt = await db.get(NasManagement, nas_id)
    if mgmt is None:
        raise HTTPException(status_code=404, detail="NAS has no management data")
    nas = await db.get(Nas, nas_id)
    old = _audit_fields(mgmt)
    await db.delete(mgmt)
    await log_audit(
        db,
        admin_user=current_user.username,
        action="nas_management_delete",
        table_affected="nas_management",
        target_user=nas.nasname if nas else str(nas_id),
        old_value=old,
        commit=False,
    )
    await db.commit()
    return Response(status_code=204)


# ── bulk ──────────────────────────────────────────────────────────────────────


@router.post("/nas/bulk", response_model=NasManagementBulkResult)
@limiter.limit("10/minute")
async def bulk_assign(
    request: Request,
    body: NasManagementBulk,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Apply the given fields to every NAS of a category, or to the chosen NAS.
    Omitted fields keep their value; NAS without management data need ``vendor``
    and ``model``."""
    if body.nas_ids is None:
        if await db.get(NasCategory, body.category_id) is None:
            raise HTTPException(status_code=422, detail="category_id not found")
        nas_ids = list(
            (await db.execute(select(Nas.id).where(Nas.category_id == body.category_id))).scalars()
        )
    else:
        nas_ids = list(dict.fromkeys(body.nas_ids))
        known = set((await db.execute(select(Nas.id).where(Nas.id.in_(nas_ids)))).scalars())
        if unknown := [i for i in nas_ids if i not in known]:
            raise HTTPException(status_code=422, detail=f"Unknown NAS: {unknown[:20]}")
    await _check_profile(db, body.credential_profile_id)
    fields = body.model_dump(exclude={"category_id", "nas_ids"}, exclude_unset=True)
    for field in _BULK_NOT_NULL:
        if field in fields and fields[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} cannot be null")
    existing = {
        m.nas_id: m
        for m in (
            await db.execute(select(NasManagement).where(NasManagement.nas_id.in_(nas_ids)))
        ).scalars()
    } if nas_ids else {}
    missing = [i for i in nas_ids if i not in existing]
    if missing and not (fields.get("vendor") and fields.get("model")):
        raise HTTPException(
            status_code=422,
            detail=f"{len(missing)} {'NAS of the category' if body.nas_ids is None else 'of the NAS'} have no management data: vendor and model are required",
        )
    for mgmt in existing.values():
        _check_https(fields.get("protocol", mgmt.protocol), fields.get("model", mgmt.model))
    if missing:
        _check_https(fields.get("protocol", "ssh"), fields["model"])
    now = naive_utc()
    for nas_id in nas_ids:
        mgmt = existing.get(nas_id)
        if mgmt is None:
            mgmt = NasManagement(nas_id=nas_id, protocol="ssh", backup_enabled=False)
            db.add(mgmt)
        for field, value in fields.items():
            setattr(mgmt, field, value)
        mgmt.updated_at = now
        mgmt.updated_by = current_user.username
    result = NasManagementBulkResult(created=len(missing), updated=len(nas_ids) - len(missing))
    await log_audit(
        db,
        admin_user=current_user.username,
        action="nas_management_bulk_category" if body.nas_ids is None else "nas_management_bulk_selection",
        table_affected="nas_management",
        target_user=f"category {body.category_id}" if body.nas_ids is None else f"{len(nas_ids)} NAS",
        new_value={
            **fields,
            **({} if body.nas_ids is None else {"nas_ids": nas_ids}),
            "created": result.created,
            "updated": result.updated,
        },
        commit=False,
    )
    await db.commit()
    warning = _model_warning(fields.get("model"))
    result.warnings = [warning] if warning and nas_ids else []
    return result


def _csv_row(row: dict[str, str], profiles: dict[str, int]) -> dict:
    """Validated management fields of one CSV row; raises ValueError."""
    protocol = (row.get("protocol") or "ssh").lower()
    if protocol not in ("ssh", "telnet", "https"):
        raise ValueError("protocol must be ssh, telnet or https")
    port = row.get("port") or None
    if port is not None:
        if not port.isdigit():
            raise ValueError("port must be a number")
        port = int(port)
    profile_name = row.get("credential_profile") or ""
    profile_id = None
    if profile_name:
        profile_id = profiles.get(profile_name.lower())
        if profile_id is None:
            raise ValueError(f"Unknown credential profile: {profile_name}")
    backup = (row.get("backup_enabled") or "").lower()
    if backup not in _TRUE | _FALSE:
        raise ValueError("backup_enabled must be yes or no")
    try:
        validated = NasManagementIn(
            vendor=row.get("vendor") or "",
            model=row.get("model") or "",
            mgmt_ip=row.get("mgmt_ip") or None,
            protocol=protocol,
            port=port,
            credential_profile_id=profile_id,
            backup_enabled=backup in _TRUE,
        )
    except ValidationError as exc:
        raise ValueError(_validation_message(exc)) from None
    return validated.model_dump()


@router.post("/nas/bulk/csv", response_model=NasManagementCsvResult)
@limiter.limit("10/minute")
async def bulk_csv(
    request: Request,
    file: UploadFile = File(...),
    dry_run: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Set management data from a CSV, one row per NAS (matched by nasname).

    Columns: nasname, vendor, model, mgmt_ip, protocol, port,
    credential_profile (name), backup_enabled (yes/no). Same file rules as
    the NAS bulk import. Rows with errors are skipped and reported; rows whose
    model Automation does not support are applied and reported as warnings.
    """
    content = await file.read(BULK_MAX_BYTES + 1)
    if len(content) > BULK_MAX_BYTES:
        raise HTTPException(status_code=413, detail="CSV file exceeds 1 MB")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=422, detail="CSV file must be UTF-8 encoded")
    reader = csv.DictReader(io.StringIO(text), delimiter=_delimiter(text))
    headers = {_header(h) for h in (reader.fieldnames or [])}
    missing = sorted(CSV_REQUIRED - headers)
    if missing:
        raise HTTPException(
            status_code=422, detail=f"CSV missing required header(s): {', '.join(missing)}"
        )
    numbered: list[tuple[int, dict[str, str]]] = []
    for number, raw in enumerate(reader, start=1):
        if number > BULK_MAX_ROWS:
            raise HTTPException(status_code=422, detail=f"CSV exceeds {BULK_MAX_ROWS} data rows")
        row = _clean_row(raw)
        if any(row.values()):
            numbered.append((number, row))

    profiles = {
        name.lower(): pid
        for pid, name in (await db.execute(select(CredentialProfile.id, CredentialProfile.name))).all()
    }
    by_name = await _existing_by_nasname(
        db, sorted({r["nasname"] for _, r in numbered if r.get("nasname")})
    )
    created = updated = 0
    errors: list[NasBulkRowError] = []
    warnings: list[NasManagementRowWarning] = []
    seen: set[str] = set()
    now = naive_utc()
    for number, row in numbered:
        nasname = row.get("nasname") or None
        if nasname is None:
            errors.append(NasBulkRowError(row=number, nasname=None, error="nasname is required"))
            continue
        if nasname in seen:
            errors.append(NasBulkRowError(row=number, nasname=nasname, error="duplicate nasname in file"))
            continue
        seen.add(nasname)
        matches = by_name.get(nasname, [])
        if not matches:
            errors.append(NasBulkRowError(row=number, nasname=nasname, error="NAS not found"))
            continue
        if len(matches) > 1:
            errors.append(NasBulkRowError(row=number, nasname=nasname,
                                          error="nasname matches multiple NAS; edit them individually"))
            continue
        try:
            fields = _csv_row(row, profiles)
        except ValueError as exc:
            errors.append(NasBulkRowError(row=number, nasname=nasname, error=str(exc)))
            continue
        if warning := _model_warning(fields["model"]):
            warnings.append(NasManagementRowWarning(row=number, nasname=nasname, warning=warning))
        nas_id = matches[0].id
        mgmt = await db.get(NasManagement, nas_id)
        if mgmt is None:
            created += 1
            if dry_run:
                continue
            mgmt = NasManagement(nas_id=nas_id)
            db.add(mgmt)
        else:
            updated += 1
            if dry_run:
                continue
        for field, value in fields.items():
            setattr(mgmt, field, value)
        mgmt.updated_at = now
        mgmt.updated_by = current_user.username

    if not dry_run:
        await log_audit(
            db,
            admin_user=current_user.username,
            action="nas_management_bulk_csv",
            table_affected="nas_management",
            target_user=file.filename or "upload",
            new_value={"created": created, "updated": updated, "errors": len(errors)},
            commit=False,
        )
        await db.commit()
    return NasManagementCsvResult(created=created, updated=updated, errors=errors, warnings=warnings,
                                  dry_run=dry_run)


@router.get("/nas/bulk/template")
@limiter.limit("30/minute")
async def bulk_template(
    request: Request,
    current_user: AdminUser = require_roles(*ADMINS),
):
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerow({
        "nasname": "192.0.2.10", "vendor": "cisco", "model": "ios", "mgmt_ip": "",
        "protocol": "ssh", "port": "", "credential_profile": "core-switches",
        "backup_enabled": "yes",
    })
    writer.writerow({
        "nasname": "192.0.2.20", "vendor": "mikrotik", "model": "routeros",
        "mgmt_ip": "198.51.100.20", "protocol": "ssh", "port": "2222",
        "credential_profile": "", "backup_enabled": "no",
    })
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=device_access_template.csv"},
    )


# ── SSH host keys (#389) ──────────────────────────────────────────────────────


@router.get("/host-keys/pending", response_model=list[PendingSshHostKey])
@limiter.limit("60/minute")
async def list_pending_host_keys(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """NAS that offered another SSH host key than the accepted one."""
    rows = await db.execute(
        select(Nas, NasSshHostKey)
        .join(NasSshHostKey, NasSshHostKey.nas_id == Nas.id)
        .where(NasSshHostKey.pending_fingerprint.is_not(None))
        .order_by(Nas.nasname, Nas.id)
    )
    return [
        PendingSshHostKey(nas_id=nas.id, name=nas.shortname or nas.nasname,
                          host_key=SshHostKeyOut.model_validate(key))
        for nas, key in rows.all()
    ]


@router.post("/host-keys/accept", response_model=SshHostKeyAcceptResults)
@limiter.limit("30/minute")
async def accept_host_keys(
    request: Request,
    body: SshHostKeyAccept,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Accept pending SSH host keys, each only if it is still the one shown."""
    username = current_user.username
    results = []
    # In NAS order, so two bulk requests lock the rows in the same order.
    for item in sorted(body.items, key=lambda i: i.nas_id):
        refused = await ssh_host_keys.accept(db, item.nas_id, item.fingerprint, username)
        results.append(SshHostKeyAcceptResult(nas_id=item.nas_id, accepted=refused is None, message=refused))
    await db.commit()
    return SshHostKeyAcceptResults(results=results)
