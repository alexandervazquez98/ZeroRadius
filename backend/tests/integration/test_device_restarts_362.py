"""Device restarts detected on syslog ingestion and their report (#362)."""

from __future__ import annotations

import asyncio
import csv
import io
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import DeviceRestart, Nas, NasManagement, Notification, SyslogEvent
from app.routers import syslog as syslog_router
from app.services import config_change

T0 = datetime(2026, 12, 23, 12, 0)  # a Wednesday
SW = "192.0.2.40"
RELOAD = ("%SYS-5-RELOAD", "Reload requested by jdoe on vty0 (192.0.2.200). Reload Reason: Reload Command.")
RESTART = ("%SYS-5-RESTART", "System restarted --")
COLD = ("%SNMP-5-COLDSTART", "SNMP agent on host sw is undergoing a cold start")


@pytest.fixture
async def syslog_table(test_engine):
    """SQLite numbers only an INTEGER primary key, not the BIGINT of syslog_events."""
    async with test_engine.begin() as conn:
        await conn.execute(text("DROP TABLE syslog_events"))
        await conn.execute(text(
            "CREATE TABLE syslog_events (id INTEGER PRIMARY KEY, received_at DATETIME NOT NULL, "
            "device_ip VARCHAR(45) NOT NULL, facility INTEGER, severity INTEGER, program VARCHAR(64), "
            "message TEXT NOT NULL, previous_hash VARCHAR(64), hash VARCHAR(64))"
        ))
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(SyslogEvent.__table__.drop)
        await conn.run_sync(SyslogEvent.__table__.create)


@pytest.fixture
async def maker(test_engine, monkeypatch, syslog_table):
    monkeypatch.setattr(syslog_router, "SYSLOG_API_KEY", "")
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(DeviceRestart))
            await db.execute(delete(Notification).where(Notification.source == "device_restarts"))
            await db.execute(delete(NasManagement))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def add_nas(maker, nasname, shortname="core-sw", mgmt_ip=None):
    async with maker() as db:
        nas = Nas(nasname=nasname, shortname=shortname, secret="s", type="cisco")
        db.add(nas)
        await db.flush()
        if mgmt_ip:
            db.add(NasManagement(nas_id=nas.id, vendor="cisco", model="ios", mgmt_ip=mgmt_ip,
                                 protocol="ssh", backup_enabled=False, updated_by="t"))
        await db.commit()
        return nas.id


async def ingest(client, *messages):
    """Each message: (minutes after T0, ip, (program, text))."""
    resp = await client.post("/syslog/ingest", json=[
        {"received_at": (T0 + timedelta(minutes=m)).isoformat(), "device_ip": ip,
         "program": program, "message": text}
        for m, ip, (program, text) in messages
    ])
    assert resp.status_code == 201, resp.text


