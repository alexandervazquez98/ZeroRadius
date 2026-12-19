"""Backup notifications (#197): the watcher turns backup state into notifications.

The watcher reads the backup status every minute on the primary. It creates
one notification per finished full backup and one per transition of the
backup status to alert, and never a duplicate after a backend restart.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import Notification
from app.services.backup_status import BackupRun, BackupStatus
from app.services.notifications import BackupWatcher


def ok_full(attempt="2026-12-05T02:30:40Z", **kw) -> BackupRun:
    return BackupRun(
        ok=True, last_attempt=attempt, last_success=attempt,
        file="20261205T023000Z.mbstream.gz", started_at="2026-12-05T02:30:00Z",
        finished_at=attempt, duration_seconds=40, size_bytes=5 * 1024 * 1024, **kw,
    )


def failed_full(attempt="2026-12-05T02:30:40Z") -> BackupRun:
    return BackupRun(
        ok=False, last_attempt=attempt, last_success="2026-12-04T02:30:40Z",
        error="Access denied for user 'root'", started_at="2026-12-05T02:30:00Z",
        finished_at=attempt, duration_seconds=40,
    )


BINLOGS = BackupRun(ok=True, last_attempt="2026-12-05T11:55:00Z", last_success="2026-12-05T11:55:00Z")


def healthy(full=None) -> BackupStatus:
    return BackupStatus(alert=False, full=full or ok_full(), binlogs=BINLOGS)


def in_alert(full=None, binlogs=BINLOGS, reasons=("binlogs not copied for more than 30 min",)) -> BackupStatus:
    return BackupStatus(alert=True, reasons=list(reasons), full=full or ok_full(), binlogs=binlogs)


@pytest.fixture
async def sessions(test_engine):
    maker = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        await db.execute(delete(Notification))
        await db.commit()
    return maker


async def rows(sessions) -> list[Notification]:
    async with sessions() as db:
        return list((await db.execute(select(Notification).order_by(Notification.id))).scalars())


async def test_a_successful_full_backup_creates_one_info_notification(sessions):
    watcher = BackupWatcher(sessions)

    await watcher.check(healthy())
    await watcher.check(healthy())

    (n,) = await rows(sessions)
    assert n.level == "info"
    assert n.source == "backup"
    assert n.title == "Full backup completed"
    for part in ("2026-12-05T02:30:00Z", "2026-12-05T02:30:40Z", "40 s", "5.0 MB"):
        assert part in n.message
    assert n.acked_at is None and n.acked_by is None


async def test_a_failed_full_backup_creates_one_error_notification(sessions):
    await BackupWatcher(sessions).check(in_alert(full=failed_full(), reasons=["last full backup failed"]))

    notes = await rows(sessions)
    errors = [n for n in notes if n.level == "error"]
    assert len(errors) == 1
    assert errors[0].title == "Full backup failed"
    assert "Access denied for user 'root'" in errors[0].message


async def test_a_run_recorded_before_the_upgrade_omits_the_missing_details(sessions):
    # full.json written by the previous zr-backup.sh has no start, duration or size.
    legacy = BackupRun(
        ok=True, last_attempt="2026-12-05T02:30:40Z", last_success="2026-12-05T02:30:40Z",
        file="20261205T023000Z.mbstream.gz",
    )

    await BackupWatcher(sessions).check(healthy(legacy))

    (n,) = await rows(sessions)
    assert n.title == "Full backup completed"
    assert n.message == "Finished 2026-12-05T02:30:40Z, file 20261205T023000Z.mbstream.gz."
    assert "unknown" not in n.message


async def test_each_new_full_backup_creates_its_own_notification(sessions):
    watcher = BackupWatcher(sessions)

    await watcher.check(healthy(ok_full("2026-12-05T02:30:40Z")))
    await watcher.check(healthy(ok_full("2026-12-06T02:30:40Z")))

    assert [n.level for n in await rows(sessions)] == ["info", "info"]


async def test_a_transition_to_alert_creates_one_warning(sessions):
    watcher = BackupWatcher(sessions)
    await watcher.check(healthy())

    await watcher.check(in_alert())
    await watcher.check(in_alert())  # staying in alert: nothing new

    warnings = [n for n in await rows(sessions) if n.level == "warning"]
    assert len(warnings) == 1
    assert warnings[0].title == "Backup alert"
    assert "binlogs not copied for more than 30 min" in warnings[0].message


async def test_a_success_while_in_alert_does_not_repeat_the_warning(sessions):
    watcher = BackupWatcher(sessions)
    await watcher.check(in_alert())
    fresher = BackupRun(ok=False, last_attempt="2026-12-05T12:30:00Z",
                        last_success="2026-12-05T12:25:00Z", error="disk full")

    await watcher.check(in_alert(binlogs=fresher))

    assert len([n for n in await rows(sessions) if n.level == "warning"]) == 1


async def test_a_new_alert_after_recovery_creates_a_new_warning(sessions):
    watcher = BackupWatcher(sessions)
    await watcher.check(in_alert())
    recovered = BackupRun(ok=True, last_attempt="2026-12-05T12:30:00Z", last_success="2026-12-05T12:30:00Z")
    await watcher.check(BackupStatus(alert=False, full=ok_full(), binlogs=recovered))

    await watcher.check(in_alert(binlogs=recovered))

    assert len([n for n in await rows(sessions) if n.level == "warning"]) == 2


async def test_a_restart_creates_no_duplicates(sessions):
    await BackupWatcher(sessions).check(in_alert())
    before = len(await rows(sessions))

    await BackupWatcher(sessions).check(in_alert())  # new watcher = restarted backend

    assert before == 2  # info for the run + warning for the alert
    assert len(await rows(sessions)) == before


async def test_regression_restart_mid_alert_after_a_binlog_copy_creates_no_duplicate(sessions):
    # The full backup failed; binlogs keep being copied while the alert lasts.
    failing = failed_full()
    await BackupWatcher(sessions).check(in_alert(full=failing, reasons=["last full backup failed"]))
    later = BackupRun(ok=True, last_attempt="2026-12-05T12:10:00Z", last_success="2026-12-05T12:10:00Z")

    await BackupWatcher(sessions).check(in_alert(full=failing, binlogs=later, reasons=["last full backup failed"]))

    assert len([n for n in await rows(sessions) if n.level == "warning"]) == 1


async def test_regression_a_second_unreadable_episode_creates_a_new_warning(sessions):
    watcher = BackupWatcher(sessions)
    unreadable = BackupStatus(alert=True, reasons=["backup status unreadable (full.json)"])
    await watcher.check(unreadable)
    await watcher.check(healthy())

    await watcher.check(unreadable)

    assert len([n for n in await rows(sessions) if n.level == "warning"]) == 2


async def test_recovery_while_the_backend_was_down_lets_a_new_alert_through(sessions):
    await BackupWatcher(sessions).check(in_alert())
    await BackupWatcher(sessions).check(healthy())  # restarted, alert gone

    await BackupWatcher(sessions).check(in_alert())  # restarted again, new alert

    assert len([n for n in await rows(sessions) if n.level == "warning"]) == 2


async def test_the_database_refuses_a_second_row_for_the_same_event(sessions):
    # Two workers that pass the existence check at once: the unique key keeps one.
    async with sessions() as db:
        db.add(Notification(level="info", source="backup", title="t", message="m", dedup_key="k"))
        await db.commit()
        db.add(Notification(level="info", source="backup", title="t", message="m", dedup_key="k"))
        with pytest.raises(IntegrityError):
            await db.commit()


async def test_no_full_backup_recorded_creates_only_the_alert(sessions):
    await BackupWatcher(sessions).check(BackupStatus(alert=True, reasons=["no backup recorded"]))

    (n,) = await rows(sessions)
    assert n.level == "warning"
    assert "no backup recorded" in n.message


# ---------------------------------------------------------------------------
# Startup gating: only the primary runs the backup service, so only its
# backend watches the backup state.
# ---------------------------------------------------------------------------


async def _started(monkeypatch, role):
    import app.main as main

    started = []

    def make(name):
        async def stub():
            started.append(name)
            await asyncio.sleep(3600)

        return stub

    for attr, name in (("_integrity_hash_loop", "integrity"), ("_syslog_integrity_loop", "syslog"),
                       ("_syslog_partition_loop", "partition"), ("_ha_beacon_loop", "beacon"),
                       ("_backup_watch_loop", "backup_watch")):
        monkeypatch.setattr(main, attr, make(name))
    monkeypatch.setenv("NODE_ROLE", role)
    await main.start_background_jobs()
    await asyncio.sleep(0)
    await main.stop_background_jobs()
    return started


async def test_the_watcher_runs_on_the_primary(monkeypatch):
    assert "backup_watch" in await _started(monkeypatch, "primary")


async def test_the_watcher_does_not_run_on_a_replica(monkeypatch):
    assert "backup_watch" not in await _started(monkeypatch, "replica")
