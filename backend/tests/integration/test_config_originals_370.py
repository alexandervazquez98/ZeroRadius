"""Encrypted original configurations (#370)."""

from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import AppAuditLog, ConfigOriginal, Module, Nas, NasManagement
from app.services import config_originals, oxidized

TOKEN = "ox-token-0123456789abcdef0123456789"
HDR = {"X-ZR-Oxidized-Token": TOKEN}
# Not valid UTF-8 on purpose: the file must come back byte for byte.
CONFIG = b'{\r\n "snmpReadOnlyCommunity": "ro-secret-1",\n "name": "\xff\xf1"}'


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(ConfigOriginal))
            await db.execute(delete(NasManagement))
            await db.execute(delete(Module))
            await db.execute(delete(AppAuditLog).where(AppAuditLog.action == "config_original_download"))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
async def on(maker, monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("OXIDIZED_API_TOKEN", TOKEN)
    monkeypatch.setenv("OXIDIZED_HOST", "127.0.0.1")
    monkeypatch.setattr(oxidized, "container_state", lambda: "running")
    async with maker() as db:
        db.add(Module(key="device_access", enabled=True, updated_by="t"))
        db.add(Module(key="config_backup", enabled=True, updated_by="t"))
        await db.commit()


async def add_nas(maker, nasname="192.0.2.70", model="cambiumepmp") -> int:
    async with maker() as db:
        nas = Nas(nasname=nasname, shortname="epmp ap/1", secret="s")
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="cambium", model=model, protocol="ssh",
                             backup_enabled=True, updated_by="t"))
        await db.commit()
        return nas.id


async def send(client, nas_id, content=CONFIG, headers=HDR):
    return await client.post(f"/internal/oxidized/originals?node=nas-{nas_id}", content=content, headers=headers)


async def stored(maker, nas_id) -> list[ConfigOriginal]:
    async with maker() as db:
        return list((await db.execute(
            select(ConfigOriginal).where(ConfigOriginal.nas_id == nas_id).order_by(ConfigOriginal.id)
        )).scalars())


async def listed(client, token, nas_id):
    return await client.get(f"/config-backup/nas/{nas_id}/originals", headers=auth(token))


async def download(client, token, nas_id, original_id, reason="Replace the radio"):
    return await client.post(
        f"/config-backup/nas/{nas_id}/originals/{original_id}/download",
        json={"reason": reason}, headers=auth(token),
    )


async def test_an_original_is_encrypted_and_downloaded_unchanged(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)

    assert (await send(async_client, nas_id)).status_code == 204

    (row,) = await stored(maker, nas_id)
    assert "ro-secret-1" not in row.content_enc
    resp = await listed(async_client, admin_token, nas_id)
    assert resp.status_code == 200
    body = resp.json()
    assert body["supported"] is True
    (item,) = body["items"]
    assert item["id"] == row.id and item["size_bytes"] == len(CONFIG)
    assert item["stored_at"] and item["last_seen_at"]
    assert "ro-secret-1" not in resp.text and row.content_enc not in resp.text

    file = await download(async_client, admin_token, nas_id, row.id)

    assert file.status_code == 200
    assert file.content == CONFIG
    assert file.headers["cache-control"] == "no-store"
    assert file.headers["content-type"] == "application/octet-stream"
    assert file.headers["content-disposition"].startswith('attachment; filename="epmp_ap_1-')
    assert file.headers["content-disposition"].endswith('-original.json"')


async def test_a_download_is_audited_with_its_reason(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    await send(async_client, nas_id)
    (row,) = await stored(maker, nas_id)

    await download(async_client, admin_token, nas_id, row.id, reason="  Replace the radio ")

    async with maker() as db:
        (entry,) = (await db.execute(
            select(AppAuditLog).where(AppAuditLog.action == "config_original_download")
        )).scalars().all()
    value = entry.new_value if isinstance(entry.new_value, dict) else json.loads(entry.new_value)
    assert value["original_id"] == row.id and value["reason"] == "Replace the radio"
    assert entry.target_user == "192.0.2.70"
    assert "ro-secret-1" not in json.dumps(value)


@pytest.mark.parametrize("reason", ["", "   ", "x" * 501])
async def test_a_download_needs_a_reason(async_client, admin_token, maker, on, reason):
    nas_id = await add_nas(maker)
    await send(async_client, nas_id)
    (row,) = await stored(maker, nas_id)

    assert (await download(async_client, admin_token, nas_id, row.id, reason=reason)).status_code == 422


async def test_an_auditor_cannot_list_or_download(async_client, auditor_token, maker, on):
    nas_id = await add_nas(maker)
    await send(async_client, nas_id)
    (row,) = await stored(maker, nas_id)

    assert (await listed(async_client, auditor_token, nas_id)).status_code == 403
    assert (await download(async_client, auditor_token, nas_id, row.id)).status_code == 403


async def test_an_original_of_another_nas_is_not_found(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker)
    other = await add_nas(maker, nasname="192.0.2.71")
    await send(async_client, nas_id)
    (row,) = await stored(maker, nas_id)

    assert (await download(async_client, admin_token, other, row.id)).status_code == 404


async def test_an_unchanged_configuration_is_stored_once(async_client, maker, on):
    nas_id = await add_nas(maker)
    await send(async_client, nas_id)
    (first,) = await stored(maker, nas_id)

    await send(async_client, nas_id)

    (row,) = await stored(maker, nas_id)
    assert row.stored_at == first.stored_at
    assert row.last_seen_at > first.last_seen_at


async def test_only_the_last_ten_versions_are_kept(async_client, maker, on):
    nas_id = await add_nas(maker)
    other = await add_nas(maker, nasname="192.0.2.71")
    await send(async_client, other)
    for n in range(12):
        await send(async_client, nas_id, b'{"n": %d}' % n)

    rows = await stored(maker, nas_id)

    assert [config_originals.decrypt(r) for r in rows] == [b'{"n": %d}' % n for n in range(2, 12)]
    assert len(await stored(maker, other)) == 1


async def test_going_back_to_an_older_configuration_is_a_new_version(async_client, maker, on):
    nas_id = await add_nas(maker)
    for content in (b"{}", b'{"a": 1}', b"{}"):
        await send(async_client, nas_id, content)

    assert len(await stored(maker, nas_id)) == 3


@pytest.mark.parametrize("key", ["", "not-a-key"])
async def test_nothing_is_stored_without_a_valid_key(async_client, maker, on, monkeypatch, key):
    nas_id = await add_nas(maker)
    monkeypatch.setenv("ZR_VAULT_KEY", key)

    assert (await send(async_client, nas_id)).status_code == 503

    assert await stored(maker, nas_id) == []


async def test_a_download_with_the_wrong_key_is_refused_and_not_audited(
    async_client, admin_token, maker, on, monkeypatch
):
    nas_id = await add_nas(maker)
    await send(async_client, nas_id)
    (row,) = await stored(maker, nas_id)
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())

    resp = await download(async_client, admin_token, nas_id, row.id)

    assert resp.status_code == 503
    async with maker() as db:
        count = await db.scalar(select(func.count()).select_from(AppAuditLog).where(
            AppAuditLog.action == "config_original_download"))
    assert count == 0


