"""Service account logins that no backup or automation run explains (#358)."""

import datetime

import pytest
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AutomationRun,
    Module,
    Nas,
    NasBackupStatus,
    NasManagement,
    Notification,
    RadPostAuth,
    RadUserGroup,
)
from app.services import service_logins
from app.services.device_access import SERVICE_ACCOUNT_GROUP

TOKEN = "ox-token-0123456789abcdef0123456789"
IP = "192.0.2.58"
SVC = "t358-service"
SEC = datetime.timedelta(seconds=1)
MIN = datetime.timedelta(minutes=1)
NOW = datetime.datetime(2026, 12, 24, 12, 0, 0)
T = NOW - 10 * MIN  # a login old enough to be judged


@pytest.fixture
async def maker(test_engine, monkeypatch):
    monkeypatch.setattr(service_logins, "_runs", {})
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            for model in (AutomationRun, NasBackupStatus, NasManagement, Module):
                await db.execute(delete(model))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(RadPostAuth).where(RadPostAuth.username.like("t358-%")))
            await db.execute(delete(RadUserGroup).where(RadUserGroup.username.like("t358-%")))
            await db.execute(delete(Notification).where(Notification.source == service_logins.SOURCE))
            await db.commit()

    await wipe()
    async with m() as db:
        db.add_all([
            RadUserGroup(username=SVC, groupname=SERVICE_ACCOUNT_GROUP),
            RadUserGroup(username="t358-person", groupname="t358-people"),
        ])
        await db.commit()
    yield m
    await wipe()


@pytest.fixture
async def nas_id(maker) -> int:
    async with maker() as db:
        nas = Nas(nasname=IP, shortname="sw-358", secret="s", type="cisco")
        db.add(nas)
        await db.commit()
        return nas.id


@pytest.fixture
async def watch(maker):
    async with maker() as db:
        return await service_logins.LoginWatch.start(db, NOW - 60 * MIN)


async def login(maker, at=T, user=SVC, ip=IP, reply="Access-Accept", **kw):
    async with maker() as db:
        # Like FreeRADIUS: past the model, which only takes a MAC as the source.
        await db.execute(insert(RadPostAuth).values(
            username=user, reply=reply, nas_ip_address=ip, authdate=at, **{"pass_": "", **kw}))
        await db.commit()


async def alerts(maker, watch, now=NOW) -> list[Notification]:
    async with maker() as db:
        await watch.check(db, now)
        return list((await db.execute(
            select(Notification).where(Notification.source == service_logins.SOURCE).order_by(Notification.id)
        )).scalars())


async def test_a_login_without_a_job_is_notified(maker, nas_id, watch):
    await login(maker, calling_station_id="198.51.100.7")
    [note] = await alerts(maker, watch)
    assert note.level == "warning"
    assert note.title == f"Service account used outside a job: {SVC}"
    for text in ("sw-358", IP, "2026-12-24 11:50:00 UTC", "from 198.51.100.7"):
        assert text in note.message


async def test_without_a_source_address_the_message_says_so(maker, nas_id, watch):
    await login(maker, calling_station_id="")
    [note] = await alerts(maker, watch)
    assert "The device did not send the source address" in note.message


@pytest.mark.parametrize(("end", "seconds", "explained"), [
    (T + 6 * SEC, "8.5", True),  # inside the run
    (T + 100 * SEC, "10", True),  # a failed attempt just before, retried
    (T - 5 * SEC, "10", True),  # clocks of two nodes
    (T + 5 * MIN, "10", False),
    (T - 2 * MIN, "10", False),
    (T + 4 * MIN, None, True),  # an Oxidized hook that does not report the duration
])
async def test_backups_explain_the_logins_of_their_time(maker, nas_id, watch, end, seconds, explained):
    service_logins.backup_ended(nas_id, end, seconds)
    await login(maker)
    assert (await alerts(maker, watch) == []) is explained


async def test_a_backup_of_another_device_explains_nothing(maker, nas_id, watch):
    service_logins.backup_ended(nas_id + 1, T + 6 * SEC, "8")
    await login(maker)
    assert len(await alerts(maker, watch)) == 1


