"""
Change records and their reconciliation with config commits (#272).

A commit is registered when a change record of its NAS covers the time of the
change, which is not the time of the commit: a scheduled backup can store a
change up to an interval later.

- ``syslog``: the NAS reported the changes. All of them must be in the window.
- ``interval``: no message. The change happened at some point between the
  previous successful backup and the commit; the window must overlap it.

Callers commit a new commit or record before calling ``reconcile``, so when
both are stored at the same time the last one to finish sees the other.
"""

from __future__ import annotations

import datetime
from typing import Iterable, Optional

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import (
    ChangeRecord,
    ChangeRecordNas,
    ConfigCommit,
    Module,
    Nas,
    NasBackupStatus,
    NasManagement,
)
from app.services.change_author import authors_of, dump
from app.services.config_history import add_notification, changes_by_version, device_ips, nas_label

# A success this recent belongs to the run that made the commit: Oxidized
# sends both events at the same time and in any order.
SAME_RUN = datetime.timedelta(seconds=30)
# Clock and typing margin before a record counts as late.
LATE_AFTER = datetime.timedelta(minutes=5)
SOURCE = "change_control"
# Share of changes that must have a record.
TARGET_PERCENT = 90


def is_late(created_at: datetime.datetime, window_start: datetime.datetime) -> bool:
    return created_at > window_start + LATE_AFTER


def _previous_backup(status: NasBackupStatus, now: datetime.datetime) -> Optional[datetime.datetime]:
    last = status.last_success_at
    if last is not None and now - last < SAME_RUN:
        return status.previous_success_at
    return last


async def record_commit(
    db: AsyncSession, nas: Nas, status: NasBackupStatus, commit: str, now: datetime.datetime
) -> Optional[ConfigCommit]:
    """Store a commit with the time of its change, or None when it is already
    stored. The caller holds the lock on ``status`` and commits."""
    known = await db.scalar(
        select(ConfigCommit.id).where(ConfigCommit.nas_id == nas.id, ConfigCommit.commit == commit)
    )
    if known is not None:
        return None
    start = _previous_backup(status, now) or now
    mgmt = await db.get(NasManagement, nas.id)
    changes = (await changes_by_version(db, device_ips(nas, mgmt), [(commit, now)], start))[commit]
    authors = (await authors_of(db, {commit: changes}))[commit]
    row = ConfigCommit(
        nas_id=nas.id,
        nas_name=nas_label(nas),
        commit=commit,
        committed_at=now,
        first_change_at=changes[0]["received_at"] if changes else start,
        last_change_at=changes[-1]["received_at"] if changes else now,
        time_source="syslog" if changes else "interval",
        authors=dump(authors),
    )
    db.add(row)
    return row


def _covers():
    """SQL condition: the record's window covers the time of the commit."""
    return or_(
        and_(
            ConfigCommit.time_source == "syslog",
            ChangeRecord.window_start <= ConfigCommit.first_change_at,
            ChangeRecord.window_end >= ConfigCommit.last_change_at,
        ),
        and_(
            ConfigCommit.time_source == "interval",
            ChangeRecord.window_start <= ConfigCommit.last_change_at,
            ChangeRecord.window_end >= ConfigCommit.first_change_at,
        ),
    )


async def lock_links(db: AsyncSession) -> None:
    """Hold the links between commits and records until the transaction ends.

    Reconciling, cancelling and linking by hand run one at a time: each locks
    rows of both tables and ranges of their index, in different orders, which
    is a deadlock on MariaDB. The lock is the module's own row.
    """
    await db.execute(select(Module.key).where(Module.key == "change_control").with_for_update())


async def _reconcile(db: AsyncSession, *where) -> None:
    # First statement of the transaction: what is read next is up to date.
    await lock_links(db)
    rows = await db.execute(
        select(ConfigCommit.id, ChangeRecord.id)
        .join(ChangeRecordNas, ChangeRecordNas.nas_id == ConfigCommit.nas_id)
        .join(ChangeRecord, ChangeRecord.id == ChangeRecordNas.change_id)
        .where(ConfigCommit.change_id.is_(None), ChangeRecord.cancelled_at.is_(None), _covers(), *where)
        # The window that started last is the most specific one.
        .order_by(ChangeRecord.window_start.desc(), ChangeRecord.id.desc())
    )
    best: dict[int, int] = {}
    for commit_id, change_id in rows:
        best.setdefault(commit_id, change_id)
    for commit_id, change_id in best.items():
        await db.execute(
            update(ConfigCommit)
            .where(ConfigCommit.id == commit_id)
            .values(change_id=change_id)
            .execution_options(synchronize_session=False)
        )
    await db.commit()


async def reconcile(db: AsyncSession, commits: Iterable[ConfigCommit]) -> None:
    """Link each unregistered commit to the record that covers it, if any."""
    await _reconcile(db, ConfigCommit.id.in_([c.id for c in commits]))


async def reconcile_new_commit(db: AsyncSession, nas: Nas, commit: ConfigCommit) -> None:
    """Reconcile a commit just stored and notify it when no record covers it."""
    await reconcile(db, [commit])
    await db.refresh(commit)
    if commit.change_id is None:
        await add_notification(
            db,
            source=SOURCE,
            level="warning",
            title=f"Change without a record: {commit.nas_name}",
            message=(
                f"{commit.nas_name} ({nas.nasname}): the configuration changed and no change record "
                f"covers it, commit {commit.commit[:8]}. See Change Control."
            ),
            dedup_key=f"{SOURCE}:unregistered:{nas.id}:{commit.commit}",
        )
        await db.commit()


async def reconcile_record(db: AsyncSession, record_id: int) -> None:
    """Link the unregistered commits a new record covers."""
    await _reconcile(db, ChangeRecord.id == record_id)


async def release_commits(db: AsyncSession, record_id: int) -> list[ConfigCommit]:
    """Unlink the commits of a cancelled record; the caller commits and then
    reconciles them, so another record that covers them takes them."""
    commits = list(
        (
            # Locking read: it sees the links committed since the request started.
            await db.execute(
                select(ConfigCommit).where(ConfigCommit.change_id == record_id).with_for_update()
            )
        ).scalars()
    )
    for commit in commits:
        commit.change_id = None
        commit.linked_by = None
    return commits


async def weekly_report(db: AsyncSession, weeks: int, now: datetime.datetime) -> list[dict]:
    """Commits per week (Monday 00:00 UTC), current week first."""
    monday = (now - datetime.timedelta(days=now.weekday())).date()
    starts = [monday - datetime.timedelta(weeks=n) for n in range(weeks)]
    counts = {start: [0, 0] for start in starts}
    rows = await db.execute(
        select(ConfigCommit.committed_at, ConfigCommit.change_id).where(
            ConfigCommit.committed_at >= datetime.datetime.combine(starts[-1], datetime.time())
        )
    )
    for committed_at, change_id in rows:
        week = counts[committed_at.date() - datetime.timedelta(days=committed_at.weekday())]
        week[0] += 1
        week[1] += change_id is not None
    return [
        {
            "week_start": start,
            "total": total,
            "registered": registered,
            "percent": round(100 * registered / total, 1) if total else None,
        }
        for start, (total, registered) in counts.items()
    ]
