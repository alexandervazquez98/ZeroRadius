"""Change records and their reconciliation with config commits (#272)."""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AppAuditLog,
    ChangeRecord,
    ChangeRecordNas,
    ConfigCommit,
    Module,
    Nas,
    NasBackupStatus,
    NasManagement,
    Notification,
    SyslogEvent,
)
from app.services import change_control

TOKEN = "ox-token-0123456789abcdef0123456789"
HDR = {"X-ZR-Oxidized-Token": TOKEN}
BASE = "a" * 40
C1 = "b" * 40
C2 = "c" * 40
MIN = datetime.timedelta(minutes=1)
HOUR = datetime.timedelta(hours=1)


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            for model in (ConfigCommit, ChangeRecordNas, ChangeRecord, NasBackupStatus, NasManagement, Module):
                await db.execute(delete(model))
            await db.execute(delete(Notification).where(Notification.source.in_(("config_backup", "change_control"))))
            await db.execute(text("DELETE FROM syslog_events WHERE device_ip LIKE '192.0.2.%'"))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
async def on(maker, monkeypatch):
    monkeypatch.setenv("OXIDIZED_API_TOKEN", TOKEN)
    monkeypatch.setenv("OXIDIZED_HOST", "127.0.0.1")
    async with maker() as db:
        for key in ("device_access", "config_backup", "change_control"):
            db.add(Module(key=key, enabled=True, updated_by="t"))
        await db.commit()


async def add_nas(maker, nasname="192.0.2.40", shortname="sw-core", mgmt_ip=None, *,
                  last_success=30 * MIN, last_commit=BASE) -> int:
    """A backed-up NAS whose last backup succeeded ``last_success`` ago."""
    async with maker() as db:
        nas = Nas(nasname=nasname, shortname=shortname, secret="s", type="cisco")
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="cisco", model="ios", mgmt_ip=mgmt_ip,
                             protocol="ssh", backup_enabled=True, updated_by="t"))
        if last_commit:
            db.add(NasBackupStatus(nas_id=nas.id, last_status="ok", last_commit=last_commit,
                                   last_success_at=now() - last_success))
        await db.commit()
        return nas.id


async def add_change_message(maker, when, ip="192.0.2.40"):
    async with maker() as db:
        # Explicit id: SQLite does not autoincrement the BIGINT primary key.
        next_id = (await db.execute(select(func.coalesce(func.max(SyslogEvent.id), 0)))).scalar() + 1
        db.add(SyslogEvent(id=next_id, received_at=when, device_ip=ip, facility=23, severity=5,
                           program="%SYS-5-CONFIG_I", message="Configured from console by alex on vty0"))
        await db.commit()


async def add_record(maker, nas_ids, start, end, type_="normal", **kw) -> int:
    async with maker() as db:
        rec = ChangeRecord(type=type_, reason="r", window_start=start, window_end=end,
                           created_by="t", created_at=start - HOUR, **kw)
        db.add(rec)
        await db.flush()
        for nas_id in nas_ids:
            db.add(ChangeRecordNas(change_id=rec.id, nas_id=nas_id, nas_name="n"))
        await db.commit()
        return rec.id


async def event(client, nas_id, name, commit=None):
    data = {"node": f"nas-{nas_id}", "event": name}
    if commit:
        data["commitref"] = commit
    resp = await client.post("/internal/oxidized/events", data=data, headers=HDR)
    assert resp.status_code == 204


async def store(client, nas_id, commit=C1):
    await event(client, nas_id, "post_store", commit)


async def commits(maker) -> list[ConfigCommit]:
    async with maker() as db:
        return list((await db.execute(select(ConfigCommit).order_by(ConfigCommit.id))).scalars())


def payload(nas_ids, start, end, **kw):
    return {"type": "normal", "nas_ids": nas_ids, "reason": "Add VLAN 20", "ticket": "CHG-1",
            "window_start": start.isoformat() + "Z", "window_end": end.isoformat() + "Z", **kw}


# ── matching by time ──────────────────────────────────────────────────────────


