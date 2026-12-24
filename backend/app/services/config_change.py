"""
Back up a NAS when its syslog reports a configuration change (#267).

The syslog ingest hands every batch to ``handle_ingested`` after it is stored.
A configuration-change message from a NAS with Backup on asks Oxidized to
back that node up next. Requests are debounced per NAS: the first change
schedules one request after ``OXIDIZED_CHANGE_DELAY_SECONDS`` (default 60),
and the changes that arrive meanwhile are covered by it, so a burst of edits
makes one backup of the final configuration.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Callable, Iterable, Optional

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


def is_config_change(program: Optional[str], message: str) -> bool:
    text = f"{program or ''} {message}".strip()
    return any(p.search(text) for p in CHANGE_PATTERNS)


class ChangeBackupScheduler:
    """One backup request per NAS per burst of changes."""

    def __init__(self, request: Callable[[int], None], delay: float) -> None:
        self._request = request
        self._delay = delay
        self._pending: dict[int, asyncio.Task] = {}

    def pending(self) -> set[int]:
        return set(self._pending)

    def notify(self, nas_id: int) -> None:
        if nas_id in self._pending:
            return  # the scheduled request will back up this change too
        self._pending[nas_id] = asyncio.create_task(self._later(nas_id))

    async def _later(self, nas_id: int) -> None:
        try:
            await asyncio.sleep(self._delay)
        finally:
            self._pending.pop(nas_id, None)
        try:
            await asyncio.to_thread(self._request, nas_id)
            logger.info("Config backup: configuration change on NAS %s, backup requested.", nas_id)
        except Exception as exc:
            logger.warning("Config backup: could not request a backup of NAS %s: %s", nas_id, exc)


def _request_backup(nas_id: int) -> None:
    from app.services.oxidized import request_backup

    request_backup(nas_id)


scheduler = ChangeBackupScheduler(
    request=_request_backup,
    delay=float(os.getenv("OXIDIZED_CHANGE_DELAY_SECONDS", "60")),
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
