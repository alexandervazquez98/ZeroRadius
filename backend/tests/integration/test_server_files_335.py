"""Integration tests: encrypted copy of the server files (#335)."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AdminUser,
    AppAuditLog,
    Notification,
    ServerFileChunk,
    ServerFileCopy,
    ServerFileKey,
)
from app.services.notifications import BackupWatcher
from app.services.server_files import get_status
from tests.integration.test_update_orders_251 import PASSWORD, PASSWORD_HASH

URL = "/system/server-files"


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
async def _clean(test_db):
    for model in (ServerFileChunk, ServerFileCopy, ServerFileKey, Notification):
        await test_db.execute(delete(model))
    # Other tests may change the shared password.
    await test_db.execute(
        update(AdminUser).where(AdminUser.role == "superadmin").values(hashed_password=PASSWORD_HASH)
    )
    await test_db.commit()


async def _key(db, age_hours=0):
    key = ServerFileKey(
        certificate="QUJD", fingerprint="abcd1234", created_by="root",
        created_at=_now() - timedelta(hours=age_hours),
    )
    db.add(key)
    await db.commit()
    return key


async def _copy(db, key):
    db.add(ServerFileCopy(
        key_id=key.id, created_at=_now(), node_name="node-1", size_bytes=2048, sha256="0" * 64
    ))
    await db.commit()


def _state(tmp_path, ok=True, age_hours=0, error=None):
    at = (_now() - timedelta(hours=age_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (tmp_path / "files.json").write_text(json.dumps(
        {"kind": "files", "ok": ok, "last_attempt": at, "last_success": at, "file": None, "error": error}
    ))


async def test_superadmin_creates_the_key_and_sees_it_once(async_client, superadmin_token, test_db):
    resp = await async_client.post(
        f"{URL}/recovery-key", json={"password": PASSWORD}, headers=_auth(superadmin_token)
    )
    assert resp.status_code == 201, resp.text
    assert resp.headers["cache-control"] == "no-store"
    key = resp.json()["recovery_key"]
    secret = key.removeprefix("ZRK1-")

    row = (await test_db.execute(select(ServerFileKey))).scalars().one()
    assert secret not in row.certificate and secret.replace("-", "") not in row.certificate
    logs = (await test_db.execute(select(AppAuditLog))).scalars().all()
    created = [entry for entry in logs if entry.action == "recovery_key_create"]
    assert created and row.fingerprint in created[-1].new_value
    assert not any(secret[:8] in (entry.new_value or "") for entry in logs)

    status = await async_client.get(URL, headers=_auth(superadmin_token))
    assert status.status_code == 200
    assert status.json()["key"]["fingerprint"] == row.fingerprint
    assert "certificate" not in status.text and secret[:8] not in status.text


async def test_the_key_needs_the_password_and_the_superadmin(async_client, superadmin_token, admin_token, test_db):
    wrong = await async_client.post(
        f"{URL}/recovery-key", json={"password": "nope"}, headers=_auth(superadmin_token)
    )
    assert wrong.status_code == 403
    admin = await async_client.post(
        f"{URL}/recovery-key", json={"password": PASSWORD}, headers=_auth(admin_token)
    )
    assert admin.status_code == 403
    assert (await async_client.post(f"{URL}/recovery-key", json={"password": PASSWORD})).status_code in (401, 403)
    assert (await test_db.execute(select(ServerFileKey))).scalars().all() == []


async def test_status_is_for_admins(async_client, admin_token, helpdesk_token):
    ok = await async_client.get(URL, headers=_auth(admin_token))
    assert ok.status_code == 200
    assert ok.json()["alert"] is True and "no recovery key" in ok.json()["reasons"][0]
    assert (await async_client.get(URL, headers=_auth(helpdesk_token))).status_code == 403


async def test_status_rules(test_db, tmp_path):
    new = await _key(test_db)
    assert (await get_status(test_db, tmp_path)).alert is False  # first copy on its way
    new.created_at = _now() - timedelta(hours=30)
    await test_db.commit()
    assert "no copy" in (await get_status(test_db, tmp_path)).reasons[0]

    await _copy(test_db, new)
    _state(tmp_path)
    good = await get_status(test_db, tmp_path)
    assert good.alert is False and good.last_copy.size_bytes == 2048

    _state(tmp_path, age_hours=27)
    assert "not checked" in (await get_status(test_db, tmp_path)).reasons[0]
    _state(tmp_path, ok=False, error="disk full")
    assert "disk full" in (await get_status(test_db, tmp_path)).reasons[0]
    (tmp_path / "files.json").write_text("{")
    assert (await get_status(test_db, tmp_path)).alert is True


async def test_a_copy_made_with_the_previous_key_does_not_count(test_db, tmp_path):
    old = await _key(test_db, age_hours=50)
    await _copy(test_db, old)
    await _key(test_db, age_hours=2)
    _state(tmp_path)
    status = await get_status(test_db, tmp_path)
    assert status.last_copy is None and "no copy" in status.reasons[0]


async def test_the_alert_is_notified_once_and_closes(test_db, tmp_path):
    watcher = BackupWatcher(async_sessionmaker(test_db.bind, class_=AsyncSession))
    status = await get_status(test_db, tmp_path)
    await watcher.check_server_files(status)
    await watcher.check_server_files(status)
    notes = (await test_db.execute(select(Notification))).scalars().all()
    assert [n.title for n in notes] == ["Server files copy"]
    await _key(test_db)
    await watcher.check_server_files(await get_status(test_db, tmp_path))
    test_db.expire_all()
    note = (await test_db.execute(select(Notification))).scalars().one()
    assert not note.dedup_key.endswith(":open")
