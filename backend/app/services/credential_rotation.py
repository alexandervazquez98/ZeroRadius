"""
Credential rotation (#270): per-device local emergency account.

Every NAS gets its own local account (unique username and password). The
engine logs in with the service account of the NAS credential profile and
rotates the local account A -> B without touching RADIUS users:

1. B is generated and stored (encrypted) as *pending* before the device is
   contacted.
2. ``create`` adds B and confirms it by reading the running config; if it is
   not confirmed the playbook removes it and A stays the current account.
3. B is promoted to current and A becomes *retiring* (committed).
4. ``delete`` removes A; a failure leaves ``cleanup_pending`` and the next
   rotation retries it.

The first rotation of a NAS only creates B: accounts that existed before are
never deleted. A NAS left ``rotating`` by a restart is resumed by reading the
device (``check``) before deciding. Passwords never reach a run record, a job
result, a log or the audit log.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import secrets
import string
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import (
    CredentialRotationJob,
    Nas,
    NasLocalAccount,
    NasManagement,
)
from app.services import ansible_engine
from app.services.audit import log_audit
from app.services.update_orders import naive_utc
from app.services.vault import get_vault

logger = logging.getLogger(__name__)

PLAYBOOK = "zr_local_account"
REVEAL_ROTATE_AFTER = datetime.timedelta(hours=8)
DEFAULT_RATE_SECONDS = 30
SYSTEM_ACTOR = "system"
JOB_INTERVAL_SECONDS = 5
SCAN_INTERVAL_SECONDS = 60
MSG_LIMIT = 200

_USERNAME_ALPHABET = string.ascii_lowercase + string.digits

Runner = ansible_engine.Runner
# A failed automatic rotation is tried again after this delay, not on every scan.
AUTO_RETRY_AFTER = datetime.timedelta(hours=1)
Sleep = Callable[[float], Awaitable[None]]


def _now() -> datetime.datetime:
    return naive_utc(datetime.datetime.now(datetime.timezone.utc))


def new_username() -> str:
    return "zr" + "".join(secrets.choice(_USERNAME_ALPHABET) for _ in range(6))


def new_password() -> str:
    # 16 characters (Moxa limit), URL-safe alphabet.
    return secrets.token_urlsafe(12)


def _dec(token: Optional[str]) -> Optional[str]:
    return get_vault().decrypt(token) if token else None


def _enc(value: Optional[str]) -> Optional[str]:
    return get_vault().encrypt(value) if value else None


async def nas_name(db: AsyncSession, nas_id: int) -> str:
    nas = await db.get(Nas, nas_id)
    if nas is None:
        return f"nas-{nas_id}"
    return nas.shortname or nas.nasname


async def supported_nas_ids(
    db: AsyncSession, *, category_id: Optional[int] = None, nas_ids: Optional[list[int]] = None
) -> list[int]:
    """NAS the engine can drive: management data, credentials and a known platform."""
    query = (
        select(Nas.id)
        .join(NasManagement, NasManagement.nas_id == Nas.id)
        .where(
            NasManagement.credential_profile_id.is_not(None),
            func.lower(NasManagement.model).in_(sorted(ansible_engine.PLATFORMS)),
        )
        .order_by(Nas.id)
    )
    if category_id is not None:
        query = query.where(Nas.category_id == category_id)
    if nas_ids is not None:
        query = query.where(Nas.id.in_(nas_ids))
    return list((await db.execute(query)).scalars().all())


# ---------------------------------------------------------------------------
# One device
# ---------------------------------------------------------------------------


def parse_summary(entry: Optional[dict]) -> Optional[dict]:
    """The ``ZR summary`` of a host result, or None when it did not get that far."""
    if not isinstance(entry, dict) or entry.get("status") not in ("ok", "changed"):
        return None
    try:
        summary = json.loads(entry.get("msg") or "")
    except ValueError:
        return None
    return summary if isinstance(summary, dict) and "action" in summary else None


async def _call(
    db: AsyncSession,
    nas_id: int,
    action: str,
    account: Optional[dict],
    *,
    actor: str,
    runner: Runner,
    extra_secrets: tuple[str, ...] = (),
    playbook: str = PLAYBOOK,
    extravars: Optional[dict] = None,
    radius: Optional[dict] = None,
    purpose: Optional[str] = None,
) -> tuple[dict, Optional[dict]]:
    """Run one playbook action on one NAS. Returns (host result, summary).

    The RADIUS secret rotation (#271) reuses this call with its own playbook,
    extra variables and ``radius`` host object instead of an ``account``.
    """
    # Every local password of the NAS is masked, sent or not.
    row = await db.get(NasLocalAccount, nas_id)
    if row is not None:
        extra_secrets = (*extra_secrets, _dec(row.password_enc) or "", _dec(row.pending_password_enc) or "")
    run = await ansible_engine.run_playbook(
        db,
        playbook=playbook,
        nas_ids=[nas_id],
        extravars={"zr_action": action, **(extravars or {})},
        host_accounts={nas_id: account} if account is not None else None,
        host_radius={nas_id: radius} if radius is not None else None,
        purpose=purpose or f"local account {action}",
        requested_by=actor,
        extra_secrets=extra_secrets,
        runner=runner,
    )
    entry = (run.host_results or [{}])[0]
    return entry, parse_summary(entry)


def _short(text: Any) -> str:
    return str(text or "")[:MSG_LIMIT]


async def check_nas(db: AsyncSession, nas_id: int, *, actor: str, runner: Runner) -> dict:
    """Dry run of one NAS: read the device, change nothing."""
    name = await nas_name(db, nas_id)
    row = await db.get(NasLocalAccount, nas_id)
    old = _dec(row.username_enc) if row is not None else None
    entry, summary = await _call(
        db,
        nas_id,
        "check",
        {"new_username": None, "new_password": None, "old_username": old},
        actor=actor,
        runner=runner,
    )
    if summary is not None and summary.get("ok"):
        return {"nas_id": nas_id, "name": name, "status": "passed", "msg": "ready to rotate"}
    if entry.get("status") == "skipped":
        return {"nas_id": nas_id, "name": name, "status": "skipped", "msg": _short(entry.get("msg"))}
    reason = (summary or {}).get("reason") or entry.get("msg") or entry.get("status")
    return {"nas_id": nas_id, "name": name, "status": "failed", "msg": _short(reason)}


async def _row(db: AsyncSession, nas_id: int) -> NasLocalAccount:
    row = await db.get(NasLocalAccount, nas_id)
    if row is None:
        now = _now()
        row = NasLocalAccount(nas_id=nas_id, state="none", generation=0, created_at=now, updated_at=now)
        db.add(row)
    return row


def _touch(row: NasLocalAccount, **fields: Any) -> None:
    for key, value in fields.items():
        setattr(row, key, value)
    row.updated_at = _now()


async def _delete_account(
    db: AsyncSession, nas_id: int, username: str, *, actor: str, runner: Runner
) -> Optional[str]:
    """Delete ``username`` from the device. Returns None on success, else why not."""
    entry, summary = await _call(
        db,
        nas_id,
        "delete",
        {"new_username": None, "new_password": None, "old_username": username},
        actor=actor,
        runner=runner,
    )
    if summary is not None and summary.get("ok"):
        return None
    return _short((summary or {}).get("reason") or entry.get("msg") or entry.get("status") or "delete failed")


async def _cleanup_retiring(db: AsyncSession, row: NasLocalAccount, *, actor: str, runner: Runner) -> bool:
    """Delete the retiring account A. True when nothing is left to delete."""
    old = _dec(row.retiring_username_enc)
    if not old:
        return True
    problem = await _delete_account(db, row.nas_id, old, actor=actor, runner=runner)
    if problem is None:
        _touch(row, retiring_username_enc=None, state="active", last_error=None)
        await db.commit()
        return True
    _touch(row, state="cleanup_pending", last_error=f"Old account not deleted: {problem}"[:255])
    await db.commit()
    return False


async def _resume_pending(db: AsyncSession, row: NasLocalAccount, *, actor: str, runner: Runner) -> Optional[dict]:
    """A rotation was interrupted: read the device before deciding.

    Returns a job result when the interrupted rotation was completed, or None
    when the pending account was discarded and a fresh rotation can start.
    """
    nas_id = row.nas_id
    name = await nas_name(db, nas_id)
    pending_user = _dec(row.pending_username_enc)
    pending_pass = _dec(row.pending_password_enc)
    entry, summary = await _call(
        db,
        nas_id,
        "check",
        {"new_username": pending_user, "new_password": None, "old_username": _dec(row.username_enc)},
        actor=actor,
        runner=runner,
        extra_secrets=(pending_pass or "",),
    )
    if summary is not None and summary.get("ok") and summary.get("new_present") is True:
        await _promote(db, row)
        retired = await _cleanup_retiring(db, row, actor=actor, runner=runner)
        return {
            "nas_id": nas_id,
            "name": name,
            "status": "rotated" if retired else "rotated_cleanup_pending",
            "msg": "resumed after an interruption" if retired else _short(row.last_error),
        }
    if summary is None:
        # The device could not be read: keep the pending account for the next try.
        _touch(row, state="failed", last_error="Interrupted rotation could not be checked"[:255])
        await db.commit()
        return {"nas_id": nas_id, "name": name, "status": "failed",
                "msg": "interrupted rotation could not be checked"}
    # B is not on the device (or cannot be told): drop it, removing it if it exists.
    if pending_user:
        await _delete_account(db, nas_id, pending_user, actor=actor, runner=runner)
    _touch(row, pending_username_enc=None, pending_password_enc=None,
           state="active" if row.username_enc else "none")
    await db.commit()
    return None


async def _promote(db: AsyncSession, row: NasLocalAccount) -> None:
    """B becomes the current account, A the retiring one (committed together)."""
    old = row.username_enc
    now = _now()
    _touch(
        row,
        retiring_username_enc=old,
        username_enc=row.pending_username_enc,
        password_enc=row.pending_password_enc,
        pending_username_enc=None,
        pending_password_enc=None,
        generation=(row.generation or 0) + 1,
        last_rotated_at=now,
        first_revealed_at=None,
        rotate_due_at=None,
        state="cleanup_pending" if old else "active",
        last_error=None,
    )
    await db.commit()


async def rotate_nas(db: AsyncSession, nas_id: int, *, actor: str, runner: Runner) -> dict:
    """Rotate the local account of one NAS following the S10 order."""
    name = await nas_name(db, nas_id)
    row = await _row(db, nas_id)

    # A leftover from a previous rotation comes first.
    if row.pending_username_enc:
        resumed = await _resume_pending(db, row, actor=actor, runner=runner)
        if resumed is not None:
            return resumed
    if row.retiring_username_enc and not await _cleanup_retiring(db, row, actor=actor, runner=runner):
        return {"nas_id": nas_id, "name": name, "status": "failed",
                "msg": "old account could not be deleted yet; retry later"}

    old_username = _dec(row.username_enc)
    user, password = new_username(), new_password()
    # B is stored before the device is contacted: a crash can always be resumed.
    _touch(row, pending_username_enc=_enc(user), pending_password_enc=_enc(password),
           state="rotating", last_error=None)
    await db.commit()

    entry, summary = await _call(
        db,
        nas_id,
        "create",
        {"new_username": user, "new_password": password, "old_username": old_username},
        actor=actor,
        runner=runner,
        extra_secrets=(password,),
    )
    if summary is None:
        # The device never answered with a verdict: B may exist, keep it to resume.
        reason = _short(entry.get("msg") or entry.get("status") or "device not reached")
        _touch(row, state="failed", last_error=reason[:255])
        await db.commit()
        return {"nas_id": nas_id, "name": name, "status": "failed", "msg": reason}
    if not summary.get("ok"):
        reason = _short(summary.get("reason") or "account not confirmed")
        cleanup = summary.get("cleanup")
        if cleanup == "failed":
            problem = await _delete_account(db, nas_id, user, actor=actor, runner=runner)
            cleanup = "removed" if problem is None else "failed"
        if cleanup == "failed":
            # B is still on the device: keep its name so the next rotation removes it.
            note = f"{reason}; the new account could not be removed yet"
            _touch(row, pending_username_enc=None, pending_password_enc=None,
                   retiring_username_enc=_enc(user), state="cleanup_pending", last_error=note[:255])
        else:
            note = reason
            _touch(row, pending_username_enc=None, pending_password_enc=None,
                   state="active" if row.username_enc else "none", last_error=note[:255])
        await db.commit()
        return {"nas_id": nas_id, "name": name, "status": "failed", "msg": _short(note)}

    await _promote(db, row)
    retired = await _cleanup_retiring(db, row, actor=actor, runner=runner)
    return {
        "nas_id": nas_id,
        "name": name,
        "status": "rotated" if retired else "rotated_cleanup_pending",
        "msg": "rotated" if retired else _short(row.last_error),
    }


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


async def _process_job(
    maker, job_id: int, *, runner: Runner, sleep: Sleep
) -> None:
    async with maker() as db:
        job = await db.get(CredentialRotationJob, job_id)
        job.state = "running"
        job.started_at = job.started_at or _now()
        job.results = list(job.results or [])
        await db.commit()
        done = {r["nas_id"] for r in job.results}
        todo = [i for i in job.nas_ids if i not in done]
        actor = job.requested_by
        kind = job.kind
        target = job.target or "local_account"
        rate = job.rate_seconds
        try:
            for position, nas_id in enumerate(todo):
                if position:
                    await sleep(rate)
                try:
                    if target == "radius_secret":
                        from app.services import radius_secret_rotation

                        if kind == "dry_run":
                            result = await radius_secret_rotation.check_nas(
                                db, nas_id, actor=actor, runner=runner
                            )
                        else:
                            result = await radius_secret_rotation.rotate_nas(
                                db, nas_id, actor=actor, runner=runner, sleep=sleep
                            )
                    elif kind == "dry_run":
                        result = await check_nas(db, nas_id, actor=actor, runner=runner)
                    else:
                        result = await rotate_nas(db, nas_id, actor=actor, runner=runner)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # one device never stops the job
                    logger.error("Rotation: NAS %s failed: %s", nas_id, type(exc).__name__)
                    await db.rollback()
                    result = {"nas_id": nas_id, "name": await nas_name(db, nas_id),
                              "status": "failed", "msg": "unexpected error"}
                if kind == "auto" and result["status"] == "failed":
                    account = await db.get(NasLocalAccount, nas_id)
                    if account is not None and account.rotate_due_at is not None:
                        account.rotate_due_at = _now() + AUTO_RETRY_AFTER
                if kind != "dry_run":
                    radius_job = target == "radius_secret"
                    await log_audit(
                        db,
                        admin_user=actor,
                        action="radius_secret_rotation_result" if radius_job else "local_credential_rotation",
                        table_affected="nas_secret_rotations" if radius_job else "nas_local_accounts",
                        target_user=result["name"],
                        new_value={"nas_id": nas_id, "status": result["status"],
                                   "msg": result["msg"]},
                        commit=False,
                    )
                job = await db.get(CredentialRotationJob, job_id)
                job.results = [*(job.results or []), result]
                await db.commit()
            job = await db.get(CredentialRotationJob, job_id)
            job.state = "done"
            job.finished_at = _now()
            await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Rotation: job %s failed: %s", job_id, type(exc).__name__)
            await db.rollback()
            job = await db.get(CredentialRotationJob, job_id)
            job.state = "failed"
            job.error = "The job could not be completed"
            job.finished_at = _now()
            await db.commit()


async def run_next_job(maker, *, runner: Runner = ansible_engine.post_run, sleep: Sleep = asyncio.sleep) -> bool:
    """Process the oldest pending job. Returns False when none is waiting."""
    async with maker() as db:
        job_id = (
            await db.execute(
                select(CredentialRotationJob.id)
                .where(CredentialRotationJob.state == "pending")
                .order_by(CredentialRotationJob.id)
                .limit(1)
            )
        ).scalar_one_or_none()
    if job_id is None:
        return False
    await _process_job(maker, job_id, runner=runner, sleep=sleep)
    return True


async def requeue_interrupted(maker) -> int:
    """Jobs left ``running`` by a restart go back to the queue.

    NAS already recorded are skipped; one left ``rotating`` is resumed by
    ``rotate_nas`` through a device check.
    """
    async with maker() as db:
        rows = (
            await db.execute(
                select(CredentialRotationJob).where(CredentialRotationJob.state == "running")
            )
        ).scalars().all()
        for job in rows:
            job.state = "pending"
        await db.commit()
        return len(rows)


async def scan_due(maker) -> Optional[int]:
    """Create one ``auto`` job for the NAS whose account is due. Returns its id."""
    async with maker() as db:
        now = _now()
        due = list(
            (
                await db.execute(
                    select(NasLocalAccount.nas_id)
                    .where(NasLocalAccount.rotate_due_at.is_not(None),
                           NasLocalAccount.rotate_due_at <= now)
                    .order_by(NasLocalAccount.nas_id)
                )
            ).scalars()
        )
        if not due:
            return None
        queued: set[int] = set()
        open_jobs = (
            await db.execute(
                select(CredentialRotationJob).where(
                    CredentialRotationJob.kind != "dry_run",
                    CredentialRotationJob.state.in_(["pending", "running"]),
                )
            )
        ).scalars()
        for job in open_jobs:
            queued.update(job.nas_ids)
        due = [i for i in due if i not in queued]
        if not due:
            return None
        job = CredentialRotationJob(
            kind="auto",
            scope="nas",
            nas_ids=due,
            rate_seconds=DEFAULT_RATE_SECONDS,
            state="pending",
            requested_by=SYSTEM_ACTOR,
            created_at=now,
        )
        db.add(job)
        await db.flush()
        await log_audit(
            db,
            admin_user=SYSTEM_ACTOR,
            action="credential_rotation_auto",
            table_affected="credential_rotation_jobs",
            target_user=str(job.id),
            new_value={"nas_ids": due, "reason": "rotation due after reveal"},
            commit=False,
        )
        await db.commit()
        return job.id


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------


async def _job_worker() -> None:
    from app.db.session import SessionLocal  # type: ignore[attr-defined]

    try:
        await requeue_interrupted(SessionLocal)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Rotation: could not requeue interrupted jobs: %s", type(exc).__name__)
    while True:
        try:
            while await run_next_job(SessionLocal):
                pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Rotation: job pass failed: %s", type(exc).__name__)
        await asyncio.sleep(JOB_INTERVAL_SECONDS)


async def _scan_worker() -> None:
    from app.db.session import SessionLocal  # type: ignore[attr-defined]

    while True:
        try:
            await scan_due(SessionLocal)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Rotation: due scan failed: %s", type(exc).__name__)
        await asyncio.sleep(SCAN_INTERVAL_SECONDS)


def _register() -> None:
    from app.services.modules import register_worker

    register_worker("credential_rotation", _job_worker)
    register_worker("credential_rotation", _scan_worker)


_register()
