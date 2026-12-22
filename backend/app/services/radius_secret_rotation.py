"""
RADIUS shared secret rotation (#271): one NAS at a time.

The secret is changed on the device (playbook ``zr_radius_secret``) and in the
``nas`` table, then verified by a new login of the engine's service account
(which authenticates through RADIUS). Order per NAS:

1. The new secret and the current one are stored (encrypted) as *pending* and
   *previous* and committed before the device is contacted.
2. ``set`` changes the device. On success ``nas.secret`` becomes the new value
   (audited without the secret) and the NAS is *verifying*.
3. FreeRADIUS caches the client secret ``RADIUS_CLIENT_LIFETIME`` seconds, so
   the job waits that long (+30 s) and runs ``check``: a successful login
   proves both sides agree. Pending and previous are then cleared.
4. A failed verification puts ``nas.secret`` back to the previous value, waits
   again and runs ``check``: ok -> ``reverted`` (the device kept the old
   secret), otherwise ``manual`` (needs the local account of #270).
5. If ``set`` itself fails, ``nas.secret`` is untouched; ``check`` ok ->
   ``failed``, otherwise ``manual``. Exception: when every entry took the new
   secret and only a later step failed (``all_changed``), the old secret is
   already useless, so the rotation goes on with step 2 and keeps the problem
   in ``last_error`` (#306).

A profile that uses a RADIUS user (#303) can become unusable at any moment.
Then the device is not contacted, which says nothing about its secret: the
rotation does not start, or keeps its state and secrets and goes on the next
time it is requested.

A NAS left ``rotating`` or ``verifying`` by a restart is decided with the same
``check``. Secrets never reach a run record, a job result, a log or the audit.
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import string
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Nas, NasManagement, NasSecretRotation
from app.services import ansible_engine
from app.services.audit import log_audit
from app.services.device_access import credentials_problem
from app.services.credential_rotation import (
    Runner,
    Sleep,
    _call,
    _dec,
    _enc,
    _now,
    _short,
    nas_name,
)

PLAYBOOK = "zr_radius_secret"
SERVERS_ENV = "RADIUS_SERVER_ADDRESSES"
LIFETIME_ENV = "RADIUS_CLIENT_LIFETIME"
DEFAULT_LIFETIME_SECONDS = 60
VERIFY_MARGIN_SECONDS = 30
MAX_SERVERS = 4
SECRET_LENGTH = 32

_ALPHABET = string.ascii_letters + string.digits


def new_secret() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(SECRET_LENGTH))


def wait_seconds() -> int:
    """How long FreeRADIUS may still use the old secret, plus a margin."""
    try:
        lifetime = int(os.getenv(LIFETIME_ENV, "") or DEFAULT_LIFETIME_SECONDS)
    except ValueError:
        lifetime = DEFAULT_LIFETIME_SECONDS
    return max(lifetime, 0) + VERIFY_MARGIN_SECONDS


def radius_servers() -> tuple[list[str], Optional[str]]:
    """(ZeroRadius node addresses, problem). Read at use time."""
    raw = os.getenv(SERVERS_ENV, "").strip()
    if not raw:
        return [], f"{SERVERS_ENV} is not set"
    found: list[str] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            found.append(str(ipaddress.ip_address(item)))
        except ValueError:
            return [], f"{SERVERS_ENV} holds an invalid address"
    found = list(dict.fromkeys(found))
    if not found or len(found) > MAX_SERVERS:
        return [], f"{SERVERS_ENV} must hold 1 to {MAX_SERVERS} addresses"
    return found, None


def is_single_ip(nasname: str) -> bool:
    try:
        ipaddress.ip_address((nasname or "").strip())
    except ValueError:
        return False
    return True


MANUAL_REASON = "Needs manual review: resolve it before rotating again"
# A verification that does not answer is tried once more before reverting.
VERIFY_RETRY_SECONDS = 15


def ineligible_reason(
    nas: Optional[Nas],
    mgmt: Optional[NasManagement],
    servers_problem: Optional[str],
    rotation: Optional["NasSecretRotation"] = None,
) -> Optional[str]:
    """Why this NAS cannot be rotated, or None."""
    if nas is None:
        return "NAS not found"
    if rotation is not None and rotation.state == "manual":
        # Its stored secrets are the only copies left for the manual fix.
        return MANUAL_REASON
    if not is_single_ip(nas.nasname):
        return "The NAS is a range or a hostname, not a single IP"
    if mgmt is None or mgmt.credential_profile_id is None:
        return "No management data or credential profile"
    if ansible_engine.platform_of(mgmt.model) is None:
        return "Unsupported platform"
    return servers_problem


async def reason_for(db: AsyncSession, nas_id: int) -> Optional[str]:
    nas = await db.get(Nas, nas_id)
    mgmt = await db.get(NasManagement, nas_id)
    rotation = await db.get(NasSecretRotation, nas_id)
    return ineligible_reason(nas, mgmt, radius_servers()[1], rotation) or await credentials_problem(db, nas_id)


class _NotContacted(Exception):
    """The engine skipped the device, so its answer is unknown, not negative."""


# ---------------------------------------------------------------------------
# One device
# ---------------------------------------------------------------------------


async def _run(
    db: AsyncSession,
    nas_id: int,
    action: str,
    *,
    actor: str,
    runner: Runner,
    new: Optional[str] = None,
    known: tuple[str, ...] = (),
) -> tuple[dict, Optional[dict]]:
    """Run ``set`` or ``check`` through the shared engine call."""
    servers, _ = radius_servers()
    return await _call(
        db,
        nas_id,
        action,
        None,
        actor=actor,
        runner=runner,
        extra_secrets=known,
        playbook=PLAYBOOK,
        extravars={"zr_radius_servers": servers},
        radius={"new_secret": new if action == "set" else None},
        purpose=f"radius secret {action}",
    )


def _problem(entry: dict, summary: Optional[dict], default: str) -> str:
    return _short((summary or {}).get("reason") or entry.get("msg") or entry.get("status") or default)


async def _login_works(
    db: AsyncSession, nas_id: int, *, actor: str, runner: Runner, known: tuple[str, ...]
) -> tuple[bool, str]:
    entry, summary = await _run(db, nas_id, "check", actor=actor, runner=runner, known=known)
    if summary is not None and summary.get("ok"):
        return True, ""
    if entry.get("status") == "skipped":
        raise _NotContacted(_problem(entry, summary, "device skipped"))
    return False, _problem(entry, summary, "login failed")


async def check_nas(db: AsyncSession, nas_id: int, *, actor: str, runner: Runner) -> dict:
    """Dry run of one NAS: read the device, change nothing."""
    name = await nas_name(db, nas_id)
    reason = await reason_for(db, nas_id)
    if reason is not None:
        return {"nas_id": nas_id, "name": name, "status": "failed", "msg": _short(reason)}
    nas = await db.get(Nas, nas_id)
    row = await db.get(NasSecretRotation, nas_id)
    known = (nas.secret, _dec(row.pending_secret_enc) or "", _dec(row.previous_secret_enc) or "") if row else (nas.secret,)
    try:
        ok, why = await _login_works(db, nas_id, actor=actor, runner=runner, known=known)
    except _NotContacted as exc:
        ok, why = False, _short(exc)
    if ok:
        return {"nas_id": nas_id, "name": name, "status": "passed", "msg": "ready to rotate"}
    return {"nas_id": nas_id, "name": name, "status": "failed", "msg": why}


async def _row(db: AsyncSession, nas_id: int) -> NasSecretRotation:
    row = await db.get(NasSecretRotation, nas_id)
    if row is None:
        now = _now()
        row = NasSecretRotation(nas_id=nas_id, state="none", created_at=now, updated_at=now)
        db.add(row)
    return row


def _touch(row: NasSecretRotation, **fields: Any) -> None:
    for key, value in fields.items():
        setattr(row, key, value)
    row.updated_at = _now()


def _audit(db: AsyncSession, actor: str, nas: Nas, name: str, change: str):
    # The secret is never part of the audit entry.
    return log_audit(
        db,
        admin_user=actor,
        action="radius_secret_rotation",
        table_affected="nas",
        target_user=name,
        new_value={"nas_id": nas.id, "change": change},
        commit=False,
    )


def _result(nas_id: int, name: str, status: str, msg: str) -> dict:
    return {"nas_id": nas_id, "name": name, "status": status, "msg": _short(msg)}


async def _revert(
    db: AsyncSession, row: NasSecretRotation, nas: Nas, name: str, why: str,
    *, new: str, previous: str, actor: str, runner: Runner, sleep: Sleep,
) -> dict:
    """The new secret did not work: go back to the previous one and verify."""
    nas.secret = previous
    await _audit(db, actor, nas, name, "previous secret restored")
    _touch(row, state="verifying", last_error=f"Verification failed: {why}"[:255])
    await db.commit()
    return await _confirm_previous(db, row, nas, name, why, new=new, previous=previous,
                                   actor=actor, runner=runner, sleep=sleep)


async def _confirm_previous(
    db: AsyncSession, row: NasSecretRotation, nas: Nas, name: str, why: str,
    *, new: str, previous: str, actor: str, runner: Runner, sleep: Sleep,
) -> dict:
    """nas.secret is back to the previous secret: check the device still uses it."""
    await sleep(wait_seconds())
    ok, again = await _login_works(db, nas.id, actor=actor, runner=runner, known=(new, previous))
    if ok:
        _touch(row, state="reverted", pending_secret_enc=None, previous_secret_enc=None,
               last_error=f"Verification failed: {why}"[:255])
        await db.commit()
        return _result(nas.id, name, "reverted", f"verification failed, previous secret restored: {why}")
    note = f"Verification failed and the previous secret did not work either: {again}"
    _touch(row, state="manual", last_error=note[:255])
    await db.commit()
    return _result(nas.id, name, "manual", note)


async def _verify_new(
    db: AsyncSession, row: NasSecretRotation, nas: Nas, name: str,
    *, new: str, previous: str, actor: str, runner: Runner, sleep: Sleep,
) -> dict:
    await sleep(wait_seconds())
    ok, why = await _login_works(db, nas.id, actor=actor, runner=runner, known=(new, previous))
    if not ok:
        # A device that did not answer once is not yet a reason to revert.
        await sleep(VERIFY_RETRY_SECONDS)
        ok, why = await _login_works(db, nas.id, actor=actor, runner=runner, known=(new, previous))
    if not ok:
        return await _revert(db, row, nas, name, why, new=new, previous=previous,
                             actor=actor, runner=runner, sleep=sleep)
    # last_error was cleared when the rotation started: what it holds now is a warning of ``set``.
    warning = row.last_error
    _touch(row, state="done", pending_secret_enc=None, previous_secret_enc=None, last_rotated_at=_now())
    await db.commit()
    return _result(nas.id, name, "rotated", f"rotated and verified. {warning}" if warning else "rotated and verified")


async def _set_failed(
    db: AsyncSession, row: NasSecretRotation, nas: Nas, name: str, why: str,
    *, new: str, previous: str, actor: str, runner: Runner,
) -> dict:
    """The device was not changed (or not confirmed): nas.secret stays as it is."""
    ok, again = await _login_works(db, nas.id, actor=actor, runner=runner, known=(new, previous))
    if ok:
        _touch(row, state="failed", pending_secret_enc=None, previous_secret_enc=None,
               last_error=f"Secret not changed: {why}"[:255])
        await db.commit()
        return _result(nas.id, name, "failed", f"secret not changed: {why}")
    note = f"The change failed ({why}) and the device could not be verified: {again}"
    _touch(row, state="manual", last_error=note[:255])
    await db.commit()
    return _result(nas.id, name, "manual", note)


async def _recover(
    db: AsyncSession, row: NasSecretRotation, nas: Nas, name: str,
    *, actor: str, runner: Runner, sleep: Sleep,
) -> dict:
    """A restart left the NAS rotating or verifying: decide with ``check``."""
    new, previous = _dec(row.pending_secret_enc), _dec(row.previous_secret_enc)
    if not new or not previous:
        _touch(row, state="manual", last_error="Interrupted rotation lost its secrets"[:255])
        await db.commit()
        return _result(nas.id, name, "manual", "interrupted rotation lost its secrets")
    if row.state == "verifying" and nas.secret == previous and new != previous:
        # The restart came while the previous secret was being verified again.
        return await _confirm_previous(db, row, nas, name, row.last_error or "verification failed",
                                       new=new, previous=previous, actor=actor, runner=runner, sleep=sleep)
    if row.state == "verifying" or nas.secret == new:
        return await _verify_new(db, row, nas, name, new=new, previous=previous,
                                 actor=actor, runner=runner, sleep=sleep)
    return await _set_failed(db, row, nas, name, "interrupted before the device was confirmed",
                             new=new, previous=previous, actor=actor, runner=runner)


async def rotate_nas(
    db: AsyncSession, nas_id: int, *, actor: str, runner: Runner, sleep: Sleep
) -> dict:
    """Rotate the RADIUS secret of one NAS following the order of the module."""
    try:
        return await _rotate(db, nas_id, actor=actor, runner=runner, sleep=sleep)
    except _NotContacted as exc:
        # State and secrets stay as they are: the next request goes on from here.
        return _result(nas_id, await nas_name(db, nas_id), "failed",
                       f"Not verified, rotate again when solved: {exc}")


async def _rotate(
    db: AsyncSession, nas_id: int, *, actor: str, runner: Runner, sleep: Sleep
) -> dict:
    name = await nas_name(db, nas_id)
    reason = await reason_for(db, nas_id)
    if reason is not None:
        return _result(nas_id, name, "failed", reason)
    nas = await db.get(Nas, nas_id)
    row = await _row(db, nas_id)
    if row.state in ("rotating", "verifying"):
        return await _recover(db, row, nas, name, actor=actor, runner=runner, sleep=sleep)

    previous, new = nas.secret, new_secret()
    # Both secrets are stored before the device is contacted: a crash can be decided.
    _touch(row, pending_secret_enc=_enc(new), previous_secret_enc=_enc(previous),
           state="rotating", last_error=None)
    await db.commit()

    entry, summary = await _run(db, nas_id, "set", actor=actor, runner=runner, new=new,
                                known=(new, previous))
    if entry.get("status") == "skipped":
        why = _problem(entry, summary, "device skipped")
        _touch(row, state="failed", pending_secret_enc=None, previous_secret_enc=None,
               last_error=f"Secret not changed: {why}"[:255])
        await db.commit()
        return _result(nas_id, name, "failed", f"secret not changed: {why}")
    ok = summary is not None and bool(summary.get("ok"))
    all_changed = summary is not None and summary.get("all_changed") is True
    if summary is not None and summary.get("unknown") is True:
        # A key was sent and never answered. A login proves nothing (the device may fail
        # over to another server), so both secrets are kept for the manual review.
        note = f"The change could not be confirmed: {_problem(entry, summary, 'no answer')}"
        _touch(row, state="manual", last_error=note[:255])
        await db.commit()
        return _result(nas_id, name, "manual", note)
    if summary is not None and not ok and not all_changed and summary.get("servers_changed"):
        # Some entries took the new secret and others did not: no single value fits.
        note = f"Partly applied on the device ({_problem(entry, summary, 'command rejected')}); fix it by hand"
        _touch(row, state="manual", last_error=note[:255])
        await db.commit()
        return _result(nas_id, name, "manual", note)
    if not ok and not all_changed:
        return await _set_failed(db, row, nas, name, _problem(entry, summary, "device not changed"),
                                 new=new, previous=previous, actor=actor, runner=runner)

    nas.secret = new
    await _audit(db, actor, nas, name, "secret changed")
    warning = None if ok else f"Check that the device saved its configuration: {_problem(entry, summary, 'not confirmed')}"
    _touch(row, state="verifying", last_error=warning and warning[:255])
    await db.commit()
    return await _verify_new(db, row, nas, name, new=new, previous=previous,
                             actor=actor, runner=runner, sleep=sleep)