async def test_commit_outside_any_record_is_unregistered(async_client, auditor_token, maker, on):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id)
    resp = await async_client.get("/changes/commits?registered=false", headers=auth(auditor_token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["commit"] == C1
    assert body["items"][0]["nas_name"] == "sw-core"
    assert body["items"][0]["change_id"] is None


async def test_change_inside_window_stored_after_it_closed_is_registered(async_client, maker, on):
    nas_id = await add_nas(maker)
    rec = await add_record(maker, [nas_id], now() - 25 * MIN, now() - 15 * MIN)
    await add_change_message(maker, now() - 20 * MIN)
    await store(async_client, nas_id)
    [c] = await commits(maker)
    assert (c.change_id, c.time_source, c.linked_by) == (rec, "syslog", None)


async def test_change_before_window_stored_inside_it_is_unregistered(async_client, maker, on):
    nas_id = await add_nas(maker)
    await add_record(maker, [nas_id], now() - 5 * MIN, now() + HOUR)
    await add_change_message(maker, now() - 20 * MIN)
    await store(async_client, nas_id)
    [c] = await commits(maker)
    assert c.change_id is None


async def test_every_change_of_the_commit_must_be_in_the_window(async_client, maker, on):
    nas_id = await add_nas(maker)
    await add_record(maker, [nas_id], now() - 12 * MIN, now() + HOUR)
    await add_change_message(maker, now() - 20 * MIN)
    await add_change_message(maker, now() - 10 * MIN)
    await store(async_client, nas_id)
    [c] = await commits(maker)
    assert c.change_id is None


async def test_syslog_from_management_ip_counts(async_client, maker, on):
    nas_id = await add_nas(maker, mgmt_ip="192.0.2.140")
    rec = await add_record(maker, [nas_id], now() - 25 * MIN, now() - 15 * MIN)
    await add_change_message(maker, now() - 20 * MIN, ip="192.0.2.140")
    await store(async_client, nas_id)
    [c] = await commits(maker)
    assert (c.change_id, c.time_source) == (rec, "syslog")


async def test_without_syslog_uses_interval_since_previous_backup(async_client, maker, on):
    nas_id = await add_nas(maker)
    rec = await add_record(maker, [nas_id], now() - 25 * MIN, now() - 15 * MIN)
    await store(async_client, nas_id)
    [c] = await commits(maker)
    assert (c.change_id, c.time_source) == (rec, "interval")


async def test_without_syslog_window_before_previous_backup_does_not_match(async_client, maker, on):
    nas_id = await add_nas(maker)
    await add_record(maker, [nas_id], now() - 2 * HOUR, now() - HOUR)
    await store(async_client, nas_id)
    [c] = await commits(maker)
    assert c.change_id is None


@pytest.mark.parametrize("success_first", [True, False])
async def test_event_order_does_not_change_the_interval(async_client, maker, on, success_first):
    """Oxidized sends node_success and post_store of one run at the same time."""
    nas_id = await add_nas(maker)
    rec = await add_record(maker, [nas_id], now() - 25 * MIN, now() - 15 * MIN)
    if success_first:
        await event(async_client, nas_id, "node_success")
    await store(async_client, nas_id)
    [c] = await commits(maker)
    assert c.change_id == rec
    assert abs(c.first_change_at - (now() - 30 * MIN)) < MIN


async def test_other_nas_and_cancelled_records_do_not_match(async_client, maker, on):
    nas_id = await add_nas(maker)
    other = await add_nas(maker, "192.0.2.41", "other")
    await add_record(maker, [other], now() - 25 * MIN, now() + HOUR)
    await add_record(maker, [nas_id], now() - 25 * MIN, now() + HOUR, cancelled_at=now(), cancelled_by="t")
    await store(async_client, nas_id)
    [c] = await commits(maker)
    assert c.change_id is None


async def test_first_configuration_is_the_baseline(async_client, maker, on):
    nas_id = await add_nas(maker, last_commit=None)
    await store(async_client, nas_id)
    assert await commits(maker) == []
    await store(async_client, nas_id, C2)
    assert [c.commit for c in await commits(maker)] == [C2]


async def test_repeated_event_records_the_commit_once(async_client, maker, on):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id)
    await store(async_client, nas_id)
    assert len(await commits(maker)) == 1


async def test_disabled_module_records_nothing_and_backup_still_works(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    async with maker() as db:
        await db.execute(delete(Module).where(Module.key == "change_control"))
        await db.commit()
    await store(async_client, nas_id)
    assert await commits(maker) == []
    async with maker() as db:
        assert (await db.get(NasBackupStatus, nas_id)).last_commit == C1
    assert (await async_client.get("/changes", headers=auth(admin_token))).status_code == 404


# ── records ───────────────────────────────────────────────────────────────────


async def test_create_and_list_record(async_client, admin_token, auditor_token, maker, on):
    nas_id = await add_nas(maker)
    resp = await async_client.post("/changes", json=payload([nas_id], now() + HOUR, now() + 2 * HOUR),
                                   headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["created_by"] == "test_admin"
    assert body["late"] is False
    assert body["devices"] == [{"nas_id": nas_id, "nas_name": "sw-core", "before": None, "after": None}]
    listed = (await async_client.get("/changes?q=CHG-1", headers=auth(auditor_token))).json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == body["id"]
    assert listed["items"][0]["commit_count"] == 0
    assert (await async_client.get("/changes?q=nothing", headers=auth(auditor_token))).json()["total"] == 0
    async with maker() as db:
        entry = (await db.execute(select(AppAuditLog).order_by(AppAuditLog.id.desc()))).scalars().first()
    assert (entry.action, entry.table_affected) == ("change_create", "change_records")


@pytest.mark.parametrize("type_", ["standard", "normal"])
async def test_only_emergencies_can_be_recorded_late(async_client, admin_token, maker, on, type_):
    nas_id = await add_nas(maker)
    body = payload([nas_id], now() - HOUR, now() + HOUR, type=type_)
    resp = await async_client.post("/changes", json=body, headers=auth(admin_token))
    assert resp.status_code == 422
    assert resp.json()["detail"] == "Only an emergency change can be recorded after it started"


async def test_late_emergency_registers_the_stored_commit(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    await add_change_message(maker, now() - 20 * MIN)
    await store(async_client, nas_id)
    body = payload([nas_id], now() - 25 * MIN, now() - 15 * MIN, type="emergency")
    resp = await async_client.post("/changes", json=body, headers=auth(admin_token))
    assert resp.status_code == 201
    assert resp.json()["late"] is True
    assert resp.json()["commit_count"] == 1
    [c] = await commits(maker)
    assert c.change_id == resp.json()["id"]


@pytest.mark.parametrize("change", [
    {"type": "other"}, {"nas_ids": []}, {"nas_ids": [999999]}, {"reason": "  "},
    {"window_end": "2020-01-01T00:00:00Z"},
])
async def test_invalid_records_are_rejected(async_client, admin_token, maker, on, change):
    nas_id = await add_nas(maker)
    body = {**payload([nas_id], now() + HOUR, now() + 2 * HOUR), **change}
    assert (await async_client.post("/changes", json=body, headers=auth(admin_token))).status_code == 422


async def test_window_offset_is_converted_to_utc(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    body = payload([nas_id], now(), now(), window_start="2099-01-01T00:00:00-08:00",
                   window_end="2099-01-01T01:00:00-08:00")
    resp = await async_client.post("/changes", json=body, headers=auth(admin_token))
    assert resp.json()["window_start"] == "2099-01-01T08:00:00"


async def test_cancel_unlinks_and_matches_again(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    old = await add_record(maker, [nas_id], now() - 26 * MIN, now() + HOUR)
    new = await add_record(maker, [nas_id], now() - 25 * MIN, now() + HOUR)
    await store(async_client, nas_id)
    assert (await commits(maker))[0].change_id == new  # the latest window wins
    resp = await async_client.post(f"/changes/{new}/cancel", headers=auth(admin_token))
    assert resp.status_code == 200
    assert resp.json()["cancelled_by"] == "test_admin"
    assert (await commits(maker))[0].change_id == old
    assert (await async_client.post(f"/changes/{new}/cancel", headers=auth(admin_token))).status_code == 409
    assert (await async_client.post(f"/changes/{old}/cancel", headers=auth(admin_token))).status_code == 200
    assert (await commits(maker))[0].change_id is None
    assert (await async_client.post("/changes/999999/cancel", headers=auth(admin_token))).status_code == 404


# ── manual link ───────────────────────────────────────────────────────────────


async def test_manual_link(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    other = await add_nas(maker, "192.0.2.41", "other")
    rec = await add_record(maker, [nas_id], now() + HOUR, now() + 2 * HOUR)
    wrong = await add_record(maker, [other], now() + HOUR, now() + 2 * HOUR)
    gone = await add_record(maker, [nas_id], now() + HOUR, now() + 2 * HOUR, cancelled_at=now(), cancelled_by="t")
    await store(async_client, nas_id)
    [c] = await commits(maker)
    url = f"/changes/commits/{c.id}/link"

    async def link(change_id, target=url):
        return await async_client.post(target, json={"change_id": change_id}, headers=auth(admin_token))

    assert (await link(wrong)).json()["detail"] == "The change record does not include this NAS"
    assert (await link(gone)).status_code == 409
    assert (await link(999999)).status_code == 404
    assert (await link(rec, "/changes/commits/999999/link")).status_code == 404
    resp = await link(rec)
    assert resp.status_code == 200
    assert (resp.json()["change_id"], resp.json()["linked_by"]) == (rec, "test_admin")
    async with maker() as db:
        entry = (await db.execute(select(AppAuditLog).order_by(AppAuditLog.id.desc()))).scalars().first()
    assert entry.action == "change_link"


async def test_auditor_reads_but_does_not_write(async_client, auditor_token, helpdesk_token, maker, on):
    nas_id = await add_nas(maker)
    body = payload([nas_id], now() + HOUR, now() + 2 * HOUR)
    h = auth(auditor_token)
    assert (await async_client.get("/changes", headers=h)).status_code == 200
    assert (await async_client.post("/changes", json=body, headers=h)).status_code == 403
    assert (await async_client.post("/changes/1/cancel", headers=h)).status_code == 403
    assert (await async_client.post("/changes/commits/1/link", json={"change_id": 1}, headers=h)).status_code == 403
    assert (await async_client.get("/changes", headers=auth(helpdesk_token))).status_code == 403


async def test_module_requires_config_backup(async_client, superadmin_token, maker):
    resp = await async_client.put("/modules/change_control", json={"enabled": True}, headers=auth(superadmin_token))
    assert resp.status_code == 409
    assert "Enable Config backup first" in resp.text


# ── list filters, notification and weekly report ──────────────────────────────


async def test_records_filter_by_nas_and_active(async_client, auditor_token, maker, on):
    nas_id = await add_nas(maker)
    other = await add_nas(maker, "192.0.2.41", "other")
    active = await add_record(maker, [nas_id], now(), now() + HOUR)
    await add_record(maker, [nas_id], now(), now() + HOUR, cancelled_at=now(), cancelled_by="t")
    await add_record(maker, [other], now(), now() + HOUR)

    async def ids(query):
        body = (await async_client.get(f"/changes?{query}", headers=auth(auditor_token))).json()
        return [r["id"] for r in body["items"]]

    assert await ids(f"nas_id={nas_id}&active=true") == [active]
    assert len(await ids(f"nas_id={nas_id}")) == 2
    assert len(await ids("active=false")) == 1


async def notifications(maker) -> list[Notification]:
    async with maker() as db:
        return list((await db.execute(
            select(Notification).where(Notification.source == "change_control")
        )).scalars())


async def test_unregistered_commit_is_notified_once(async_client, maker, on):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id)
    await store(async_client, nas_id)
    [n] = await notifications(maker)
    assert n.level == "warning"
    assert n.title == "Change without a record: sw-core"
    assert C1[:8] in n.message


async def test_registered_commit_is_not_notified(async_client, maker, on):
    nas_id = await add_nas(maker)
    await add_record(maker, [nas_id], now() - 25 * MIN, now() + HOUR)
    await store(async_client, nas_id)
    assert await notifications(maker) == []


async def test_weekly_report(async_client, auditor_token, maker, on):
    nas_id = await add_nas(maker)
    rec = await add_record(maker, [nas_id], now(), now() + HOUR)
    today = now().replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - datetime.timedelta(days=today.weekday())
    week = datetime.timedelta(weeks=1)
    # Last instant of the week before, first of this one: they go to different weeks.
    rows = [(monday - datetime.timedelta(microseconds=1), rec), (monday - week, None), (monday - week, rec),
            (monday, None), (monday - 5 * week, None)]
    async with maker() as db:
        for n, (when, change_id) in enumerate(rows):
            db.add(ConfigCommit(nas_id=nas_id, nas_name="n", commit=str(n), committed_at=when, first_change_at=when,
                                last_change_at=when, time_source="interval", change_id=change_id))
        await db.commit()
    resp = await async_client.get("/changes/report?weeks=3", headers=auth(auditor_token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["target_percent"] == 90
    assert body["weeks"] == [
        {"week_start": monday.date().isoformat(), "total": 1, "registered": 0, "percent": 0.0},
        {"week_start": (monday - week).date().isoformat(), "total": 3, "registered": 2, "percent": 66.7},
        {"week_start": (monday - 2 * week).date().isoformat(), "total": 0, "registered": 0, "percent": None},
    ]


async def test_record_cancelled_while_waiting_to_reconcile_is_not_used(async_client, maker, on, monkeypatch):
    """A cancellation that held the lock first is seen by the reconciliation."""
    nas_id = await add_nas(maker)
    old = await add_record(maker, [nas_id], now() - 26 * MIN, now() + HOUR)
    new = await add_record(maker, [nas_id], now() - 25 * MIN, now() + HOUR)
    lock_links = change_control.lock_links
    waited = []

    async def cancelled_meanwhile(db):
        await lock_links(db)
        await db.execute(text(f"UPDATE change_records SET cancelled_at = window_start WHERE id = {new}"))
        waited.append(True)

    monkeypatch.setattr(change_control, "lock_links", cancelled_meanwhile)
    await store(async_client, nas_id)
    assert waited
    [c] = await commits(maker)
    assert c.change_id == old
