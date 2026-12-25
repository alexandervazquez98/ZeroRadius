"""Back up a NAS when its syslog reports a configuration change (#267)."""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import Module, Nas, NasManagement
from app.routers import syslog as syslog_router
from app.routers.syslog import SyslogEventIn
from app.services import config_change


def ev(ip, program, message):
    return SyslogEventIn(received_at=datetime(2026, 12, 20, 12, 0), device_ip=ip, program=program, message=message)


# ── detection ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("program", "message"), [
    ("%SYS-5-CONFIG_I", "Configured from console by alex on vty0 (10.53.70.68)"),
    (None, "%SYS-5-CONFIG_I: Configured from console by alex on vty0"),
    ("%VSHD-5-VSHD_SYSLOG_CONFIG_I", "Configured from vty by admin on 10.0.0.5@pts/0"),
    ("system,info", "filter rule added by claude"),
    ("system,info", "ip address changed by admin"),
    ("system,info", "nat rule removed by admin"),
    ("system,info,account", "item moved by admin"),
])
def test_config_change_messages_are_detected(program, message):
    assert config_change.is_config_change(program, message)


@pytest.mark.parametrize(("program", "message"), [
    ("%SYS-4-CONFIG_RESOLVE_FAILURE", "System config parse from (tftp://255.255.255.255/network-confg) failed"),
    ("%LINK-3-UPDOWN", "Interface Gi1/0/1, changed state to up"),
    ("system,info,account", "user admin logged in from 10.0.0.5 via ssh"),
    ("system,info", "new script scheduled by claude"),
    ("dhcp,info", "lease added by server"),
    (None, "link up"),
])
def test_other_messages_are_not_config_changes(program, message):
    assert not config_change.is_config_change(program, message)


# Moxa switches (#329): the suffix names the source; older firmware sends none.
MOXA_CHANGES = [f"Configuration change activated{suffix}" for suffix in (
    " by [WEB VLAN]", " by [WEB Port Setting]", " by [WEB Account]", " by [WEB Syslog]",
    " by [WEB Login Auth.]", " by [by CLI]", " by [CLI Save]", " by [upgrade config]", "",
)]


@pytest.mark.parametrize("program", [None, "moxa"])
@pytest.mark.parametrize("message", MOXA_CHANGES)
def test_moxa_config_change_messages_are_detected(program, message):
    assert config_change.is_config_change(program, message)


@pytest.mark.parametrize("program", [None, "moxa"])
@pytest.mark.parametrize("message", [
    "[Account:admin] successfully logged in via local.",
    "[Account:admin] successfully logged in via SSH.",  # includes the backup's own login
    "[Account:admin] logged out via SSH.",
    "Port 1 link on",
    "Port 1 link off",
    "RSTP new root has been elected in topology",
    "RSTP topology has been changed",
    "Warm start",
])
def test_other_moxa_messages_are_not_config_changes(program, message):
    assert not config_change.is_config_change(program, message)


# ── debounce ──────────────────────────────────────────────────────────────────


async def test_a_burst_of_events_makes_one_backup_request():
    requested = []
    sched = config_change.ChangeBackupScheduler(request=requested.append, delay=0.02)

    for _ in range(10):
        sched.notify(7)
    await asyncio.sleep(0.06)

    assert requested == [7]


async def test_each_nas_gets_its_own_request():
    requested = []
    sched = config_change.ChangeBackupScheduler(request=requested.append, delay=0.01)

    sched.notify(1)
    sched.notify(2)
    sched.notify(1)
    await asyncio.sleep(0.05)

    assert sorted(requested) == [1, 2]


async def test_a_change_after_the_request_makes_a_new_one():
    requested = []
    sched = config_change.ChangeBackupScheduler(request=requested.append, delay=0.01)

    sched.notify(3)
    await asyncio.sleep(0.04)
    sched.notify(3)
    await asyncio.sleep(0.04)

    assert requested == [3, 3]


async def test_a_failed_request_is_logged_not_raised(caplog):
    def down(nas_id):
        raise OSError("Connection refused")

    sched = config_change.ChangeBackupScheduler(request=down, delay=0.01)
    sched.notify(4)
    await asyncio.sleep(0.04)

    assert "Connection refused" in caplog.text
    assert sched.pending() == set()


