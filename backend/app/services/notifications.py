"""
Global notifications (#197).

The primary's backend runs BackupWatcher every minute. It turns the backup
state (backup_status.get_backup_status) into notifications:

- each full backup that finished: `info` "Full backup completed" with start,
  end, duration and size, or `error` "Full backup failed" with the error;
- each transition of the backup status to alert: one `warning`;
- each transition to alert of the backups of a node (#335): one `warning` per
  node, from the report in its heartbeat;
- each transition to alert of the encrypted copy of the server files (#335).

Every notification carries a dedup_key naming the event that produced it, and
the column is unique, so a restarted backend or a second worker that sees the
same event again inserts nothing:

- a full backup run is named by its `last_attempt`;
- the alert in progress is `backup:alert:open`. When the backup status is
  back to normal the key becomes `backup:alert:<id>`, which frees it for the
  next alert. The open alert lives in the database, not in the process, so a
  restart in the middle of an alert finds it. The alert of a node uses
  `backup:node:<name>:open` in the same way.

Acknowledging is global: one admin marks a notification read for everyone.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Notification
from app.services.backup_status import BackupRun, BackupStatus
from app.services.node_backup import notify_reasons
from app.services.server_files import ServerFilesStatus

logger = logging.getLogger(__name__)

WATCH_INTERVAL_SECONDS = 60


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"  # pragma: no cover


def _run_line(run: BackupRun) -> str:
    # A run recorded before the upgrade has no start, duration or size: leave them out.
    finished = run.finished_at or run.last_attempt
    parts = [f"Started {run.started_at}, finished {finished}" if run.started_at else f"Finished {finished}"]
    if run.duration_seconds is not None:
        parts.append(f"took {run.duration_seconds} s")
    return ", ".join(parts)


def _full_notification(full: BackupRun) -> dict:
    key = f"backup:full:{full.last_attempt}"
    if full.ok:
        size = "" if full.size_bytes is None else f", size {_size(full.size_bytes)}"
        return dict(
            level="info", title="Full backup completed", dedup_key=key,
            message=f"{_run_line(full)}{size}, file {full.file}.",
        )
    return dict(
        level="error", title="Full backup failed", dedup_key=key,
        message=f"{_run_line(full)}. Error: {full.error or 'unknown error'}",
    )


OPEN_ALERT_KEY = "backup:alert:open"


def _alert_notification(status: BackupStatus) -> dict:
    return dict(
        level="warning", title="Backup alert", dedup_key=OPEN_ALERT_KEY,
        message="; ".join(status.reasons) or "backup status in alert",
    )


class BackupWatcher:
    """One instance per running backend; the state that matters is in the database."""

    def __init__(self, sessions: Callable[[], AsyncSession]):
        self._sessions = sessions
        # Only saves a query per minute; the dedup_key is what prevents repeats.
        self._last_full: Optional[str] = None

    async def check(self, status: BackupStatus) -> None:
        full = status.full
        if full is not None and full.last_attempt and full.last_attempt != self._last_full:
            await self._create(_full_notification(full))
            self._last_full = full.last_attempt
        if status.alert:
            await self._create(_alert_notification(status))
        else:
            await self._close_alert("backup:alert")

    async def check_nodes(self, rows: Iterable[Any], now: Optional[datetime] = None) -> None:
        now = now or datetime.now(timezone.utc)
        for row in rows:
            key = f"backup:node:{row.node_name}"
            reasons = notify_reasons(row, now)
            if reasons:
                await self._create(dict(
                    level="warning", title=f"Backup alert on {row.node_name}",
                    dedup_key=f"{key}:open", message="; ".join(reasons),
                ))
            else:
                await self._close_alert(key)

    async def check_server_files(self, status: ServerFilesStatus) -> None:
        """Encrypted copy of the server files (#335)."""
        key = "backup:server-files"
        if status.alert:
            await self._create(dict(
                level="warning", title="Server files copy", dedup_key=f"{key}:open",
                message="; ".join(status.reasons),
            ))
        else:
            await self._close_alert(key)

    async def _close_alert(self, key: str) -> None:
        open_key = f"{key}:open"
        async with self._sessions() as db:
            note_id = await db.scalar(
                select(Notification.id).where(Notification.dedup_key == open_key)
            )
            if note_id is None:
                return
            await db.execute(
                update(Notification)
                .where(Notification.id == note_id, Notification.dedup_key == open_key)
                .values(dedup_key=f"{key}:{note_id}")
            )
            await db.commit()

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
