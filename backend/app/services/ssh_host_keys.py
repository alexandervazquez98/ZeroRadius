"""
SSH host keys of the devices (#389).

The first key a NAS offers is trusted and stored. Another key later is refused:
it is kept as pending, one notification is raised per offered key, and only an
administrator can accept it. Automation and Oxidized use this one store.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Nas, NasManagement, NasSshHostKey
from app.services.audit import log_audit
from app.services.config_history import add_notification, nas_label
from app.services.device_access import effective_mgmt_ip, effective_port
from app.services.update_orders import naive_utc

AUTOMATIC = "automatic"
SOURCE = "ssh_host_key"
STORE_UNREADABLE = "SSH host key store cannot be read: not connected"
CHANGED_PREFIX = "SSH host key changed"  # the runner's own message starts with it too
CHANGED = (
    f"{CHANGED_PREFIX}: no credentials were sent. "
    "Accept the new key in Device Access after checking the device."
)
STALE_ACCEPT = "The pending key changed or is gone: reload and check it again"


class StoreUnreadable(Exception):
    """The stored keys cannot be read, so nothing may connect."""


@dataclass(frozen=True)
class Decision:
    trusted: bool
    reason: str | None = None


def fingerprint(key_type: str, public_key: str) -> str:
    """SHA256 fingerprint of a base64 public key blob, as OpenSSH writes it.

    Raises ValueError when the blob is not a key of ``key_type``.
    """
    try:
        blob = base64.b64decode(public_key, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Invalid public key") from None
    name = key_type.encode()
    head = len(name).to_bytes(4, "big") + name
    if not name or len(name) > 64 or len(blob) <= len(head) or not blob.startswith(head):
        raise ValueError("Invalid public key")
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return f"SHA256:{digest}"


async def stored(db: AsyncSession, nas_id: int, *, for_update: bool = False) -> NasSshHostKey | None:
    query = select(NasSshHostKey).where(NasSshHostKey.nas_id == nas_id)
    if for_update:
        query = query.with_for_update()
    return (await db.execute(query.execution_options(populate_existing=True))).scalar_one_or_none()


async def _address(db: AsyncSession, nas: Nas) -> str:
    mgmt = await db.get(NasManagement, nas.id)
    return f"{effective_mgmt_ip(nas, mgmt)}:{effective_port(mgmt) or 22}"


async def offered(db: AsyncSession, nas: Nas, key_type: str, public_key: str) -> Decision:
    """Decide on the key a device offered; the caller commits."""
    print_ = fingerprint(key_type, public_key)
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    address = await _address(db, nas)
    if await stored(db, nas.id) is None:
        # One first connection at a time: on MariaDB, several inserts of the same
        # key each keep a shared lock and then deadlock when they read the row.
        await db.execute(select(Nas.id).where(Nas.id == nas.id).with_for_update())
        try:
            async with db.begin_nested():
                db.add(NasSshHostKey(
                    nas_id=nas.id, address=address, key_type=key_type, public_key=public_key,
                    fingerprint=print_, accepted_at=now, accepted_by=AUTOMATIC,
                ))
            return Decision(True)
        except IntegrityError:
            pass  # another first connection stored its key first: compare with it
    row = await stored(db, nas.id, for_update=True)
    if row.public_key == public_key:
        row.address = address
        row.pending_type = row.pending_public_key = None
        row.pending_fingerprint = row.pending_seen_at = None
        return Decision(True)
    if row.pending_public_key != public_key:
        row.pending_type, row.pending_public_key = key_type, public_key
        row.pending_fingerprint, row.pending_seen_at = print_, now
    moved = "" if row.address == address else f" The stored key was accepted at {row.address}."
    name = nas_label(nas)
    # One per key offered against this accepted one: not one per attempt.
    event = hashlib.sha256(f"{row.fingerprint} {row.accepted_at.isoformat()} {print_}".encode()).hexdigest()
    await add_notification(
        db,
        level="warning",
        title=f"SSH host key changed: {name}",
        message=(
            f"{name} ({address}) offered the key {key_type} {print_} instead of "
            f"{row.key_type} {row.fingerprint}.{moved} Nothing is sent to it until an "
            "administrator accepts the new key in Device Access."
        ),
        dedup_key=f"hostkey:{nas.id}:{event}",
        source=SOURCE,
    )
    return Decision(False, CHANGED + moved)


async def accept(db: AsyncSession, nas_id: int, pending_fingerprint: str, username: str) -> str | None:
    """Accept exactly the pending key the administrator saw; the caller commits.

    Returns why it was refused, or None.
    """
    nas = await db.get(Nas, nas_id)
    row = await stored(db, nas_id, for_update=True) if nas is not None else None
    if row is None or row.pending_fingerprint != pending_fingerprint:
        return STALE_ACCEPT
    old = row.fingerprint
    row.key_type, row.public_key = row.pending_type, row.pending_public_key
    row.fingerprint = pending_fingerprint
    row.address = await _address(db, nas)
    row.accepted_at = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    row.accepted_by = username
    row.pending_type = row.pending_public_key = None
    row.pending_fingerprint = row.pending_seen_at = None
    await log_audit(
        db,
        admin_user=username,
        action="ssh_host_key_accept",
        table_affected="nas_ssh_host_keys",
        target_user=nas_label(nas),
        old_value={"nas_id": nas_id, "fingerprint": old},
        new_value={"nas_id": nas_id, "fingerprint": pending_fingerprint},
        commit=False,
    )
    return None