# ── NAS lookup and module gate ───────────────────────────────────────────────


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(NasManagement))
            await db.execute(delete(Module))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
def requested(monkeypatch):
    calls: list[int] = []
    sched = config_change.ChangeBackupScheduler(request=calls.append, delay=0)
    monkeypatch.setattr(config_change, "scheduler", sched)
    return calls


async def add_nas(maker, nasname, *, mgmt_ip=None, backup=True, managed=True):
    async with maker() as db:
        nas = Nas(nasname=nasname, shortname="sw", secret="s", type="cisco")
        db.add(nas)
        await db.flush()
        if managed:
            db.add(NasManagement(nas_id=nas.id, vendor="cisco", model="ios", mgmt_ip=mgmt_ip,
                                 protocol="ssh", backup_enabled=backup, updated_by="t"))
        await db.commit()
        return nas.id


async def enable(maker):
    async with maker() as db:
        db.add(Module(key="config_backup", enabled=True, updated_by="t"))
        await db.commit()


CHANGE = ("%SYS-5-CONFIG_I", "Configured from console by alex on vty0")


async def test_change_from_a_backed_up_nas_requests_its_backup(maker, requested):
    by_nasname = await add_nas(maker, "192.0.2.30")
    by_mgmt_ip = await add_nas(maker, "192.0.2.0/28", mgmt_ip="192.0.2.31")
    await add_nas(maker, "192.0.2.32", backup=False)
    await add_nas(maker, "192.0.2.33", managed=False)
    await enable(maker)
    events = [ev(ip, *CHANGE) for ip in ("192.0.2.30", "192.0.2.31", "192.0.2.32", "192.0.2.33", "198.51.100.9")]
    events.append(ev("192.0.2.30", "%LINK-3-UPDOWN", "changed state to up"))

    async with maker() as db:
        await config_change.handle_ingested(db, events)
    await asyncio.sleep(0.02)

    assert sorted(requested) == sorted([by_nasname, by_mgmt_ip])


async def test_nothing_is_requested_while_the_module_is_off(maker, requested):
    await add_nas(maker, "192.0.2.30")

    async with maker() as db:
        await config_change.handle_ingested(db, [ev("192.0.2.30", *CHANGE)])
    await asyncio.sleep(0.02)

    assert requested == []


async def test_a_burst_of_moxa_changes_makes_one_backup_request(maker, monkeypatch):
    requested: list[int] = []
    # The delay ends when the burst does, however slow the test machine is.
    burst_over = asyncio.Event()
    sched = config_change.ChangeBackupScheduler(
        request=requested.append, delay=60, sleep=lambda _delay: burst_over.wait()
    )
    monkeypatch.setattr(config_change, "scheduler", sched)
    nas_id = await add_nas(maker, "192.0.2.34")
    await enable(maker)

    async with maker() as db:
        for message in MOXA_CHANGES:
            await config_change.handle_ingested(db, [ev("192.0.2.34", None, message)])
    assert requested == []
    waiting = list(sched._pending.values())
    burst_over.set()
    await asyncio.gather(*waiting)

    assert requested == [nas_id]


# ── ingest wiring ─────────────────────────────────────────────────────────────


class _Session:
    async def run_sync(self, fn):
        return None

    async def commit(self):
        return None


async def test_ingest_hands_the_batch_to_the_change_detector(monkeypatch):
    seen = []

    async def fake(db, events):
        seen.append([e.message for e in events])

    monkeypatch.setattr(syslog_router, "SYSLOG_API_KEY", "")
    monkeypatch.setattr(config_change, "handle_ingested", fake)

    result = await syslog_router.ingest_syslog_events([ev("192.0.2.30", *CHANGE)], db=_Session(), x_api_key=None)

    assert result == {"ingested": 1}
    assert seen == [[CHANGE[1]]]


async def test_ingest_succeeds_when_change_detection_fails(monkeypatch):
    async def broken(db, events):
        raise RuntimeError("database gone")

    monkeypatch.setattr(syslog_router, "SYSLOG_API_KEY", "")
    monkeypatch.setattr(config_change, "handle_ingested", broken)

    result = await syslog_router.ingest_syslog_events([ev("192.0.2.30", *CHANGE)], db=_Session(), x_api_key=None)

    assert result == {"ingested": 1}
