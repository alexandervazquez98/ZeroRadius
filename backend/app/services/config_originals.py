"""
Original configurations of the config backup module (#370).

Some Oxidized models send the configuration exactly as the device exported it,
secrets included, before removing them from the copy stored in Git. It is
encrypted with the vault key (``ZR_VAULT_KEY``) and never stored without one.
"""

from __future__ import annotations

import datetime
import logging

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import ConfigOriginal, Nas
from app.services.update_orders import naive_utc
from app.services.vault import Vault, VaultKeyError, get_vault

logger = logging.getLogger(__name__)

# Different versions kept per NAS.
KEEP = 10
# Encrypted it must fit in a MEDIUMTEXT (16 MiB).
MAX_BYTES = 10 * 1024 * 1024
# Oxidized models that send the original, with the extension of its file.
MODELS = {"cambiumepmp": "json"}


def decrypt(row: ConfigOriginal) -> bytes:
    return get_vault().decrypt_bytes(row.content_enc)


def _same(vault: Vault, row: ConfigOriginal, content: bytes) -> bool:
    try:
        return vault.decrypt_bytes(row.content_enc) == content
    except VaultKeyError:
        return False  # stored with a lost key: keep a copy that can be read


async def store(db: AsyncSession, nas_id: int, content: bytes) -> None:
    """Store ``content`` when it differs from the last one. Does not commit.

    Raises VaultKeyError without a valid key."""
    vault = get_vault()
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    # Two deliveries of the same NAS at once would both be stored.
    await db.execute(select(Nas.id).where(Nas.id == nas_id).with_for_update())
    rows = select(ConfigOriginal).where(ConfigOriginal.nas_id == nas_id).order_by(ConfigOriginal.id.desc())
    last = (await db.execute(rows.limit(1).with_for_update())).scalar_one_or_none()
    if last is not None and _same(vault, last, content):
        last.last_seen_at = now
        return
    db.add(
        ConfigOriginal(
            nas_id=nas_id,
            content_enc=vault.encrypt_bytes(content),
            size_bytes=len(content),
            stored_at=now,
            last_seen_at=now,
        )
    )
    await db.flush()
    ids = select(ConfigOriginal.id).where(ConfigOriginal.nas_id == nas_id).order_by(ConfigOriginal.id.desc())
    old = (await db.execute(ids.offset(KEEP).limit(1000))).scalars().all()
    if old:
        await db.execute(delete(ConfigOriginal).where(ConfigOriginal.id.in_(old)))


async def reencrypt(db: AsyncSession) -> tuple[int, int]:
    """Encrypt again, with the first key, what an older key encrypted.

    Returns how many were encrypted again and how many no key can read; those
    are left as they are."""
    vault = get_vault()
    done = unreadable = 0
    # One at a time: each can take several MiB.
    for original_id in (await db.execute(select(ConfigOriginal.id))).scalars().all():
        token = await db.scalar(select(ConfigOriginal.content_enc).where(ConfigOriginal.id == original_id))
        if token is None or vault.is_current(token):
            continue
        try:
            rotated = vault.rotate(token)
        except VaultKeyError:
            unreadable += 1
            continue
        # An UPDATE, not the ORM: the row may have been deleted meanwhile.
        result = await db.execute(
            update(ConfigOriginal)
            .where(ConfigOriginal.id == original_id)
            .values(content_enc=rotated)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        done += result.rowcount
    return done, unreadable


async def reencrypt_at_start() -> None:
    """A new key means a recreated backend, so once per start is enough."""
    from app.db.session import SessionLocal  # type: ignore[attr-defined]

    try:
        async with SessionLocal() as db:
            done, unreadable = await reencrypt(db)
    except Exception as exc:
        logger.error("Original configurations: could not check their key: %s", exc)
        return
    logger.info("Original configurations: %d encrypted again with the first key.", done)
    if unreadable:
        logger.error("Original configurations: %d cannot be read with the current keys.", unreadable)