async def restarts(client, token, **params):
    resp = await client.get("/device-restarts", params=params, headers=auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def notifications(maker):
    async with maker() as db:
        return (await db.execute(
            select(Notification).where(Notification.source == "device_restarts").order_by(Notification.id)
        )).scalars().all()


async def test_a_restart_by_command_is_recorded_with_user_nas_and_time(async_client, admin_token, maker):
    nas_id = await add_nas(maker, SW)

    await ingest(async_client, (0, SW, RELOAD))

    body = await restarts(async_client, admin_token)
    assert body["total"] == 1
    item = body["items"][0]
    assert (item["nas_id"], item["nas_name"], item["nas_ip"]) == (nas_id, "core-sw", SW)
    assert (item["type"], item["username"], item["restarted_at"]) == ("command", "jdoe", "2026-12-23T12:00:00")
    assert "Reload requested by jdoe" in item["message"]
    assert await notifications(maker) == []


async def test_a_nas_is_matched_by_its_management_address(async_client, admin_token, maker):
    nas_id = await add_nas(maker, "192.0.2.0/28", mgmt_ip="192.0.2.41")

    await ingest(async_client, (0, "192.0.2.41", RESTART))

    assert (await restarts(async_client, admin_token))["items"][0]["nas_id"] == nas_id


async def test_an_unregistered_address_is_recorded_under_its_ip(async_client, admin_token, maker):
    await ingest(async_client, (0, "192.0.2.77", RESTART))

    item = (await restarts(async_client, admin_token))["items"][0]
    assert (item["nas_id"], item["nas_name"], item["nas_ip"]) == (None, "192.0.2.77", "192.0.2.77")


async def test_a_cold_start_raises_one_notification(async_client, admin_token, maker):
    await add_nas(maker, SW)

    await ingest(async_client, (0, SW, RESTART), (0, SW, COLD))
    await ingest(async_client, (1, SW, COLD))

    body = await restarts(async_client, admin_token)
    assert [(i["type"], i["username"]) for i in body["items"]] == [("cold_start", None)]
    notes = await notifications(maker)
    assert [(n.level, n.title) for n in notes] == [("warning", "Cold start: core-sw")]
    assert "investigate" in notes[0].message


async def test_the_messages_of_one_restart_make_one_record(async_client, admin_token, maker):
    await add_nas(maker, SW)

    await ingest(async_client, (0, SW, RELOAD))
    await ingest(async_client, (4, SW, RESTART), (4, SW, COLD))

    body = await restarts(async_client, admin_token)
    assert [(i["type"], i["username"], i["restarted_at"]) for i in body["items"]] == [
        ("command", "jdoe", "2026-12-23T12:00:00")
    ]
    assert await notifications(maker) == []


async def test_restarts_outside_the_window_are_two_records(async_client, admin_token, maker):
    await ingest(async_client, (0, SW, RESTART))
    await ingest(async_client, (11, SW, RESTART))

    assert (await restarts(async_client, admin_token))["total"] == 2
    assert len(await notifications(maker)) == 2


async def test_a_device_that_keeps_restarting_is_notified_every_time(async_client, admin_token, maker):
    reboot = ("PTP700", "event; sys_reboot; System Reboot, reason=Registration Timeout;")
    start = ("PTP700", "event; cold_start; The unit's wireless bridge has reinitialized, reason=Registration Timeout;")
    for n in range(20):
        await ingest(async_client, (35 * n, SW, reboot), (35 * n + 1, SW, start))

    body = await restarts(async_client, admin_token)
    assert body["total"] == 20
    assert {i["type"] for i in body["items"]} == {"cold_start"}
    assert len(await notifications(maker)) == 20


async def test_two_devices_are_two_records(async_client, admin_token, maker):
    await ingest(async_client, (0, SW, RESTART), (0, "192.0.2.42", RESTART))

    assert (await restarts(async_client, admin_token))["total"] == 2


async def test_a_late_command_corrects_the_record_and_its_notification(async_client, admin_token, maker):
    await add_nas(maker, SW)
    await ingest(async_client, (1, SW, RESTART))

    await ingest(async_client, (0, SW, RELOAD))

    body = await restarts(async_client, admin_token)
    assert [(i["type"], i["username"], i["restarted_at"]) for i in body["items"]] == [
        ("command", "jdoe", "2026-12-23T12:00:00")
    ]
    assert "Reload requested" in body["items"][0]["message"]
    notes = await notifications(maker)
    assert [(n.level, n.title) for n in notes] == [("info", "Restart by command: core-sw")]
    assert "jdoe" in notes[0].message and "investigate" not in notes[0].message


async def test_a_command_in_the_same_batch_raises_no_notification(async_client, maker):
    await ingest(async_client, (1, SW, RESTART), (0, SW, RELOAD))

    assert await notifications(maker) == []


async def test_a_failed_change_detection_does_not_stop_restart_detection(
    async_client, admin_token, maker, monkeypatch
):
    async def broken(db, events):
        db.add(Nas(nasname=None))
        await db.flush()  # leaves the session needing a rollback

    monkeypatch.setattr(config_change, "handle_ingested", broken)

    await ingest(async_client, (0, SW, RESTART))

    assert (await restarts(async_client, admin_token))["total"] == 1


async def test_a_failed_restart_detection_does_not_fail_the_ingest(async_client, maker, monkeypatch):
    from app.services import device_restarts

    async def broken(db, events):
        raise RuntimeError("boom")

    monkeypatch.setattr(device_restarts, "handle_ingested", broken)

    await ingest(async_client, (0, SW, RESTART))


async def test_concurrent_ingests_make_one_record(tmp_path):
    """Separate database connections, as in production."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.db.session import Base
    from app.services import device_restarts

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/restarts.db")
    tables = [m.__table__ for m in (Nas, NasManagement, Notification, DeviceRestart)]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    m = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def one(program, message):
        event = syslog_router.SyslogEventIn(received_at=T0, device_ip=SW, program=program, message=message)
        async with m() as db:
            await device_restarts.handle_ingested(db, [event])

    await asyncio.gather(one(*RESTART), one(*COLD), one(*RESTART))

    async with m() as db:
        assert len((await db.execute(select(DeviceRestart))).scalars().all()) == 1
        assert len((await db.execute(select(Notification))).scalars().all()) == 1
    await engine.dispose()


async def seed_report(client, maker):
    await add_nas(maker, SW)
    await add_nas(maker, "192.0.2.42", shortname="=edge")
    week = 7 * 24 * 60
    await ingest(client, (0, SW, RELOAD))
    await ingest(client, (60, "192.0.2.42", RESTART))
    await ingest(client, (-week, SW, RELOAD))


@pytest.mark.parametrize("token", ["superadmin_token", "admin_token", "helpdesk_token",
                                   "auditor_token", "readonly_token"])
async def test_every_panel_role_reads_the_restarts(async_client, maker, token, request):
    for path in ("", "/report", "/export"):
        resp = await async_client.get(f"/device-restarts{path}", headers=auth(request.getfixturevalue(token)))
        assert resp.status_code == 200, path


async def test_the_restarts_need_a_session(async_client):
    for path in ("", "/report", "/export"):
        assert (await async_client.get(f"/device-restarts{path}")).status_code == 401


async def test_the_list_is_filtered_and_paginated(async_client, admin_token, maker):
    await seed_report(async_client, maker)

    async def found(**params):
        body = await restarts(async_client, admin_token, **params)
        return body["total"], [(i["nas_ip"], i["restarted_at"][:10]) for i in body["items"]]

    both_sw = [(SW, "2026-12-23"), (SW, "2026-12-16")]
    edge = ("192.0.2.42", "2026-12-23")
    assert await found() == (3, [edge, *both_sw])
    assert await found(limit=1, skip=1) == (3, [(SW, "2026-12-23")])
    assert await found(start_date="2026-12-20T00:00:00Z") == (2, [edge, (SW, "2026-12-23")])
    assert await found(end_date="2026-12-20T00:00:00") == (1, [(SW, "2026-12-16")])
    assert await found(nas="core") == (2, both_sw)
    assert await found(nas="0.2.42") == (1, [edge])
    assert await found(user="JDO") == (2, both_sw)
    assert await found(user="%") == (0, [])
    assert await found(type="cold_start") == (1, [edge])


@pytest.mark.parametrize(("period", "starts"), [
    ("week", ["2026-12-21", "2026-12-14"]),
    ("month", ["2026-12-01", "2026-11-01"]),
])
async def test_weekly_and_monthly_totals_by_user_nas_and_type(
    async_client, admin_token, maker, monkeypatch, period, starts
):
    from app.routers import device_restarts as router

    monkeypatch.setattr(router, "naive_utc", lambda: T0)
    await seed_report(async_client, maker)

    resp = await async_client.get("/device-restarts/report", params={"period": period, "periods": 2},
                                  headers=auth(admin_token))

    assert resp.status_code == 200
    rows = resp.json()["periods"]
    assert [r["period_start"] for r in rows] == starts
    first = rows[0]
    jdoe = 1 if period == "week" else 2
    assert first["total"] == jdoe + 1
    assert first["by_type"] == {"command": jdoe, "cold_start": 1}
    assert {(c["name"], c["count"]) for c in first["by_user"]} == {("jdoe", jdoe), (None, 1)}
    assert {(c["name"], c["count"]) for c in first["by_nas"]} == {("core-sw", jdoe), ("=edge", 1)}


async def test_the_export_uses_the_filters_and_neutralizes_formulas(async_client, admin_token, maker):
    await seed_report(async_client, maker)

    resp = await async_client.get("/device-restarts/export", params={"type": "cold_start"},
                                  headers=auth(admin_token))

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "filename=device_restarts" in resp.headers["content-disposition"]
    assert (resp.headers["x-export-truncated"], resp.headers["x-export-row-count"]) == ("false", "1")
    rows = list(csv.reader(io.StringIO(resp.text)))
    assert rows[0] == ["restarted_at_utc", "nas_name", "nas_ip", "type", "user", "message"]
    assert rows[1][:5] == ["2026-12-23T13:00:00", "'=edge", "192.0.2.42", "cold_start", ""]
    assert len(rows) == 2
