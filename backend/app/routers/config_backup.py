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
import re
from typing import Optional

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Query, Request, Response
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import (
    AdminUser,
    ConfigOriginal,
    CredentialProfile,
    Nas,
    NasBackupStatus,
    NasCategory,
    NasManagement,
)
from app.routers.device_access import ADMINS, MANAGEMENT_COLUMNS, NAS_COLUMNS, contains
from app.schemas.schemas import (
    BackupRequestOut,
    BackupStatusList,
    BackupStatusOut,
    ConfigAckRequest,
    ConfigOriginalDownload,
    ConfigOriginalList,
)
from app.services import (
    change_author,
    change_control,
    checkpoints,
    config_change,
    config_history,
    config_originals,
    oxidized,
    service_logins,
)
from app.services.audit import log_audit
from app.services.device_access import (
    DEFAULT_PORTS,
    Credentials,
    CredentialsUnavailable,
    effective_mgmt_ip,
    redact_credentials,
    resolve_credentials,
)
from app.services.modules import is_enabled, require_module
from app.services.update_orders import naive_utc
from app.services.vault import VaultKeyError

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
    """Oxidized ``http`` source: one entry per NAS to back up, with credentials.

    A NAS whose RADIUS user cannot be used (#303) is left out, so Oxidized
    never tries a wrong password, and its backup is recorded as failed.
    """
    nodes = []
    resolved: dict[int, Credentials | CredentialsUnavailable] = {}
    for nas, mgmt, profile in (await db.execute(oxidized.eligible_nodes())).all():
        ip = effective_mgmt_ip(nas, mgmt)
        if ip is None:
            continue
        if profile.id not in resolved:
            try:
                resolved[profile.id] = await resolve_credentials(db, profile)
            except CredentialsUnavailable as exc:
                resolved[profile.id] = exc
        creds = resolved[profile.id]
        if isinstance(creds, CredentialsUnavailable):
            status = await db.get(NasBackupStatus, nas.id)
            if status is None or status.failing_since is None or status.last_error != str(creds):
                await _record_failure(db, nas, await _status_row(db, nas.id), str(creds))
            continue
        node = {
            "name": oxidized.node_name(nas.id),
            "ip": ip,
            "model": mgmt.model,
            "input": "http" if mgmt.protocol == "https" else mgmt.protocol,
            "username": creds.username,
            "password": creds.password,
            f"{mgmt.protocol}_port": mgmt.port or DEFAULT_PORTS[mgmt.protocol],
        }
        if creds.enable_secret:
            node["enable"] = creds.enable_secret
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


def _failure_text(text: str) -> str:
    """Oxidized's error, made readable when it did not recognize the prompt.

    Over SSH that message is everything the device sent after a correct login,
    then the pattern. The cause is at the end of the device's text, which a long
    banner would push out of ``last_error``.
    """
    prefix = "Oxidized::PromptUndetect: "
    received, found, _ = text.rpartition(" not matching configured prompt ")
    if not found or not received.startswith(prefix):
        return text
    received = " ".join(received[len(prefix):].split())
    if not received:
        return "Logged in, but the device sent no prompt."
    return f"Logged in, but the prompt was not recognized. Device text ends with: {received[-120:]}"


async def _record_failure(db: AsyncSession, nas: Nas, row: NasBackupStatus, error: str) -> None:
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    oxidized.manual_requests.pop(nas.id, None)
    row.last_status = "failed"
    row.last_attempt_at = now
    row.last_error = error[:255]
    if row.failing_since is None:
        # First failure of a streak: the only one notified (#269).
        row.failing_since = now
        await config_history.notify_failed(db, nas, row)