async def test_only_oxidized_can_send_an_original(async_client, admin_token, maker, on, monkeypatch):
    nas_id = await add_nas(maker)

    assert (await send(async_client, nas_id, headers={})).status_code == 401
    assert (await send(async_client, nas_id, headers=auth(admin_token))).status_code == 401
    monkeypatch.setenv("OXIDIZED_HOST", "192.0.2.250")
    assert (await send(async_client, nas_id)).status_code == 403
    assert await stored(maker, nas_id) == []


async def test_bad_originals_are_refused(async_client, maker, on, monkeypatch):
    nas_id = await add_nas(maker)
    monkeypatch.setattr(config_originals, "MAX_BYTES", 10)

    assert (await send(async_client, 999999)).status_code == 404
    assert (await send(async_client, nas_id, b"")).status_code == 422
    assert (await send(async_client, nas_id, b"x" * 11)).status_code == 413
    assert await stored(maker, nas_id) == []


async def test_originals_are_encrypted_again_with_a_new_key(async_client, maker, on, monkeypatch):
    nas_id = await add_nas(maker)
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("ZR_VAULT_KEY", old)
    await send(async_client, nas_id, b'{"a": 1}')
    monkeypatch.setenv("ZR_VAULT_KEY", f"{new},{old}")
    await send(async_client, nas_id, b'{"a": 2}')

    async with maker() as db:
        assert await config_originals.reencrypt(db) == (1, 0)
        assert await config_originals.reencrypt(db) == (0, 0)

    monkeypatch.setenv("ZR_VAULT_KEY", new)
    assert [config_originals.decrypt(r) for r in await stored(maker, nas_id)] == [b'{"a": 1}', b'{"a": 2}']


async def test_a_version_deleted_meanwhile_does_not_stop_the_others(async_client, maker, on, monkeypatch):
    nas_id = await add_nas(maker)
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("ZR_VAULT_KEY", old)
    for content in (b'{"a": 1}', b'{"a": 2}'):
        await send(async_client, nas_id, content)
    first, second = await stored(maker, nas_id)
    monkeypatch.setenv("ZR_VAULT_KEY", f"{new},{old}")
    deleted = []

    async def delete_first():
        async with maker() as other:
            await other.execute(delete(ConfigOriginal).where(ConfigOriginal.id == first.id))
            await other.commit()

    async with maker() as db:
        execute = db.execute

        async def racing(statement, *args, **kwargs):
            if statement.is_update and not deleted:
                deleted.append(True)
                await db.rollback()
                await delete_first()
            return await execute(statement, *args, **kwargs)

        monkeypatch.setattr(db, "execute", racing)
        assert await config_originals.reencrypt(db) == (1, 0)

    assert deleted
    monkeypatch.setenv("ZR_VAULT_KEY", new)
    (row,) = await stored(maker, nas_id)
    assert row.id == second.id and config_originals.decrypt(row) == b'{"a": 2}'


async def test_an_original_of_a_lost_key_is_kept_and_counted(async_client, maker, on, monkeypatch):
    nas_id = await add_nas(maker)
    await send(async_client, nas_id)
    (before,) = await stored(maker, nas_id)
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())

    async with maker() as db:
        assert await config_originals.reencrypt(db) == (0, 1)

    (after,) = await stored(maker, nas_id)
    assert after.content_enc == before.content_enc
    # The next backup is stored even though the last one cannot be read.
    await send(async_client, nas_id)
    assert len(await stored(maker, nas_id)) == 2


async def test_other_models_have_no_originals(async_client, admin_token, maker, on):
    nas_id = await add_nas(maker, model="ios")

    body = (await listed(async_client, admin_token, nas_id)).json()

    assert body == {"supported": False, "items": []}
