"""
Detect device restarts in the syslog batches and record them (#362).

The syslog ingest hands every batch to ``handle_ingested`` after it is stored.
``detect`` works in memory, so a batch without restart messages costs no query.

The messages of one device received within ``RESTART_WINDOW`` of a record are
the same restart. A restart is a cold start until a command message arrives for
it, before or after the start messages. docs/device-restarts.md lists the
messages recognized per vendor.
"""

from __future__ import annotations

import asyncio
import datetime
import re
from typing import Iterable, NamedTuple, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import DeviceRestart, Nas, NasManagement, Notification
from app.services.config_history import add_notification, nas_label

SOURCE = "device_restarts"
COMMAND = "command"
COLD_START = "cold_start"
RESTART_WINDOW = datetime.timedelta(minutes=10)

# One detection at a time, so two ingests cannot record the same restart. The
# backend runs a single process, as the ingest lock in the syslog router assumes.
_LOCK = asyncio.Lock()

# Patterns are matched against "program message", anchored where the vendor puts
# the text, so that a message that only quotes another one is not a restart.
# A mnemonic may arrive as the program or at the start of the message.
_MNEMONIC_START = r"(?:^|: )"
# MikroTik: "system,info <message>".
_ROUTEROS = r"^system(?:,[a-z]+)* "
# Aruba and Cambium: an optional event number, program or "system:" before the text.
_PREFIXED = r"(?:^(?:\S+ )?|: )"

_COMMAND_PATTERNS = tuple(re.compile(p) for p in (
    # Cisco IOS / IOS-XE. The user is absent in "by console." and SNMP reloads.
    _MNEMONIC_START + r"%SYS-5-RELOAD:? Reload requested(?: by (?P<user>\S+))?",
    r"^Reload requested by (?P<user>\S+)",
    # MikroTik: "router rebooted by ssh-cmd:admin@192.0.2.1/reboot".
    _ROUTEROS + r"router rebooted by (?:[\w-]+:)?(?P<user>[^@/\s]+)",
    # ArubaOS-Switch.
    _PREFIXED + r"Operator (?:cold reboot|warm reload)\b",
    # Moxa: a restart without loss of power.
    _PREFIXED + r"(?:System )?[Ww]arm [Ss]tart(?: by .+)?\.?$",
    # Cambium PMP / PTP and cnPilot.
    r"\bReboot from Webpage$",
    _PREFIXED + r"Administrator initiated system reboot",
))

_START_PATTERNS = tuple(re.compile(p) for p in (
    # Cisco IOS / IOS-XE.
    _MNEMONIC_START + r"%SYS-5-RESTART\b",
    _MNEMONIC_START + r"%SNMP-5-COLDSTART\b",
    # MikroTik.
    _ROUTEROS + r"router (?:was )?rebooted without proper shutdown",
    _ROUTEROS + r"router rebooted$",
    _ROUTEROS + r"System rebooted because of .*watchdog",
    # ArubaOS-Switch.
    _PREFIXED + r"System went down\b",
    _PREFIXED + r"System reboot due to Power Failure",
    # Moxa.
    _PREFIXED + r"(?:System )?[Cc]old [Ss]tart\.?$",
    # Cambium PMP / PTP and cnPilot.
    _PREFIXED + r"System Reset Exception\b",
    _PREFIXED + r"SYSTEM STARTUP\b",
    # Cambium PTP 700: it restarts on its own, the reason follows.
    r"^(?:\S+ )?event; (?:sys_reboot|cold_start); ",
    _PREFIXED + r"System rebooted due to watchdog reset",
    _PREFIXED + r"Restarting system, free memory .*lower than threshold",
))


class Restart(NamedTuple):
    at: datetime.datetime
    ip: str
    type: str
    user: Optional[str]
    message: str


def detect(program: Optional[str], message: str) -> Optional[tuple[str, Optional[str]]]:
    """(type, user) of a restart message, or None."""
    text = f"{program or ''} {message}".strip()
    for pattern in _COMMAND_PATTERNS:
        match = pattern.search(text)
        if match:
            user = (match.groupdict().get("user") or "").rstrip(".,")
            # "Reload requested by console." names a line, not a user.
            return COMMAND, user[:128] if user and user != "console" else None
    if any(p.search(text) for p in _START_PATTERNS):
        return COLD_START, None
    return None


