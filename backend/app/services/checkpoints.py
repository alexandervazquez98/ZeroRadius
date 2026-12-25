"""
Checkpoints of a change record (#357): the configuration version each NAS had
right before and right after the change.

Taking one asks Oxidized for a backup and stores the version that was current
when it finished, which may be an old one: Oxidized makes no commit when
nothing changed. Only a run that started after the request counts.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import math
from typing import Iterable, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import ChangeCheckpoint, ChangeRecordNas
from app.services import oxidized

logger = logging.getLogger(__name__)

UNKNOWN_START = "Oxidized did not say when the backup started. Restart its container and try again"


def run_seconds(job_time: Optional[str]) -> Optional[float]:
    """How long a run took, as the Oxidized hook reports it."""
    try:
        value = float(job_time or "")
    except ValueError:
        return None
    return value if math.isfinite(value) and 0 <= value < 86400 else None


async def _locked(db: AsyncSession, nas_id: int, *where) -> list[ChangeCheckpoint]:
    """Checkpoints of a NAS. The success and the commit of a run arrive at the
    same time: only a locking read sees what the other one just stored. The
    devices are read apart, so that a request being stored is not blocked."""
    devices = (
        await db.execute(select(ChangeRecordNas.id).where(ChangeRecordNas.nas_id == nas_id))
    ).scalars().all()
    if not devices:
        return []
    rows = await db.execute(
        select(ChangeCheckpoint).where(ChangeCheckpoint.change_nas_id.in_(devices), *where).with_for_update()
    )
    return list(rows.scalars())


async def _pending(db: AsyncSession, nas_id: int) -> list[ChangeCheckpoint]:
    return await _locked(db, nas_id, ChangeCheckpoint.state == "pending")


async def _settle(db: AsyncSession, row: ChangeCheckpoint, **values) -> None:
    """Update the checkpoint unless it was asked for again since it was read."""
    await db.execute(
        update(ChangeCheckpoint)
        .where(
            ChangeCheckpoint.id == row.id,
            ChangeCheckpoint.state == row.state,
            ChangeCheckpoint.requested_at == row.requested_at,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )


async def finish(
    db: AsyncSession,
    nas_id: int,
    *,
    now: datetime.datetime,
    job_time: Optional[str],
    commit: Optional[str] = None,
    error: Optional[str] = None,
) -> bool:
    """A run of the NAS ended: settle its pending checkpoints. The caller holds
    the lock on the NAS's status row and commits.

    True when one still waits because the run was already going when it was
    asked for. Oxidized ignores a request for a running NAS: ask again."""
    seconds = run_seconds(job_time)
    waiting = False
    for row in await _pending(db, nas_id):
        if seconds is None:
            error = UNKNOWN_START
        elif now - datetime.timedelta(seconds=seconds) < row.requested_at:
            waiting = True
            continue
        await _settle(
            db,
            row,
            state="failed" if error else "ok",
            error=error[:255] if error else None,
            commit=None if error else commit,
            run=(job_time or "")[:32] or None,
            finished_at=now,
        )
    return waiting


async def stored(db: AsyncSession, nas_id: int, *, job_time: Optional[str], commit: str) -> None:
    """A run stored a new version. Its success may have been reported first,
    with the version before it. The duration, down to nanoseconds, tells the run."""
    if run_seconds(job_time) is None:
        return
    run = (job_time or "")[:32]
    for row in await _locked(db, nas_id, ChangeCheckpoint.state == "ok", ChangeCheckpoint.run == run):
        await _settle(db, row, commit=commit)


async def ask_again(nas_id: int) -> None:
    """Best effort: the next scheduled run settles the checkpoint anyway."""
    try:
        await asyncio.to_thread(oxidized.request_backup, nas_id)
    except OSError as exc:
        logger.warning("Checkpoints: could not request a backup of NAS %s: %s", nas_id, exc)


def ask_all(nas_ids: Iterable[int]) -> dict[int, str]:
    """Request the backups one by one; the reason of each one refused. Blocking."""
    refused: dict[int, str] = {}
    down: Optional[str] = None
    for nas_id in nas_ids:
        if down is None:
            try:
                oxidized.request_backup(nas_id)
                continue
            except OSError as exc:
                logger.warning("Checkpoints: could not request a backup of NAS %s: %s", nas_id, exc)
                reason = oxidized.request_error(exc)
                refused[nas_id] = reason
                if reason == oxidized.NO_ANSWER:
                    down = reason  # do not wait for a timeout per NAS
        else:
            refused[nas_id] = down
    return refused