@internal.post("/events", status_code=204)
async def oxidized_event(
    node: str = Form(...),
    event: str = Form(...),
    status: Optional[str] = Form(None),
    err_type: Optional[str] = Form(None),
    err_reason: Optional[str] = Form(None),
    commitref: Optional[str] = Form(None),
    job_time: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
):
    """Oxidized ``exec`` hook: record the result of one node's run."""
    if event not in EVENTS:
        raise HTTPException(status_code=422, detail=f"Unknown event: {event[:32]}")
    nas_id = oxidized.nas_id_of(node)
    nas = await db.get(Nas, nas_id) if nas_id is not None else None
    if nas is None:
        raise HTTPException(status_code=404, detail="Unknown node")
    row = await _status_row(db, nas_id)
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    stored = None
    ask_again = False
    if event != "post_store":
        service_logins.backup_ended(nas_id, now, job_time)
    if event == "node_success":
        oxidized.manual_requests.pop(nas_id, None)
        config_change.scheduler.succeeded(nas_id)
        row.last_status = "ok"
        row.previous_success_at = row.last_success_at
        row.last_attempt_at = now
        row.last_success_at = now
        row.last_error = None
        row.failing_since = None
        ask_again = await checkpoints.finish(db, nas_id, now=now, job_time=job_time, commit=row.last_commit)
    elif event == "node_fail":
        text = ": ".join(p for p in (err_type, err_reason) if p) or "Backup failed"
        text = _failure_text(await redact_credentials(db, nas_id, text))
        await _record_failure(db, nas, row, text)
        config_change.scheduler.failed(nas_id, err_type)
        ask_again = await checkpoints.finish(db, nas_id, now=now, job_time=job_time, error=text)
    else:  # post_store: the config changed and was committed
        if commitref:
            if row.last_commit != commitref[:64]:
                # The first configuration is the baseline, not a change (#272).
                if row.last_commit is not None and await is_enabled(db, "change_control"):
                    stored = await change_control.record_commit(db, nas, row, commitref[:64], now)
                row.last_commit = commitref[:64]
                row.last_commit_at = now
            await checkpoints.stored(db, nas_id, job_time=job_time, commit=commitref[:64])
            await config_history.notify_changed(db, nas, commitref)
    await db.commit()
    if stored is not None:
        await change_control.reconcile_new_commit(db, nas, stored)
    if ask_again:
        await checkpoints.ask_again(nas_id)
    return Response(status_code=204)


@internal.post("/originals", status_code=204)
async def oxidized_original(request: Request, node: str = Query(...), db: AsyncSession = Depends(get_db)):
    """The configuration of one node as the device exported it (#370), sent by
    the Oxidized model before it removes the secrets."""
    nas_id = oxidized.nas_id_of(node)
    if nas_id is None or await db.get(Nas, nas_id) is None:
        raise HTTPException(status_code=404, detail="Unknown node")
    content = bytearray()
    async for chunk in request.stream():
        content += chunk
        if len(content) > config_originals.MAX_BYTES:
            raise HTTPException(status_code=413, detail="Configuration too large")
    if not content:
        raise HTTPException(status_code=422, detail="Empty configuration")
    try:
        await config_originals.store(db, nas_id, bytes(content))
    except VaultKeyError as exc:
        logger.error("Config backup: original of %s not stored: %s", node, exc)
        raise HTTPException(status_code=503, detail="Vault key not available")
    await db.commit()
    return Response(status_code=204)


# Auditors read the history too (#269): who changed what and when.
READERS = (Role.ADMIN, Role.SUPERADMIN, Role.AUDITOR)

panel = APIRouter(
    prefix="/config-backup",
    tags=["config-backup"],
    dependencies=[require_module("config_backup")],
)