@pytest.mark.parametrize(("start", "end", "same", "explained"), [
    (T - 5 * SEC, T + 5 * SEC, True, True),
    (T - 5 * SEC, None, True, True),  # still running
    (T - 5 * SEC, T + 5 * SEC, False, False),
    (T + 5 * MIN, T + 6 * MIN, True, False),
    (T - 6 * MIN, T - 5 * MIN, True, False),
])
async def test_automation_runs_explain_the_logins_of_their_devices(
    maker, nas_id, watch, start, end, same, explained
):
    async with maker() as db:
        db.add(AutomationRun(run_uuid="t358", playbook="p", purpose="p", requested_by="t", state="failed",
                             target_nas_ids=[nas_id if same else nas_id + 1],
                             created_at=start, started_at=start, finished_at=end))
        await db.commit()
    await login(maker)
    assert (await alerts(maker, watch) == []) is explained


async def test_the_management_address_names_the_device(maker, nas_id, watch):
    async with maker() as db:
        db.add(NasManagement(nas_id=nas_id, vendor="cisco", model="ios", mgmt_ip="192.0.2.59",
                             protocol="ssh", backup_enabled=True, updated_by="t"))
        await db.commit()
    service_logins.backup_ended(nas_id, T + 6 * SEC, "8")
    await login(maker, ip="192.0.2.59")
    assert await alerts(maker, watch) == []


async def test_an_unknown_device_is_notified_with_its_address(maker, watch):
    await login(maker, ip="192.0.2.99")
    [note] = await alerts(maker, watch)
    assert "192.0.2.99" in note.message


async def test_people_and_rejected_logins_are_ignored(maker, nas_id, watch):
    await login(maker, user="t358-person")
    await login(maker, reply="Access-Reject")
    assert await alerts(maker, watch) == []


async def test_a_recent_login_waits_for_its_backup(maker, nas_id, watch):
    await login(maker, at=NOW - MIN)
    assert await alerts(maker, watch) == []
    service_logins.backup_ended(nas_id, NOW, "70")
    assert await alerts(maker, watch, NOW + 10 * MIN) == []
    await login(maker, at=NOW + MIN)
    assert len(await alerts(maker, watch, NOW + 10 * MIN)) == 1


async def test_repeated_logins_are_one_notification_per_day(maker, nas_id, watch):
    await login(maker)
    await login(maker, at=T + MIN)
    assert len(await alerts(maker, watch)) == 1
    day = datetime.timedelta(days=1)
    await login(maker, at=T + day)
    await login(maker, at=T + day, ip="192.0.2.99")
    assert len(await alerts(maker, watch, NOW + day)) == 3


async def test_logins_from_before_the_start_are_not_judged(maker, nas_id):
    """Backups are kept in memory: what ran before a restart is unknown."""
    await login(maker)
    async with maker() as db:
        watch = await service_logins.LoginWatch.start(db, NOW - 5 * MIN)
    await login(maker, at=T + MIN)  # stored late by a node
    assert await alerts(maker, watch) == []


async def test_a_batch_limit_loses_no_login(maker, nas_id, watch, monkeypatch):
    monkeypatch.setattr(service_logins, "BATCH", 2)
    for n in range(5):
        await login(maker, ip=f"192.0.2.{100 + n}")
    for _ in range(3):
        found = await alerts(maker, watch)
    assert len(found) == 5


@pytest.mark.parametrize("event", ["node_success", "node_fail"])
async def test_the_oxidized_hook_records_the_backup(async_client, maker, nas_id, monkeypatch, event):
    monkeypatch.setenv("OXIDIZED_API_TOKEN", TOKEN)
    monkeypatch.setenv("OXIDIZED_HOST", "127.0.0.1")
    async with maker() as db:
        db.add(Module(key="device_access", enabled=True, updated_by="t"))
        db.add(Module(key="config_backup", enabled=True, updated_by="t"))
        await db.commit()
    resp = await async_client.post(
        "/internal/oxidized/events", data={"node": f"nas-{nas_id}", "event": event, "job_time": "8.25"},
        headers={"X-ZR-Oxidized-Token": TOKEN},
    )
    assert resp.status_code == 204, resp.text
    [(start, end)] = service_logins._runs[nas_id]
    assert (end - start).total_seconds() == 8.25


async def test_the_check_belongs_to_device_access():
    from app.services import modules

    assert service_logins._run_worker in modules.WORKERS["device_access"]
