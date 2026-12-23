"""New configurations stay marked until someone acknowledges or reads them (#342)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.models.models import AppAuditLog, NasBackupStatus
from tests.integration.test_config_history_269 import (  # noqa: F401  (fixtures)
    HDR,
    MID,
    NEW,
    OLD,
    add_nas,
    auth,
    maker,
    on,
    repo,
)

# ruff: noqa: F811


async def store(client, nas_id: int, commit: str) -> None:
    resp = await client.post(
        "/internal/oxidized/events", headers=HDR,
        data={"node": f"nas-{nas_id}", "event": "post_store", "commitref": commit},
    )
    assert resp.status_code == 204, resp.text


async def shown(client, token, nas_id: int) -> dict:
    resp = await client.get("/config-backup/status", headers=auth(token))
    assert resp.status_code == 200, resp.text
    return next(i for i in resp.json()["items"] if i["nas_id"] == nas_id)


async def ack(client, token, nas_id: int, commit: str):
    return await client.post(f"/config-backup/nas/{nas_id}/ack", headers=auth(token), json={"commit": commit})


async def row(maker, nas_id: int) -> NasBackupStatus:
    async with maker() as db:
        return await db.get(NasBackupStatus, nas_id)


async def test_a_stored_configuration_is_new(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, NEW)
    item = await shown(async_client, admin_token, nas_id)
    assert item["is_new"] is True
    assert item["last_commit_at"]


async def test_a_success_without_changes_is_not_new(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    resp = await async_client.post(
        "/internal/oxidized/events", headers=HDR,
        data={"node": f"nas-{nas_id}", "event": "node_success", "status": "success"},
    )
    assert resp.status_code == 204
    item = await shown(async_client, admin_token, nas_id)
    assert item["is_new"] is False
    assert item["last_commit_at"] is None


async def test_commits_from_before_the_upgrade_are_not_new(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    async with maker() as db:
        db.add(NasBackupStatus(nas_id=nas_id, last_status="ok", last_commit=OLD))
        await db.commit()
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is False


async def test_ack_turns_it_off_for_everyone_and_is_recorded(
    async_client, admin_token, auditor_token, maker, on
):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, NEW)
    assert (await ack(async_client, admin_token, nas_id, NEW)).status_code == 204
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is False
    assert (await shown(async_client, auditor_token, nas_id))["is_new"] is False

    first = await row(maker, nas_id)
    assert first.acked_commit == NEW and first.acked_by and first.acked_at
    async with maker() as db:
        entry = (await db.execute(
            select(AppAuditLog).where(AppAuditLog.action == "config_ack").order_by(AppAuditLog.id.desc())
        )).scalars().first()
    assert entry.target_user == "192.0.2.40"
    assert json.loads(entry.new_value) == {"commit": NEW}

    # The first acknowledgement is kept.
    assert (await ack(async_client, auditor_token, nas_id, NEW)).status_code == 204
    again = await row(maker, nas_id)
    assert (again.acked_by, again.acked_at) == (first.acked_by, first.acked_at)


async def test_a_later_change_is_new_again(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, MID)
    assert (await ack(async_client, admin_token, nas_id, MID)).status_code == 204
    await store(async_client, nas_id, NEW)
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is True


async def test_an_ack_for_an_older_commit_does_not_hide_a_newer_one(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, MID)
    await store(async_client, nas_id, NEW)
    resp = await ack(async_client, admin_token, nas_id, MID)
    assert resp.status_code == 409
    assert resp.json()["detail"] == "A newer configuration was stored"
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is True


async def test_a_repeated_event_keeps_the_date_and_the_ack(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, NEW)
    assert (await ack(async_client, admin_token, nas_id, NEW)).status_code == 204
    before = (await row(maker, nas_id)).last_commit_at
    await store(async_client, nas_id, NEW)
    assert (await row(maker, nas_id)).last_commit_at == before
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is False


@pytest.mark.parametrize("path", [
    f"versions/{NEW}",
    f"versions/{NEW}/download",
    f"diff?from={MID}&to={NEW}",
    f"diff?from={MID}&to={NEW}&full=true",
])
async def test_reading_the_new_configuration_turns_it_off(
    async_client, admin_token, auditor_token, maker, on, repo, path
):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, NEW)
    resp = await async_client.get(f"/config-backup/nas/{nas_id}/{path}", headers=auth(auditor_token))
    assert resp.status_code == 200, resp.text
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is False
    assert (await row(maker, nas_id)).acked_by


@pytest.mark.parametrize("path", [
    "versions",
    f"versions/{MID}",
    f"versions/{MID}/download",
    f"diff?from={OLD}&to={MID}",
])
async def test_reading_an_older_configuration_keeps_it_on(
    async_client, admin_token, maker, on, repo, path
):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, NEW)
    resp = await async_client.get(f"/config-backup/nas/{nas_id}/{path}", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is True


async def test_a_failed_read_keeps_it_on(async_client, admin_token, maker, on, repo):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, NEW)
    repo.running = False
    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions/{NEW}", headers=auth(admin_token))
    assert resp.status_code == 503
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is True


async def test_ack_needs_a_role_and_a_nas(async_client, helpdesk_token, admin_token, maker, on):
    nas_id = await add_nas(maker)
    await store(async_client, nas_id, NEW)
    assert (await ack(async_client, helpdesk_token, nas_id, NEW)).status_code == 403
    assert (await ack(async_client, admin_token, 999999, NEW)).status_code == 404
    assert (await shown(async_client, admin_token, nas_id))["is_new"] is True