def _utc(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _restarts_in(events: Iterable) -> list[Restart]:
    found = []
    for event in events:
        kind = detect(event.program, event.message)
        if kind:
            text = f"{event.program or ''} {event.message}".strip()
            found.append(Restart(_utc(event.received_at), event.device_ip, *kind, text))
    return sorted(found, key=lambda r: r.at)


async def _nas_by_ip(db: AsyncSession, ips: set[str]) -> dict[str, Nas]:
    """The registered NAS of each address: by nasname, else by management address."""
    rows = (
        await db.execute(
            select(Nas, NasManagement.mgmt_ip)
            .outerjoin(NasManagement, NasManagement.nas_id == Nas.id)
            .where(or_(Nas.nasname.in_(ips), NasManagement.mgmt_ip.in_(ips)))
            .order_by(Nas.id)
        )
    ).all()
    found: dict[str, Nas] = {}
    for nas, _ in rows:
        if nas.nasname in ips:
            found.setdefault(nas.nasname, nas)
    for nas, mgmt_ip in rows:
        if mgmt_ip in ips:
            found.setdefault(mgmt_ip, nas)
    return found


async def _same_restart(db: AsyncSession, restart: Restart, nas: Optional[Nas]) -> Optional[DeviceRestart]:
    device = DeviceRestart.nas_ip == restart.ip
    if nas is not None:
        device = or_(device, DeviceRestart.nas_id == nas.id)
    return await db.scalar(
        select(DeviceRestart)
        .where(device)
        .where(DeviceRestart.restarted_at >= restart.at - RESTART_WINDOW)
        .where(DeviceRestart.restarted_at <= restart.at + RESTART_WINDOW)
        .order_by(DeviceRestart.restarted_at.desc())
        .limit(1)
    )


def _dedup_key(record: DeviceRestart) -> str:
    return f"{SOURCE}:cold_start:{record.id}"


def _device(record: DeviceRestart) -> str:
    if record.nas_name == record.nas_ip:
        return record.nas_ip
    return f"{record.nas_name} ({record.nas_ip})"


async def _notify_cold_start(db: AsyncSession, record: DeviceRestart) -> None:
    await add_notification(
        db,
        source=SOURCE,
        level="warning",
        title=f"Cold start: {record.nas_name}",
        message=(
            f"{_device(record)} started at {record.restarted_at:%Y-%m-%d %H:%M:%S} UTC with no "
            "restart command: investigate the cause (power loss or fault)."
        ),
        dedup_key=_dedup_key(record),
    )


async def _correct_notification(db: AsyncSession, record: DeviceRestart) -> None:
    """The command arrived after the warning was raised: rewrite it in place."""
    note = await db.scalar(select(Notification).where(Notification.dedup_key == _dedup_key(record)))
    if note is None:
        return
    by = f" by {record.username}" if record.username else ""
    note.level = "info"
    note.title = f"Restart by command: {record.nas_name}"[:255]
    note.message = (
        f"{_device(record)} was restarted by command{by} at "
        f"{record.restarted_at:%Y-%m-%d %H:%M:%S} UTC. It was first reported as a cold start."
    )


async def handle_ingested(db: AsyncSession, events: Iterable) -> None:
    """Record the restarts the batch reports and notify the new cold starts."""
    restarts = _restarts_in(events)
    if not restarts:
        return
    async with _LOCK:
        # A new transaction, so it sees what the previous holder of the lock
        # committed, whatever ran before on this session.
        await db.rollback()
        try:
            await _record(db, restarts)
            await db.commit()
        except Exception:
            await db.rollback()
            raise


async def _record(db: AsyncSession, restarts: list[Restart]) -> None:
    devices = await _nas_by_ip(db, {r.ip for r in restarts})
    new: list[DeviceRestart] = []
    corrected: list[DeviceRestart] = []
    for restart in restarts:
        nas = devices.get(restart.ip)
        record = await _same_restart(db, restart, nas)
        if record is None:
            record = DeviceRestart(
                nas_id=nas.id if nas else None,
                nas_name=nas_label(nas) if nas else restart.ip,
                nas_ip=restart.ip,
                restarted_at=restart.at,
                type=restart.type,
                username=restart.user,
                message=restart.message,
            )
            db.add(record)
            await db.flush()
            new.append(record)
            continue
        record.restarted_at = min(record.restarted_at, restart.at)
        if restart.type != COMMAND:
            continue
        if record.type == COLD_START:
            record.type, record.username, record.message = COMMAND, restart.user, restart.message
            corrected.append(record)
        elif record.username is None and restart.user:
            record.username, record.message = restart.user, restart.message
            corrected.append(record)
    for record in new:
        if record.type == COLD_START:
            await _notify_cold_start(db, record)
    for record in corrected:
        await _correct_notification(db, record)
