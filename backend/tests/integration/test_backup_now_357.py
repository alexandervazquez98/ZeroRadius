"""Back up one NAS on demand from the panel (#357)."""

from __future__ import annotations

import json
import urllib.error

import pytest
from sqlalchemy import select, update

from app.models.models import AppAuditLog, NasManagement
from app.services import oxidized
from tests.integration.test_config_backup_266 import (  # noqa: F401  (fixtures)
    HDR,
    auth,
    env,
    maker,
    on,
    seed,
)
from tests.integration.test_config_new_glow_342 import shown, store

# ruff: noqa: F811


@pytest.fixture(autouse=True)
def asked(monkeypatch):
    """NAS ids Oxidized was asked to back up."""
    ids: list[int] = []
    monkeypatch.setattr(oxidized, "request_backup", ids.append)
    monkeypatch.setattr(oxidized, "container_state", lambda: "running")
    oxidized.manual_requests.clear()
    yield ids
    oxidized.manual_requests.clear()


async def back_up(client, token, nas_id: int):
    return await client.post(f"/config-backup/nas/{nas_id}/backup", headers=auth(token))


async def report(client, nas_id: int, event: str, **data) -> None:
    resp = await client.post(
        "/internal/oxidized/events", headers=HDR, data={"node": f"nas-{nas_id}", "event": event, **data}
    )
    assert resp.status_code == 204, resp.text


@pytest.fixture
async def nas_id(maker, on) -> int:
    return await seed(maker)


async def test_admin_requests_a_backup(async_client, admin_token, maker, nas_id, asked):
    assert (await shown(async_client, admin_token, nas_id))["backup_requested_at"] is None

    resp = await back_up(async_client, admin_token, nas_id)

    assert resp.status_code == 202, resp.text
    assert asked == [nas_id]
    pending = (await shown(async_client, admin_token, nas_id))["backup_requested_at"]
    assert pending and pending == resp.json()["requested_at"]
    async with maker() as db:
        entry = (
            await db.execute(select(AppAuditLog).where(AppAuditLog.action == "config_backup_request")
                             .order_by(AppAuditLog.id.desc()))
        ).scalars().first()
    assert entry is not None
    value = entry.new_value if isinstance(entry.new_value, dict) else json.loads(entry.new_value)
    assert value == {"nas_id": nas_id}


async def test_superadmin_can_request_it(async_client, superadmin_token, nas_id, asked):
    assert (await back_up(async_client, superadmin_token, nas_id)).status_code == 202
    assert asked == [nas_id]


async def test_auditor_cannot_request_it(async_client, auditor_token, nas_id, asked):
    assert (await back_up(async_client, auditor_token, nas_id)).status_code == 403
    assert asked == []


@pytest.mark.parametrize(("event", "data", "status"), [
    ("node_success", {"status": "success"}, "ok"),
    ("node_fail", {"err_type": "Timeout", "err_reason": "no answer"}, "failed"),
])
async def test_the_result_ends_the_request(async_client, admin_token, nas_id, event, data, status):
    await back_up(async_client, admin_token, nas_id)

    await report(async_client, nas_id, event, **data)

    item = await shown(async_client, admin_token, nas_id)
    assert item["backup_requested_at"] is None
    assert item["last_status"] == status


async def test_storing_the_commit_is_not_the_result(async_client, admin_token, nas_id):
    """node_success and post_store come separately; only the first says it finished."""
    await back_up(async_client, admin_token, nas_id)
    await store(async_client, nas_id, "a" * 40)
    assert (await shown(async_client, admin_token, nas_id))["backup_requested_at"]


async def test_backup_off_is_refused(async_client, admin_token, maker, nas_id, asked):
    async with maker() as db:
        await db.execute(update(NasManagement).where(NasManagement.nas_id == nas_id).values(backup_enabled=False))
        await db.commit()
    resp = await back_up(async_client, admin_token, nas_id)
    assert (resp.status_code, resp.json()["detail"]) == (409, "Backup is off for this NAS")
    assert asked == []


async def test_no_credentials_is_refused(async_client, admin_token, maker, nas_id, asked):
    async with maker() as db:
        await db.execute(
            update(NasManagement).where(NasManagement.nas_id == nas_id).values(credential_profile_id=None)
        )
        await db.commit()
    resp = await back_up(async_client, admin_token, nas_id)
    assert (resp.status_code, resp.json()["detail"]) == (409, "This NAS has no credential profile")
    assert asked == []


async def test_unknown_nas(async_client, admin_token, on):
    assert (await back_up(async_client, admin_token, 999999)).status_code == 404


async def test_oxidized_stopped(async_client, admin_token, nas_id, asked, monkeypatch):
    monkeypatch.setattr(oxidized, "container_state", lambda: "stopped")
    resp = await back_up(async_client, admin_token, nas_id)
    assert (resp.status_code, resp.json()["detail"]) == (503, "Oxidized is not running")
    assert asked == []


@pytest.mark.parametrize(("error", "code", "detail"), [
    (urllib.error.HTTPError("u", 404, "x", None, None), 409,
     "Oxidized has not loaded this NAS yet. Try again in a minute"),
    (urllib.error.URLError("refused"), 503, "Oxidized does not answer"),
    (TimeoutError(), 503, "Oxidized does not answer"),
])
async def test_a_refused_request_is_not_pending(
    async_client, admin_token, nas_id, monkeypatch, error, code, detail
):
    def fail(_):
        raise error

    monkeypatch.setattr(oxidized, "request_backup", fail)
    resp = await back_up(async_client, admin_token, nas_id)
    assert (resp.status_code, resp.json()["detail"]) == (code, detail)
    assert (await shown(async_client, admin_token, nas_id))["backup_requested_at"] is None
