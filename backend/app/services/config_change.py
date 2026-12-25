"""
Back up a NAS when its syslog reports a configuration change (#267).

The syslog ingest hands every batch to ``handle_ingested`` after it is stored.
A configuration-change message from a NAS with Backup on asks Oxidized to
back that node up next. Requests are debounced per NAS: the first change
schedules one request after ``OXIDIZED_CHANGE_DELAY_SECONDS`` (default 60),
and the changes that arrive meanwhile are covered by it, so a burst of edits
makes one backup of the final configuration.

When that backup fails because the device could not be reached (a Moxa switch
accepts one SSH session at a time), it is requested again 2, 5 and 15 minutes
after the failure was reported (#329). Only the request made for a change
starts this; a success ends it. All of it is kept in memory: a restart forgets
it and the scheduled round covers the change.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Awaitable, Callable, Iterable, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Nas, NasManagement

logger = logging.getLogger(__name__)

# One pattern per vendor message; matched against "program message".
CHANGE_PATTERNS = (
    # Cisco IOS / IOS-XE: leaving configuration mode.
    re.compile(r"%SYS-5-CONFIG_I\b"),
    # Cisco NX-OS.
    re.compile(r"%VSHD-5-VSHD_SYSLOG_CONFIG_I\b"),
    # MikroTik RouterOS, topic "system": "filter rule added by admin".
    re.compile(r"^system(?:,[a-z]+)* .*\b(?:added|changed|removed|moved) by \S+$"),
    # Moxa: "Configuration change activated by [WEB VLAN]"; older firmware sends
    # no suffix. The optional first word is the program, when the message has one.
    re.compile(r"^(?:\S+ )?Configuration change activated\b"),
)


# Seconds after the first failed change backup at which it is requested again.
RETRY_DELAYS = (2 * 60, 5 * 60, 15 * 60)

# Oxidized error classes meaning the device was not reached. Anything else is not
# retried, above all a refused password: repeating it can lock the account.
# Oxidized's status does not tell them apart (no_connection covers both).
CONNECTION_ERRORS = frozenset({
    "Errno::ECONNREFUSED",
    "Errno::ECONNRESET",
    "Errno::EHOSTUNREACH",
    "Errno::ENETUNREACH",
    "Errno::EPIPE",
    "Errno::ETIMEDOUT",
    "Net::OpenTimeout",
    "Net::ReadTimeout",
    "Net::SSH::ConnectionTimeout",
    "Net::SSH::Disconnect",
    "Timeout::Error",
})


def is_config_change(program: Optional[str], message: str) -> bool:
    text = f"{program or ''} {message}".strip()
    return any(p.search(text) for p in CHANGE_PATTERNS)


class ChangeBackupScheduler:
    """One backup request per NAS per burst of changes, and its retries."""

    def __init__(
        self,
        request: Callable[[int], None],
        delay: float,
        allowed: Optional[Callable[[int], Awaitable[bool]]] = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._request = request
        self._delay = delay
        self._allowed = allowed  # asked again when each retry fires
        self._sleep = sleep
        self._pending: dict[int, asyncio.Task] = {}
        self._waiting: set[int] = set()  # asked for a change, no result yet
        self._retries: dict[int, asyncio.Task] = {}

    def pending(self) -> set[int]:
        return set(self._pending)

    def retrying(self) -> set[int]:
        return set(self._retries)

    def succeeded(self, nas_id: int) -> None:
        """Any successful backup: there is nothing left to retry."""
        self._waiting.discard(nas_id)
        self._stop_retries(nas_id)

    def failed(self, nas_id: int, err_type: Optional[str]) -> None:
        """Any failed backup; retries start only for one asked for a change."""
        for_change = nas_id in self._waiting
        self._waiting.discard(nas_id)
        if err_type not in CONNECTION_ERRORS:
            self._stop_retries(nas_id)
        elif for_change and nas_id not in self._retries:
            self._retries[nas_id] = asyncio.create_task(self._retry(nas_id))

    def _stop_retries(self, nas_id: int) -> None:
        task = self._retries.pop(nas_id, None)
        if task:
            task.cancel()

    def notify(self, nas_id: int) -> None:
        if nas_id in self._pending:
            return  # the scheduled request will back up this change too
        self._pending[nas_id] = asyncio.create_task(self._later(nas_id))

    async def _later(self, nas_id: int) -> None:
        try:
            await self._sleep(self._delay)
        finally:
            self._pending.pop(nas_id, None)
        # Before asking: the result may arrive before the answer to the request.
        self._waiting.add(nas_id)
        try:
            await asyncio.to_thread(self._request, nas_id)
            logger.info("Config backup: configuration change on NAS %s, backup requested.", nas_id)
        except Exception as exc:
            self._waiting.discard(nas_id)
            logger.warning("Config backup: could not request a backup of NAS %s: %s", nas_id, exc)

    async def _retry(self, nas_id: int) -> None:
        waited = 0
        try:
            for after in RETRY_DELAYS:
                await self._sleep(after - waited)
                waited = after
                try:
                    if self._allowed and not await self._allowed(nas_id):
                        return
                    await asyncio.to_thread(self._request, nas_id)
                    logger.info("Config backup: backup of NAS %s requested again after a failure.", nas_id)
                except Exception as exc:
                    logger.warning("Config backup: could not request a backup of NAS %s: %s", nas_id, exc)
        finally:
            if self._retries.get(nas_id) is asyncio.current_task():
                del self._retries[nas_id]


def _request_backup(nas_id: int) -> None:
    from app.services.oxidized import request_backup

    request_backup(nas_id)


async def _retry_allowed(nas_id: int) -> bool:
    """The module is on and Oxidized still backs this NAS up."""
    from app.db.session import SessionLocal  # type: ignore[attr-defined]
    from app.services.modules import is_enabled
    from app.services.oxidized import eligible_nodes

    async with SessionLocal() as db:
        if not await is_enabled(db, "config_backup"):
            return False
        return (await db.execute(eligible_nodes().where(Nas.id == nas_id))).first() is not None


scheduler = ChangeBackupScheduler(
    request=_request_backup,
    delay=float(os.getenv("OXIDIZED_CHANGE_DELAY_SECONDS", "60")),
    allowed=_retry_allowed,
)


async def handle_ingested(db: AsyncSession, events: Iterable) -> None:
    """Request a backup of each backed-up NAS whose batch reports a change."""
    ips = {e.device_ip for e in events if is_config_change(e.program, e.message)}
    if not ips:
        return
    from app.services.modules import is_enabled

    if not await is_enabled(db, "config_backup"):
        return
    rows = await db.execute(
        select(Nas.id)
        .join(NasManagement, NasManagement.nas_id == Nas.id)
        .where(NasManagement.backup_enabled.is_(True))
        .where(or_(Nas.nasname.in_(ips), NasManagement.mgmt_ip.in_(ips)))
    )
    for nas_id in rows.scalars():
        scheduler.notify(nas_id)
