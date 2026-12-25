"""Before and after checkpoints of a change record (#357)."""

from __future__ import annotations

import urllib.error

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select, update

from app.models.models import AppAuditLog, ChangeCheckpoint, ChangeRecordNas, CredentialProfile, Nas, NasManagement
from app.services import oxidized
from app.services.vault import get_vault
from tests.integration.test_change_control_272 import (  # noqa: F401  (fixtures)
    BASE,
    C1,
    C2,
    HDR,
    HOUR,
    MIN,
    add_nas,
    add_record,
    auth,
    maker,
    now,
    on,
)

# ruff: noqa: F811

SHORT = "0.000001"  # seconds: the run started after the request
LONG = "600.5"  # the run was already going when the request was made


@pytest.fixture(autouse=True)
def asked(monkeypatch):
    """NAS ids Oxidized was asked to back up."""
    ids: list[int] = []
    monkeypatch.setattr(oxidized, "request_backup", ids.append)
    monkeypatch.setattr(oxidized, "container_state", lambda: "running")
    return ids


@pytest.fixture
async def profile(maker, on, monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    secret = get_vault().encrypt("device-pass-357")
    async with maker() as db:
        row = CredentialProfile(name="chk-357", username_enc=secret, password_enc=secret, updated_by="t")
        db.add(row)
        await db.commit()
        pid = row.id
    yield pid
    async with maker() as db:
        await db.execute(update(NasManagement).values(credential_profile_id=None))
        await db.execute(delete(CredentialProfile).where(CredentialProfile.id == pid))
        await db.commit()


async def backed_up(maker, profile, **kw) -> int:
    nas_id = await add_nas(maker, **kw)
    async with maker() as db:
        await db.execute(
            update(NasManagement).where(NasManagement.nas_id == nas_id).values(credential_profile_id=profile)
        )
        await db.commit()
    return nas_id


@pytest.fixture
async def nas_id(maker, profile) -> int:
    return await backed_up(maker, profile)


@pytest.fixture
async def change(maker, nas_id) -> int:
    return await add_record(maker, [nas_id], now() - MIN, now() + HOUR)


async def take(client, token, change_id, phase="before", nas_ids=None):
    body = {"phase": phase}
    if nas_ids is not None:
        body["nas_ids"] = nas_ids
    return await client.post(f"/changes/{change_id}/checkpoints", json=body, headers=auth(token))


async def result(client, nas_id, name="node_success", job_time=SHORT, **data):
    if job_time is not None:
        data["job_time"] = job_time
    resp = await client.post(
        "/internal/oxidized/events", data={"node": f"nas-{nas_id}", "event": name, **data}, headers=HDR
    )
    assert resp.status_code == 204, resp.text


async def device(client, token, change_id, nas_id=None) -> dict:
    resp = await client.get("/changes", headers=auth(token))
    assert resp.status_code == 200, resp.text
    record = next(r for r in resp.json()["items"] if r["id"] == change_id)
    return next(d for d in record["devices"] if nas_id in (None, d["nas_id"]))


async def test_a_new_record_has_no_checkpoints(async_client, admin_token, change):
    dev = await device(async_client, admin_token, change)
    assert (dev["before"], dev["after"]) == (None, None)


async def test_checkpoint_without_changes_keeps_the_current_version(
    async_client, admin_token, maker, nas_id, change, asked
):
    resp = await take(async_client, admin_token, change)
    assert resp.status_code == 202, resp.text
    assert resp.json()["devices"][0]["before"]["state"] == "pending"
    assert asked == [nas_id]

    await result(async_client, nas_id)

    before = (await device(async_client, admin_token, change))["before"]
    assert (before["state"], before["commit"], before["error"]) == ("ok", BASE, None)
    assert before["finished_at"] and before["late"] is False
    async with maker() as db:
        entry = (
            await db.execute(select(AppAuditLog).where(AppAuditLog.action == "change_checkpoint")
                             .order_by(AppAuditLog.id.desc()))
        ).scalars().first()
    assert entry.target_user == str(change)


@pytest.mark.parametrize("stored_first", [False, True])
async def test_checkpoint_takes_the_version_its_run_stored(
    async_client, admin_token, nas_id, change, stored_first
):
    """node_success and post_store arrive in any order."""
    await take(async_client, admin_token, change, "after")
    if stored_first:
        await result(async_client, nas_id, "post_store", commitref=C1)
    await result(async_client, nas_id)
    if not stored_first:
        await result(async_client, nas_id, "post_store", commitref=C1)
    after = (await device(async_client, admin_token, change))["after"]
    assert (after["state"], after["commit"]) == ("ok", C1)


async def test_a_later_run_does_not_move_a_checkpoint(async_client, admin_token, nas_id, change):
    await take(async_client, admin_token, change)
    await result(async_client, nas_id, job_time="0.000001")
    await take(async_client, admin_token, change, "after")
    await result(async_client, nas_id, job_time="0.000002")
    await result(async_client, nas_id, "post_store", job_time="0.000002", commitref=C2)
    dev = await device(async_client, admin_token, change)
    assert (dev["before"]["commit"], dev["after"]["commit"]) == (BASE, C2)


@pytest.mark.parametrize("event", ["node_success", "node_fail"])
async def test_a_run_started_before_the_request_does_not_count(
    async_client, admin_token, nas_id, change, asked, event
):
    await take(async_client, admin_token, change)
    await result(async_client, nas_id, event, job_time=LONG)
    assert (await device(async_client, admin_token, change))["before"]["state"] == "pending"
    # Oxidized ignores a request for a NAS already running, so it is asked again.
    assert asked == [nas_id, nas_id]
    await result(async_client, nas_id)
    assert (await device(async_client, admin_token, change))["before"]["state"] == "ok"


@pytest.mark.parametrize("job_time", [None, "", "abc", "nan", "-5"])
async def test_a_run_of_unknown_start_fails_the_checkpoint(
    async_client, admin_token, nas_id, change, asked, job_time
):
    await take(async_client, admin_token, change)
    await result(async_client, nas_id, job_time=job_time)
    before = (await device(async_client, admin_token, change))["before"]
    assert before["state"] == "failed"
    assert before["error"] == "Oxidized did not say when the backup started. Restart its container and try again"
    assert asked == [nas_id]


async def test_a_failed_backup_is_not_a_checkpoint_and_can_be_repeated(async_client, admin_token, nas_id, change):
    await take(async_client, admin_token, change)
    await result(async_client, nas_id, "node_fail", err_type="Timeout", err_reason="no answer")
    before = (await device(async_client, admin_token, change))["before"]
    assert (before["state"], before["commit"], before["error"]) == ("failed", None, "Timeout: no answer")

    assert (await take(async_client, admin_token, change, nas_ids=[nas_id])).status_code == 202
    await result(async_client, nas_id)
    before = (await device(async_client, admin_token, change))["before"]
    assert (before["state"], before["error"]) == ("ok", None)


async def test_before_is_kept_and_after_can_be_repeated(async_client, admin_token, nas_id, change, asked):
    for phase in ("before", "after"):
        await take(async_client, admin_token, change, phase)
        await result(async_client, nas_id)
    resp = await take(async_client, admin_token, change, "before", [nas_id])
    assert (resp.status_code, resp.json()["detail"]) == (409, "The checkpoint before the change is already taken")
    assert (await take(async_client, admin_token, change, "after", [nas_id])).status_code == 202
    assert len(asked) == 3


async def test_all_skips_the_devices_already_taken(async_client, admin_token, maker, profile, nas_id, asked):
    other = await backed_up(maker, profile, nasname="192.0.2.41", shortname="sw-2")
    change = await add_record(maker, [nas_id, other], now() - MIN, now() + HOUR)
    await take(async_client, admin_token, change, nas_ids=[nas_id])
    await result(async_client, nas_id)
    assert (await take(async_client, admin_token, change)).status_code == 202
    assert asked == [nas_id, other]


async def test_before_taken_long_after_the_start_is_late(async_client, admin_token, maker, nas_id):
    change = await add_record(maker, [nas_id], now() - HOUR, now() + HOUR)
    for phase in ("before", "after"):
        await take(async_client, admin_token, change, phase)
    dev = await device(async_client, admin_token, change)
    assert (dev["before"]["late"], dev["after"]["late"]) == (True, False)


async def test_before_finished_long_after_the_start_is_late(async_client, admin_token, maker, nas_id, change):
    """Asked for in time, but the version is the one of a run that ended later."""
    await take(async_client, admin_token, change)
    await result(async_client, nas_id)
    async with maker() as db:
        await db.execute(update(ChangeCheckpoint).values(finished_at=now() + 10 * MIN))
        await db.commit()
    assert (await device(async_client, admin_token, change))["before"]["late"] is True


@pytest.mark.parametrize(("values", "error"), [
    ({"backup_enabled": False}, "Backup is off for this NAS"),
    ({"credential_profile_id": None}, "This NAS has no credential profile"),
])
async def test_a_nas_without_backups_fails_with_the_reason(
    async_client, admin_token, maker, nas_id, change, asked, values, error
):
    async with maker() as db:
        await db.execute(update(NasManagement).where(NasManagement.nas_id == nas_id).values(**values))
        await db.commit()
    resp = await take(async_client, admin_token, change)
    assert resp.status_code == 202
    before = resp.json()["devices"][0]["before"]
    assert (before["state"], before["error"]) == ("failed", error)
    assert asked == []


async def test_oxidized_refusing_fails_the_checkpoint(async_client, admin_token, change, monkeypatch):
    def fail(_):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(oxidized, "request_backup", fail)
    before = (await take(async_client, admin_token, change)).json()["devices"][0]["before"]
    assert (before["state"], before["error"]) == ("failed", "Oxidized does not answer")


async def test_oxidized_stopped(async_client, admin_token, change, asked, monkeypatch):
    monkeypatch.setattr(oxidized, "container_state", lambda: "stopped")
    resp = await take(async_client, admin_token, change)
    assert (resp.status_code, resp.json()["detail"]) == (503, "Oxidized is not running")
    assert (await device(async_client, admin_token, change))["before"] is None
    assert asked == []


async def test_who_and_what_is_refused(async_client, admin_token, auditor_token, maker, nas_id, change, asked):
    assert (await take(async_client, auditor_token, change)).status_code == 403
    assert (await take(async_client, admin_token, 999999)).status_code == 404
    assert (await take(async_client, admin_token, change, "during")).status_code == 422
    resp = await take(async_client, admin_token, change, nas_ids=[nas_id + 1000])
    assert (resp.status_code, resp.json()["detail"]) == (422, "The change record does not include this NAS")
    cancelled = await add_record(maker, [nas_id], now(), now() + HOUR, cancelled_by="t", cancelled_at=now())
    resp = await take(async_client, admin_token, cancelled)
    assert (resp.status_code, resp.json()["detail"]) == (409, "The change record is cancelled")
    assert asked == []


async def test_deleting_the_nas_keeps_its_checkpoints(async_client, admin_token, maker, nas_id, change):
    await take(async_client, admin_token, change)
    await result(async_client, nas_id)
    async with maker() as db:
        await db.execute(delete(Nas).where(Nas.id == nas_id))
        await db.commit()
        assert len((await db.execute(select(ChangeCheckpoint))).scalars().all()) == 1
    dev = await device(async_client, admin_token, change)
    assert dev["nas_id"] is None and dev["before"]["commit"] == BASE


async def test_without_a_request_a_run_changes_nothing(async_client, admin_token, nas_id, change, asked):
    await result(async_client, nas_id, job_time=LONG)
    assert (await device(async_client, admin_token, change))["before"] is None
    assert asked == []


async def test_an_old_result_does_not_settle_a_newer_request(maker, nas_id, change):
    from app.services import checkpoints

    async with maker() as db:
        device_id = await db.scalar(select(ChangeRecordNas.id).where(ChangeRecordNas.change_id == change))
        db.add(ChangeCheckpoint(change_nas_id=device_id, phase="after", state="pending",
                                requested_by="t", requested_at=now()))
        await db.commit()
        [read] = await checkpoints._pending(db, nas_id)
        newer = now() + MIN
        async with maker() as other:
            await other.execute(update(ChangeCheckpoint).values(requested_at=newer))
            await other.commit()
        await checkpoints._settle(db, read, state="ok", commit=C1)
        await db.commit()
    async with maker() as db:
        row = (await db.execute(select(ChangeCheckpoint))).scalar_one()
        assert (row.state, row.commit, row.requested_at) == ("pending", None, newer)


async def test_checkpoints_are_read_with_a_lock(maker, nas_id, change):
    """The success and the commit of a run arrive together. On MariaDB a plain
    read could miss what the other one just stored."""
    from sqlalchemy.dialects import mysql

    from app.services import checkpoints

    seen = []
    async with maker() as db:
        execute = db.execute

        async def spy(statement, *args, **kw):
            seen.append(str(statement.compile(dialect=mysql.dialect())))
            return await execute(statement, *args, **kw)

        db.execute = spy
        await checkpoints.finish(db, nas_id, now=now(), job_time=SHORT, commit=BASE)
        await checkpoints.stored(db, nas_id, job_time=SHORT, commit=C1)
    reads = [s for s in seen if "FROM change_checkpoints" in s]
    assert len(reads) == 2 and all(s.endswith("FOR UPDATE") for s in reads)