@panel.get("/status", response_model=BackupStatusList)
async def backup_status(
    category_id: Optional[int] = None,
    stale: Optional[bool] = None,
    q: Optional[str] = Query(None, max_length=128),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Last backup of every NAS with backups enabled; ``stale`` after 24 h.

    ``q`` searches what the page shows and, for admins, the management data.
    """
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
        .outerjoin(CredentialProfile, CredentialProfile.id == NasManagement.credential_profile_id)
        .where(NasManagement.backup_enabled.is_(True))
    )
    if q and q.strip():
        text = q.strip()
        columns = NAS_COLUMNS + (NasBackupStatus.last_status, NasBackupStatus.last_error)
        if current_user.role in {role.value for role in ADMINS}:
            columns += MANAGEMENT_COLUMNS
        matches = contains(text, columns)
        # Only the start of a commit: any few digits appear somewhere in 40 hex characters.
        if re.fullmatch(r"[0-9a-fA-F]{4,40}", text):
            matches.append(NasBackupStatus.last_commit.like(f"{text.lower()}%"))
        base = base.where(or_(*matches))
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
                last_commit_at=st.last_commit_at if st else None,
                is_new=st is not None
                and st.last_commit_at is not None
                and st.last_commit != st.acked_commit,
                stale=last_success is None or last_success < cutoff,
                backup_requested_at=oxidized.manual_requests.get(nas.id),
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


# ---------------------------------------------------------------------------
# History, diffs and downloads (#269)
# ---------------------------------------------------------------------------


def _check_oid(oid: str) -> str:
    if not config_history.OID_RE.fullmatch(oid):
        raise HTTPException(status_code=422, detail="Invalid version")
    return oid


async def _backed_up_nas(db: AsyncSession, nas_id: int) -> tuple[Nas, NasManagement]:
    row = (
        await db.execute(
            select(Nas, NasManagement).join(NasManagement, NasManagement.nas_id == Nas.id).where(Nas.id == nas_id)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="NAS has no configuration backups")
    return row[0], row[1]


async def _git(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except config_history.OxidizedNotRunning:
        raise HTTPException(status_code=503, detail="Oxidized is not running")
    except config_history.VersionNotFound:
        raise HTTPException(status_code=404, detail="Version not found")


async def _acknowledge(db: AsyncSession, user: AdminUser, nas_id: int, *commits: str) -> bool:
    """Stop showing the last configuration as new, for everyone (#342).

    Only while it is one of ``commits``: a newer one stays new. The first
    acknowledgement is kept. True when this call made it. Does not commit."""
    result = await db.execute(
        update(NasBackupStatus)
        .where(
            NasBackupStatus.nas_id == nas_id,
            NasBackupStatus.last_commit.in_(commits),
            NasBackupStatus.last_commit_at.is_not(None),
            or_(
                NasBackupStatus.acked_commit.is_(None),
                NasBackupStatus.acked_commit != NasBackupStatus.last_commit,
            ),
        )
        .values(
            acked_commit=NasBackupStatus.last_commit,
            acked_by=user.username,
            acked_at=naive_utc(datetime.datetime.now(datetime.timezone.utc)),
        )
        .execution_options(synchronize_session=False)
    )
    return bool(result.rowcount)


@panel.post("/nas/{nas_id}/backup", status_code=202, response_model=BackupRequestOut)
async def request_backup(
    nas_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Ask Oxidized to back up one NAS next (#357).

    The request only queues it: the result arrives as the next run event. A NAS
    that is already being backed up is not queued again; that run answers."""
    nas, mgmt = await _backed_up_nas(db, nas_id)
    refusal = oxidized.backup_refusal(mgmt)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)
    if await asyncio.to_thread(oxidized.container_state) != "running":
        raise HTTPException(status_code=503, detail=oxidized.NOT_RUNNING)
    requested_at = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    # Before asking: the result may arrive before the answer to the request.
    oxidized.manual_requests[nas_id] = requested_at
    try:
        await asyncio.to_thread(oxidized.request_backup, nas_id)
    except OSError as exc:  # URLError, HTTPError and timeouts
        oxidized.manual_requests.pop(nas_id, None)
        logger.warning("Config backup: could not request a backup of NAS %s: %s", nas_id, exc)
        reason = oxidized.request_error(exc)
        raise HTTPException(status_code=409 if reason == oxidized.NOT_LOADED else 503, detail=reason)
    await _audit_read(db, current_user, nas, "config_backup_request", {"nas_id": nas_id})
    return BackupRequestOut(requested_at=requested_at)


@panel.post("/nas/{nas_id}/ack", status_code=204)
async def acknowledge_config(
    nas_id: int,
    body: ConfigAckRequest,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Acknowledge the new configuration of one NAS without opening it."""
    nas, _ = await _backed_up_nas(db, nas_id)
    if await _acknowledge(db, current_user, nas_id, body.commit):
        await _audit_read(db, current_user, nas, "config_ack", {"commit": body.commit})
        return Response(status_code=204)
    last = await db.scalar(select(NasBackupStatus.last_commit).where(NasBackupStatus.nas_id == nas_id))
    if last != body.commit:
        raise HTTPException(status_code=409, detail="A newer configuration was stored")
    return Response(status_code=204)


@panel.get("/nas/{nas_id}/versions")
async def config_versions(
    nas_id: int,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Stored configurations of one NAS, newest first, with the configuration
    changes its syslog reported before each one and who made them."""
    nas, mgmt = await _backed_up_nas(db, nas_id)
    node = oxidized.node_name(nas_id)
    listed = await _git(config_history.repo.log, node, limit + 1)
    versions, boundary = listed[:limit], (listed[limit][1] if len(listed) > limit else None)
    changes = await config_history.changes_by_version(
        db, config_history.device_ips(nas, mgmt), versions, boundary
    )
    authors = await change_author.version_authors(db, nas.id, changes)
    return {
        "nas_id": nas.id,
        "nasname": nas.nasname,
        "shortname": nas.shortname,
        "versions": [
            {
                "oid": oid,
                "date": when,
                "changes": [{"received_at": c["received_at"], "message": c["message"]} for c in changes[oid]],
                "authors": authors[oid],
            }
            for oid, when in versions
        ],
    }


async def _version_date(node: str, oid: str) -> Optional[datetime.datetime]:
    for listed_oid, when in await _git(config_history.repo.log, node, 1000):
        if listed_oid == oid:
            return when
    return None


@panel.get("/nas/{nas_id}/diff")
async def config_diff(
    nas_id: int,
    from_oid: str = Query(..., alias="from"),
    to_oid: str = Query(..., alias="to"),
    full: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Side-by-side diff of two stored configurations of one NAS. ``full``
    keeps the unchanged lines, so it is audited like a view."""
    _check_oid(from_oid)
    _check_oid(to_oid)
    nas, _ = await _backed_up_nas(db, nas_id)
    node = oxidized.node_name(nas_id)
    old = await _git(config_history.repo.show, node, from_oid)
    new = await _git(config_history.repo.show, node, to_oid)
    if full:
        await _audit_read(db, current_user, nas, "config_view", {"from": from_oid, "to": to_oid})
    context = None if full else config_history.DIFF_CONTEXT
    # In a thread: a configuration of thousands of lines takes seconds.
    rows, added, removed = await asyncio.to_thread(config_history.diff_rows, old, new, context)
    from_date, to_date = await _version_date(node, from_oid), await _version_date(node, to_oid)
    await _acknowledge(db, current_user, nas_id, from_oid, to_oid)
    await db.commit()
    return {
        "from": {"oid": from_oid, "date": from_date},
        "to": {"oid": to_oid, "date": to_date},
        "added": added,
        "removed": removed,
        "rows": rows,
    }


async def _audit_read(db: AsyncSession, user: AdminUser, nas: Nas, action: str, value: dict) -> None:
    await log_audit(
        db,
        admin_user=user.username,
        action=action,
        table_affected="nas_backup_status",
        target_user=nas.nasname,
        new_value=value,
    )


@panel.get("/nas/{nas_id}/versions/{oid}")
async def config_version(
    nas_id: int,
    oid: str,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """One stored configuration, to show it in the panel (#318)."""
    _check_oid(oid)
    nas, _ = await _backed_up_nas(db, nas_id)
    node = oxidized.node_name(nas_id)
    content = await _git(config_history.repo.show, node, oid)
    when = await _version_date(node, oid)
    await _acknowledge(db, current_user, nas_id, oid)
    await _audit_read(db, current_user, nas, "config_view", {"commit": oid})
    return {"oid": oid, "date": when, "content": content}


@panel.get("/nas/{nas_id}/versions/{oid}/download")
async def config_download(
    nas_id: int,
    oid: str,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """One stored configuration as a text file, for a manual restore.
    Secrets were removed when it was stored."""
    _check_oid(oid)
    nas, _ = await _backed_up_nas(db, nas_id)
    node = oxidized.node_name(nas_id)
    content = await _git(config_history.repo.show, node, oid)
    when = await _version_date(node, oid)
    stamp = f"{when:%Y%m%d-%H%M%S}" if when else "unknown"
    label = re.sub(r"[^A-Za-z0-9._-]", "_", nas.shortname or node)
    await _acknowledge(db, current_user, nas_id, oid)
    await _audit_read(db, current_user, nas, "config_download", {"commit": oid})
    return Response(
        content=content,
        media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{label}-{stamp}-{oid[:8]}.cfg"'},
    )


# ---------------------------------------------------------------------------
# Encrypted originals (#370)
# ---------------------------------------------------------------------------


@panel.get("/nas/{nas_id}/originals", response_model=ConfigOriginalList)
async def config_original_list(
    nas_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Stored originals of one NAS, newest first, without their content."""
    _, mgmt = await _backed_up_nas(db, nas_id)
    rows = await db.execute(
        select(
            ConfigOriginal.id, ConfigOriginal.size_bytes, ConfigOriginal.stored_at, ConfigOriginal.last_seen_at
        )
        .where(ConfigOriginal.nas_id == nas_id)
        .order_by(ConfigOriginal.id.desc())
    )
    return {"supported": (mgmt.model or "").lower() in config_originals.MODELS, "items": rows.all()}


@panel.post("/nas/{nas_id}/originals/{original_id}/download")
async def config_original_download(
    nas_id: int,
    original_id: int,
    body: ConfigOriginalDownload,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """One original as the device exported it, with its secrets."""
    nas, mgmt = await _backed_up_nas(db, nas_id)
    row = await db.get(ConfigOriginal, original_id)
    if row is None or row.nas_id != nas_id:
        raise HTTPException(status_code=404, detail="Version not found")
    try:
        content = config_originals.decrypt(row)
    except VaultKeyError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    label = re.sub(r"[^A-Za-z0-9._-]", "_", nas.shortname or oxidized.node_name(nas_id))
    extension = config_originals.MODELS.get((mgmt.model or "").lower(), "cfg")
    filename = f"{label}-{row.stored_at:%Y%m%d-%H%M%S}-original.{extension}"
    await _audit_read(
        db, current_user, nas, "config_original_download", {"original_id": original_id, "reason": body.reason}
    )
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )
