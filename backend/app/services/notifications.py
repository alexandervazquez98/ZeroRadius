"""
Global notifications (#197).

The primary's backend runs BackupWatcher every minute. It turns the backup
state (backup_status.get_backup_status) into notifications:

- each full backup that finished: `info` "Full backup completed" with start,
  end, duration and size, or `error` "Full backup failed" with the error;
- each transition of the backup status to alert: one `warning`.

Every notification carries a dedup_key naming the event that produced it, and
the column is unique. A restarted backend, or a second worker, that sees the
same event again inserts nothing. An alert lasts until a backup succeeds, and a
success changes `last_success`, so the pair of `last_success` values names the
alert: the same alert keeps its key, a new one gets a new key.

Acknowledging is global: one admin marks a notification read for everyone.
"""

import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Notification
from app.services.backup_status import BackupRun, BackupStatus

logger = logging.getLogger(__name__)

WATCH_INTERVAL_SECONDS = 60


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _size(size_bytes: Optional[int]) -> str:
    if size_bytes is None:
        return "unknown"
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"  # pragma: no cover


def _run_line(run: BackupRun) -> str:
    duration = "unknown" if run.duration_seconds is None else f"{run.duration_seconds} s"
    return (
        f"Started {run.started_at or 'unknown'}, finished {run.finished_at or run.last_attempt}, "
        f"took {duration}"
    )


def _full_notification(full: BackupRun) -> dict:
    key = f"backup:full:{full.last_attempt}"
    if full.ok:
        return dict(
            level="info", title="Full backup completed", dedup_key=key,
            message=f"{_run_line(full)}, size {_size(full.size_bytes)}, file {full.file}.",
        )
    return dict(
        level="error", title="Full backup failed", dedup_key=key,
        message=f"{_run_line(full)}. Error: {full.error or 'unknown error'}",
    )


def _alert_notification(status: BackupStatus) -> dict:
    full = status.full.last_success if status.full else None
    binlogs = status.binlogs.last_success if status.binlogs else None
    return dict(
        level="warning", title="Backup alert", dedup_key=f"backup:alert:{full}|{binlogs}",
        message="; ".join(status.reasons) or "backup status in alert",
    )


class BackupWatcher:
    """Remembers the last backup state seen; one instance per running backend."""

    def __init__(self, sessions: Callable[[], AsyncSession]):
        self._sessions = sessions
        self._last_full: Optional[str] = None
        self._in_alert = False

    async def check(self, status: BackupStatus) -> None:
        full = status.full
        if full is not None and full.last_attempt and full.last_attempt != self._last_full:
            await self._create(_full_notification(full))
            self._last_full = full.last_attempt
        if status.alert and not self._in_alert:
            await self._create(_alert_notification(status))
        self._in_alert = status.alert

    async def _create(self, fields: dict) -> None:
        async with self._sessions() as db:
            exists = await db.scalar(
                select(Notification.id).where(Notification.dedup_key == fields["dedup_key"])
            )
            if exists is not None:
                return
            db.add(Notification(source="backup", **fields))
            try:
                await db.commit()
            except IntegrityError:
                # Another worker inserted the same event first.
                await db.rollback()
                return
            logger.info("Notification: %s: %s", fields["level"], fields["title"])


# ---------------------------------------------------------------------------
# Queries for the API
# ---------------------------------------------------------------------------


async def list_notifications(db: AsyncSession, unread: bool, skip: int, limit: int):
    stmt = select(Notification)
    count = select(func.count()).select_from(Notification)
    if unread:
        stmt = stmt.where(Notification.acked_at.is_(None))
        count = count.where(Notification.acked_at.is_(None))
    total = await db.scalar(count)
    rows = await db.execute(
        stmt.order_by(Notification.created_at.desc(), Notification.id.desc()).offset(skip).limit(limit)
    )
    return list(rows.scalars()), total or 0


async def unread_count(db: AsyncSession) -> int:
    return await db.scalar(
        select(func.count()).select_from(Notification).where(Notification.acked_at.is_(None))
    ) or 0


async def ack(db: AsyncSession, notification_id: int, username: str) -> Optional[Notification]:
    """Mark one notification read for everyone; the first acknowledgement is kept."""
    await db.execute(
        update(Notification)
        .where(Notification.id == notification_id, Notification.acked_at.is_(None))
        .values(acked_at=_utcnow(), acked_by=username)
    )
    await db.commit()
    return await db.get(Notification, notification_id, populate_existing=True)


async def ack_all(db: AsyncSession, username: str) -> int:
    result = await db.execute(
        update(Notification)
        .where(Notification.acked_at.is_(None))
        .values(acked_at=_utcnow(), acked_by=username)
    )
    await db.commit()
    return result.rowcount or 0
