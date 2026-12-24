"""
Logins of service accounts that ZeroRadius did not make (#358, step 1).

A service account is used only by config backups and automation runs. Every
minute the primary compares its accepted logins with that work and notifies
the ones that nothing explains. No login is rejected.

Backups are kept in memory, so logins from before the backend started are not
judged. Automation runs are in the database.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from collections import defaultdict
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import AutomationRun, Nas, NasManagement, RadPostAuth, RadUserGroup
from app.services.checkpoints import run_seconds
from app.services.config_history import add_notification, nas_label
from app.services.device_access import SERVICE_ACCOUNT_GROUP, host_of
from app.services.update_orders import naive_utc

logger = logging.getLogger(__name__)

SOURCE = "service_login"
INTERVAL_SECONDS = 60
BATCH = 500
# Longest attempt of Oxidized (its default "timelimit").
MAX_ATTEMPT = datetime.timedelta(minutes=5)
# A login is judged once the backup that made it has surely been reported.
SETTLE = MAX_ATTEMPT + datetime.timedelta(minutes=1)
# Oxidized reports only the last attempt: a login can belong to a failed one
# just before it.
RETRIES = datetime.timedelta(minutes=2)
# Logins are timed by the RADIUS node, in whole seconds; work, by this one.
CLOCKS = datetime.timedelta(seconds=30)
KEEP = datetime.timedelta(hours=24)

# NAS id -> (start, end) of its backups, UTC.
_runs: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = {}


def backup_ended(nas_id: int, end: datetime.datetime, job_time: Optional[str]) -> None:
    """A backup of the NAS ended, well or not."""
    seconds = run_seconds(job_time)
    length = MAX_ATTEMPT if seconds is None else datetime.timedelta(seconds=seconds)
    kept = [run for run in _runs.get(nas_id, ()) if run[1] > end - KEEP]
    _runs[nas_id] = [*kept, (end - length, end)]


def _by_backup(nas_ids: set[int], at: datetime.datetime) -> bool:
    return any(
        start - RETRIES <= at <= end + CLOCKS for nas_id in nas_ids for start, end in _runs.get(nas_id, ())
    )


async def _by_automation(db: AsyncSession, nas_ids: set[int], at: datetime.datetime) -> bool:
    targets = await db.execute(
        select(AutomationRun.target_nas_ids).where(
            AutomationRun.started_at <= at + CLOCKS,
            or_(AutomationRun.finished_at.is_(None), AutomationRun.finished_at >= at - CLOCKS),
        )
    )
    return any(nas_ids.intersection(ids) for ids in targets.scalars())


async def _devices(db: AsyncSession) -> tuple[dict[str, set[int]], dict[int, str]]:
    """NAS ids by address, and their names."""
    by_ip: dict[str, set[int]] = defaultdict(set)
    names: dict[int, str] = {}
    rows = await db.execute(
        select(Nas, NasManagement.mgmt_ip).outerjoin(NasManagement, NasManagement.nas_id == Nas.id)
    )
    for nas, mgmt_ip in rows.tuples():
        names[nas.id] = nas_label(nas)
        for ip in (host_of(nas.nasname), mgmt_ip):
            if ip:
                by_ip[ip].add(nas.id)
    return by_ip, names


async def _notify(db: AsyncSession, login: RadPostAuth, name: Optional[str]) -> None:
    ip = login.nas_ip_address
    source = (
        f", from {login.calling_station_id}. "
        if login.calling_station_id
        else ". The device did not send the source address. "
    )
    await add_notification(
        db,
        source=SOURCE,
        level="warning",
        title=f"Service account used outside a job: {login.username}",
        message=(
            f"{login.username} logged in to {f'{name} ({ip})' if name else ip} at "
            f"{login.authdate:%Y-%m-%d %H:%M:%S} UTC{source}"
            "No backup or automation run was working on that device. If nobody used the account by hand, "
            "change its password. Further logins to this device today are not notified: see System Audit."
        ),
        dedup_key=f"{SOURCE}:{login.username}:{ip}:{login.authdate:%Y-%m-%d}",
    )


class LoginWatch:
    """Judges each login once, in the order they were stored."""

    def __init__(self, started_at: datetime.datetime, last_id: int) -> None:
        self.started_at = started_at
        self.last_id = last_id
        self._newest = last_id  # at the previous check

    @classmethod
    async def start(cls, db: AsyncSession, now: datetime.datetime) -> "LoginWatch":
        return cls(now, await cls._newest_id(db))

    @staticmethod
    async def _newest_id(db: AsyncSession) -> int:
        return await db.scalar(select(func.max(RadPostAuth.id))) or 0

    async def check(self, db: AsyncSession, now: datetime.datetime) -> None:
        newest = await self._newest_id(db)
        logins = (
            await db.execute(
                select(RadPostAuth)
                .where(
                    RadPostAuth.id > self.last_id,
                    RadPostAuth.reply == "Access-Accept",
                    # Compared by the database, as RADIUS does with the groups of a user.
                    RadPostAuth.username.in_(
                        select(RadUserGroup.username).where(RadUserGroup.groupname == SERVICE_ACCOUNT_GROUP)
                    ),
                )
                .order_by(RadPostAuth.id)
                .limit(BATCH)
            )
        ).scalars().all()
        done = self.last_id
        by_ip, names = await _devices(db) if logins else ({}, {})
        for login in logins:
            if login.authdate > now - SETTLE:
                break  # judged in a later check, with the ones after it
            done = login.id
            # A node can store a login late; the backups of that time may be unknown.
            if login.authdate < max(self.started_at, now - KEEP):
                continue
            nas_ids = by_ip.get(login.nas_ip_address, set())
            if _by_backup(nas_ids, login.authdate) or await _by_automation(db, nas_ids, login.authdate):
                continue
            await _notify(db, login, names[min(nas_ids)] if nas_ids else None)
        else:
            if len(logins) < BATCH:
                # Nothing is waiting: do not read the logins of people again.
                done = max(done, self._newest)
        await db.commit()
        self.last_id = done
        self._newest = newest


async def _run_worker() -> None:
    from app.db.session import SessionLocal  # type: ignore[attr-defined]

    watch: Optional[LoginWatch] = None
    started_at = naive_utc()
    while True:
        try:
            async with SessionLocal() as db:
                if watch is None:
                    watch = await LoginWatch.start(db, started_at)
                else:
                    await watch.check(db, naive_utc())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the database is busy or restarting: next pass
            logger.warning("Service logins: check failed: %s", exc)
        await asyncio.sleep(INTERVAL_SECONDS)


def _register() -> None:
    from app.services.modules import register_worker

    register_worker("device_access", _run_worker)


_register()
