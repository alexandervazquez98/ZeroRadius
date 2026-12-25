"""Retries of a change backup, from the Oxidized run results (#329)."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select, update

from app.models.models import Module, Nas, NasManagement, Notification
from app.services import config_change, oxidized
from tests.integration.test_backup_now_357 import asked, back_up, report  # noqa: F401  (fixtures)
from tests.integration.test_config_backup_266 import env, maker, on, seed  # noqa: F401  (fixtures)
from tests.unit.test_backup_retry_329 import Clock

# ruff: noqa: F811

DROPPED = {"status": "no_connection", "err_type": "Net::SSH::Disconnect",
           "err_reason": "connection closed by remote host"}
REFUSED = {"status": "no_connection", "err_type": "Net::SSH::AuthenticationFailed", "err_reason": "refused"}


@pytest.fixture
async def clock(monkeypatch, maker):
    """The real scheduler and its real permission check, on the test's time and database."""
    from app.db import session

    monkeypatch.setattr(session, "SessionLocal", maker, raising=False)
    fake = Clock()
    sched = config_change.ChangeBackupScheduler(
        request=config_change._request_backup, delay=60, allowed=config_change._retry_allowed, sleep=fake.sleep
    )
    monkeypatch.setattr(config_change, "scheduler", sched)
    yield fake
    for nas_id in list(sched.retrying()):
        sched.succeeded(nas_id)


@pytest.fixture
async def nas_id(maker, on) -> int:
    return await seed(maker)


async def failed_change(client, clock, nas_id, result=DROPPED):
    config_change.scheduler.notify(nas_id)
    await clock.advance(60)
    await report(client, nas_id, "node_fail", **result)


async def test_s1_a_failed_change_backup_is_asked_for_again(async_client, clock, nas_id, asked):
    await failed_change(async_client, clock, nas_id)

    await clock.advance(7200)

    assert asked == [nas_id] * 4


async def test_s2_a_success_reported_by_oxidized_cancels_them(async_client, clock, nas_id, asked):
    await failed_change(async_client, clock, nas_id)

    await report(async_client, nas_id, "node_success", status="success")
    await clock.advance(7200)

    assert asked == [nas_id]


async def test_s3_s8_a_failed_back_up_now_is_not_retried(async_client, admin_token, clock, nas_id, asked):
    assert (await back_up(async_client, admin_token, nas_id)).status_code == 202

    await report(async_client, nas_id, "node_fail", **DROPPED)
    await clock.advance(7200)

    assert asked == [nas_id]
    assert nas_id not in oxidized.manual_requests


async def test_s4_a_refused_password_is_not_retried(async_client, clock, nas_id, asked):
    await failed_change(async_client, clock, nas_id, REFUSED)

    await clock.advance(7200)

    assert asked == [nas_id]


async def test_s5_the_retries_add_no_notification(async_client, clock, maker, nas_id):
    async def failures() -> int:
        async with maker() as db:
            rows = await db.execute(select(Notification).where(Notification.title.like("Config backup failed%")))
            return len(rows.scalars().all())

    before = await failures()
    await failed_change(async_client, clock, nas_id)
    for after in (120, 180, 600):
        await clock.advance(after)
        await report(async_client, nas_id, "node_fail", **DROPPED)

    assert await failures() == before + 1


@pytest.mark.parametrize("change", [
    delete(Module).where(Module.key == "config_backup"),
    update(NasManagement).values(backup_enabled=False),
    delete(NasManagement),
    delete(Nas).where(Nas.nasname == "192.0.2.10"),
], ids=["module off", "backup off", "no management data", "NAS deleted"])
async def test_s6_checked_when_the_retry_fires(async_client, clock, maker, nas_id, asked, change):
    await failed_change(async_client, clock, nas_id)
    async with maker() as db:
        await db.execute(change)
        await db.commit()

    await clock.advance(7200)

    assert asked == [nas_id]
