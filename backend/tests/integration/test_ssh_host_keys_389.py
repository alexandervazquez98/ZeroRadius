"""SSH host keys of the devices (#389): store, checks, notifications, API, runner and Oxidized."""

from __future__ import annotations

import base64
import datetime
import hashlib
import struct

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AppAuditLog,
    AutomationRun,
    CredentialProfile,
    Module,
    Nas,
    NasManagement,
    NasSshHostKey,
    Notification,
)
from app.services import ansible_engine, oxidized, ssh_host_keys
from app.services.vault import get_vault

TOKEN = "ox-token-0123456789abcdef0123456789"


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def key(seed: str, key_type: str = "ssh-ed25519") -> str:
    """A well formed public key blob, base64 (the store never does crypto with it)."""
    name = key_type.encode()
    body = hashlib.sha256(seed.encode()).digest()
    blob = struct.pack(">I", len(name)) + name + struct.pack(">I", len(body)) + body
    return base64.b64encode(blob).decode()


def fp(public_key: str) -> str:
    digest = hashlib.sha256(base64.b64decode(public_key)).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


KEY_A, KEY_B, KEY_C = key("a"), key("b"), key("c")


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(NasSshHostKey))
            await db.execute(delete(AutomationRun))
            await db.execute(delete(NasManagement))
            await db.execute(delete(CredentialProfile))
            await db.execute(delete(Module))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(Notification).where(Notification.source == "ssh_host_key"))
            await db.execute(delete(AppAuditLog).where(AppAuditLog.action == "ssh_host_key_accept"))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
async def on(maker, monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("OXIDIZED_API_TOKEN", TOKEN)
    monkeypatch.setenv("OXIDIZED_HOST", "127.0.0.1")
    monkeypatch.setenv(ansible_engine.TOKEN_ENV, TOKEN)
    monkeypatch.setattr(oxidized, "container_state", lambda: "running")
    async with maker() as db:
        for name in ("device_access", "config_backup", "credential_rotation"):
            db.add(Module(key=name, enabled=True, updated_by="t"))
        await db.commit()


async def add_nas(maker, nasname="192.0.2.80", shortname="sw-1") -> int:
    async with maker() as db:
        nas = Nas(nasname=nasname, shortname=shortname, secret="s")
        db.add(nas)
        await db.flush()
        profile = CredentialProfile(
            name=f"p-{nas.id}", username_enc=get_vault().encrypt("svc"),
            password_enc=get_vault().encrypt("Pw-123456"), source="local",
            updated_at=datetime.datetime(2026, 1, 1), updated_by="t",
        )
        db.add(profile)
        await db.flush()
        db.add(NasManagement(
            nas_id=nas.id, vendor="cisco", model="ios", protocol="ssh", credential_profile_id=profile.id,
            backup_enabled=True, updated_at=datetime.datetime(2026, 1, 1), updated_by="t",
        ))
        await db.commit()
        return nas.id


async def offer(maker, nas_id, public_key, key_type="ssh-ed25519"):
    async with maker() as db:
        decision = await ssh_host_keys.offered(db, await db.get(Nas, nas_id), key_type, public_key)
        await db.commit()
        return decision


async def row(maker, nas_id):
    async with maker() as db:
        return await db.get(NasSshHostKey, nas_id)


async def notes(maker):
    async with maker() as db:
        return (await db.execute(
            select(Notification).where(Notification.source == "ssh_host_key").order_by(Notification.id)
        )).scalars().all()


# ── the store (S1, S4, S9) ────────────────────────────────────────────────────


async def test_the_first_key_is_trusted_and_stored_as_automatic(maker, on):
    nas_id = await add_nas(maker)
    assert (await offer(maker, nas_id, KEY_A)).trusted
    stored = await row(maker, nas_id)
    assert (stored.key_type, stored.public_key, stored.fingerprint) == ("ssh-ed25519", KEY_A, fp(KEY_A))
    assert (stored.accepted_by, stored.address) == ("automatic", "192.0.2.80:22")
    assert stored.accepted_at is not None and stored.pending_fingerprint is None
    assert await notes(maker) == []


async def test_the_same_key_stays_trusted(maker, on):
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    accepted_at = (await row(maker, nas_id)).accepted_at
    assert (await offer(maker, nas_id, KEY_A)).trusted
    assert (await row(maker, nas_id)).accepted_at == accepted_at


async def test_a_changed_key_is_refused_kept_pending_and_notified_once(maker, on):
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    for _ in range(3):
        decision = await offer(maker, nas_id, KEY_B)
        assert not decision.trusted and decision.reason.startswith("SSH host key changed")
    stored = await row(maker, nas_id)
    assert (stored.public_key, stored.pending_public_key) == (KEY_A, KEY_B)
    assert stored.pending_fingerprint == fp(KEY_B) and stored.pending_seen_at is not None
    [note] = await notes(maker)
    assert note.level == "warning" and "sw-1" in note.title
    assert fp(KEY_A) in note.message and fp(KEY_B) in note.message


async def test_another_offered_key_is_a_new_notification(maker, on):
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    for public_key in (KEY_B, KEY_C, KEY_B):
        await offer(maker, nas_id, public_key)
    assert len(await notes(maker)) == 2
    assert (await row(maker, nas_id)).pending_fingerprint == fp(KEY_B)


async def test_a_change_after_accepting_notifies_again_even_for_a_key_seen_before(maker, on):
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    for new in (KEY_B, KEY_A, KEY_B):
        await offer(maker, nas_id, new)
        async with maker() as db:
            assert await ssh_host_keys.accept(db, nas_id, fp(new), "test_admin") is None
            await db.commit()
    assert len(await notes(maker)) == 3


async def test_the_accepted_key_seen_again_clears_the_pending_one(maker, on):
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    await offer(maker, nas_id, KEY_B)
    await offer(maker, nas_id, KEY_A)
    assert (await row(maker, nas_id)).pending_fingerprint is None


async def test_two_first_connections_at_once_store_one_key(maker, on):
    nas_id = await add_nas(maker)
    async with maker() as late:
        nas = await late.get(Nas, nas_id)
        real = ssh_host_keys.stored
        calls = []

        async def stored_before_the_other_insert(db, i, **kw):
            calls.append(i)
            if len(calls) == 1:  # both connections saw an empty store
                await offer(maker, nas_id, KEY_A)
                return None
            return await real(db, i, **kw)

        ssh_host_keys.stored = stored_before_the_other_insert
        try:
            decision = await ssh_host_keys.offered(late, nas, "ssh-ed25519", KEY_A)
            await late.commit()
        finally:
            ssh_host_keys.stored = real
    assert decision.trusted
    assert (await row(maker, nas_id)).public_key == KEY_A


async def test_a_public_key_that_does_not_match_its_type_is_rejected(maker, on):
    nas_id = await add_nas(maker)
    for key_type, public_key in (("ssh-rsa", KEY_A), ("ssh-ed25519", "%%%"), ("ssh-ed25519", "")):
        with pytest.raises(ValueError):
            await offer(maker, nas_id, public_key, key_type)
    assert await row(maker, nas_id) is None


async def test_a_new_address_keeps_the_key_and_says_so_when_it_differs(maker, on):
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    async with maker() as db:
        (await db.get(NasManagement, nas_id)).mgmt_ip = "192.0.2.99"
        await db.commit()
    decision = await offer(maker, nas_id, KEY_B)
    assert not decision.trusted and "192.0.2.80:22" in decision.reason
    assert (await offer(maker, nas_id, KEY_A)).trusted
    assert (await row(maker, nas_id)).address == "192.0.2.99:22"


async def test_deleting_a_nas_deletes_its_key(maker, on):
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    async with maker() as db:
        await db.delete(await db.get(NasManagement, nas_id))
        await db.commit()
        assert await db.get(NasSshHostKey, nas_id) is not None
        await db.execute(delete(Nas).where(Nas.id == nas_id))
        await db.commit()
    assert await row(maker, nas_id) is None


# ── Device Access API (S1, S5) ────────────────────────────────────────────────


async def pending_nas(maker, nasname="192.0.2.80", shortname="sw-1") -> int:
    nas_id = await add_nas(maker, nasname, shortname)
    await offer(maker, nas_id, KEY_A)
    await offer(maker, nas_id, KEY_B)
    return nas_id


async def accept(client, token, *items):
    return await client.post(
        "/device-access/host-keys/accept", headers=auth(token),
        json={"items": [{"nas_id": i, "fingerprint": f} for i, f in items]},
    )


async def test_device_access_shows_the_stored_and_the_pending_key(async_client, maker, on, admin_token):
    nas_id = await pending_nas(maker)
    listed = await async_client.get("/device-access/nas?q=192.0.2.80", headers=auth(admin_token))
    shown = listed.json()["items"][0]["host_key"]
    assert shown["key_type"] == "ssh-ed25519" and shown["fingerprint"] == fp(KEY_A)
    assert shown["accepted_by"] == "automatic" and shown["pending_fingerprint"] == fp(KEY_B)
    pending = await async_client.get("/device-access/host-keys/pending", headers=auth(admin_token))
    assert [(p["nas_id"], p["name"], p["host_key"]["pending_fingerprint"]) for p in pending.json()] == [
        (nas_id, "sw-1", fp(KEY_B))
    ]


@pytest.mark.parametrize("who", ["helpdesk_token", "auditor_token", "readonly_token"])
async def test_only_an_administrator_reads_or_accepts(async_client, maker, on, request, who):
    nas_id = await pending_nas(maker)
    token = request.getfixturevalue(who)
    assert (await async_client.get("/device-access/host-keys/pending", headers=auth(token))).status_code == 403
    assert (await accept(async_client, token, (nas_id, fp(KEY_B)))).status_code == 403
    assert (await row(maker, nas_id)).public_key == KEY_A


async def test_accepting_in_bulk_replaces_the_keys_and_audits_both_fingerprints(
    async_client, maker, on, admin_token
):
    first = await pending_nas(maker)
    second = await pending_nas(maker, "192.0.2.81", "sw-2")
    answer = await accept(async_client, admin_token, (first, fp(KEY_B)), (second, fp(KEY_B)))
    assert answer.status_code == 200
    assert [r["accepted"] for r in answer.json()["results"]] == [True, True]
    stored = await row(maker, first)
    assert (stored.public_key, stored.accepted_by, stored.pending_fingerprint) == (KEY_B, "test_admin", None)
    assert (await offer(maker, first, KEY_B)).trusted
    async with maker() as db:
        audits = (await db.execute(
            select(AppAuditLog).where(AppAuditLog.action == "ssh_host_key_accept")
        )).scalars().all()
    assert len(audits) == 2
    assert fp(KEY_A) in str(audits[0].old_value) and fp(KEY_B) in str(audits[0].new_value)


async def test_accepting_a_fingerprint_that_is_no_longer_pending_is_refused(
    async_client, maker, on, superadmin_token
):
    nas_id = await pending_nas(maker)
    await offer(maker, nas_id, KEY_C)  # changed after the administrator loaded the page
    answer = await accept(async_client, superadmin_token, (nas_id, fp(KEY_B)))
    [result] = answer.json()["results"]
    assert result["accepted"] is False and "changed" in result["message"]
    stored = await row(maker, nas_id)
    assert (stored.public_key, stored.pending_public_key) == (KEY_A, KEY_C)


# ── Oxidized endpoints (S2, S4, S11) ──────────────────────────────────────────

OX = {"X-ZR-Oxidized-Token": TOKEN}


async def test_oxidized_reads_the_stored_key_and_reports_the_offered_one(async_client, maker, on):
    nas_id = await add_nas(maker)
    url = f"/internal/oxidized/host-keys?node=nas-{nas_id}"
    assert (await async_client.get(url, headers=OX)).json() == {"key_type": None}

    async def report(public_key):
        return (await async_client.post(
            "/internal/oxidized/host-keys", headers=OX,
            data={"node": f"nas-{nas_id}", "key_type": "ssh-ed25519", "public_key": public_key},
        )).json()

    assert (await report(KEY_A))["trusted"] is True
    assert (await async_client.get(url, headers=OX)).json() == {"key_type": "ssh-ed25519"}
    refused = await report(KEY_B)
    assert refused["trusted"] is False and refused["reason"].startswith("SSH host key changed")
    assert len(await notes(maker)) == 1


async def test_the_oxidized_endpoints_need_the_token_and_a_known_node(async_client, maker, on):
    assert (await async_client.get("/internal/oxidized/host-keys?node=nas-1")).status_code == 401
    assert (await async_client.get("/internal/oxidized/host-keys?node=nas-987654", headers=OX)).status_code == 404


# ── automation (S2, S4, S11) ──────────────────────────────────────────────────


class FakeRunner:
    def __init__(self, offered=None, status="ok", msg="done"):
        self.offered, self.status, self.msg, self.payloads = offered, status, msg, []

    def __call__(self, payload, timeout):
        import copy

        self.payloads.append(copy.deepcopy(payload))
        hosts = {}
        for host in payload["hosts"]:
            entry = {"status": self.status, "msg": self.msg}
            if self.offered:
                entry["host_key"] = {"key_type": "ssh-ed25519", "public_key": self.offered}
            hosts[host["name"]] = entry
        return {"run_id": payload["run_id"], "status": "successful", "hosts": hosts, "output": ""}


async def run(maker, nas_id, runner):
    async with maker() as db:
        result = await ansible_engine.run_playbook(
            db, playbook="zr_show_version", nas_ids=[nas_id], purpose="t", requested_by="t", runner=runner,
        )
        return result.state, result.host_results, result.error


async def test_automation_sends_the_stored_key_and_stores_the_first_one(maker, on):
    nas_id = await add_nas(maker)
    first = FakeRunner(offered=KEY_A)
    await run(maker, nas_id, first)
    assert first.payloads[0]["hosts"][0]["host_key"] is None
    assert (await row(maker, nas_id)).public_key == KEY_A
    second = FakeRunner(offered=KEY_A)
    await run(maker, nas_id, second)
    assert second.payloads[0]["hosts"][0]["host_key"] == {"key_type": "ssh-ed25519", "public_key": KEY_A}


async def test_automation_reports_a_changed_key_with_its_own_reason(maker, on):
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    _, [host], _ = await run(maker, nas_id, FakeRunner(
        offered=KEY_B, status="failed", msg="SSH host key changed: no credentials were sent"))
    assert host["status"] == "failed" and host["msg"] == ssh_host_keys.CHANGED
    assert (await row(maker, nas_id)).pending_public_key == KEY_B
    assert len(await notes(maker)) == 1


async def test_work_already_done_is_not_reported_as_failed_by_a_key_stored_meanwhile(maker, on):
    """A backup stored another key type during the run: the password was rotated."""
    nas_id = await add_nas(maker)
    await offer(maker, nas_id, KEY_A)
    _, [host], _ = await run(maker, nas_id, FakeRunner(offered=KEY_B, status="changed", msg="done"))
    assert (host["status"], host["msg"]) == ("changed", "done")
    assert (await row(maker, nas_id)).pending_public_key == KEY_B
    assert len(await notes(maker)) == 1


@pytest.mark.parametrize("cause", ["error", "deleted"])
async def test_a_key_that_cannot_be_recorded_keeps_the_result_of_the_run(maker, on, monkeypatch, cause):
    nas_id = await add_nas(maker)
    runner = FakeRunner(offered=KEY_A, status="changed")
    if cause == "error":
        async def broken(*args):
            raise RuntimeError("deadlock")

        monkeypatch.setattr(ssh_host_keys, "offered", broken)
    else:
        real = ssh_host_keys.AsyncSession.get

        async def gone(self, model, ident, **kw):
            return None if model is Nas and runner.payloads else await real(self, model, ident, **kw)

        monkeypatch.setattr(ssh_host_keys.AsyncSession, "get", gone)
    state, [host], error = await run(maker, nas_id, runner)
    assert (state, host["status"], error) == ("successful", "changed", None)


async def test_automation_does_not_connect_when_the_store_cannot_be_read(maker, on, monkeypatch):
    nas_id = await add_nas(maker)

    async def broken(db, nas_id, **kw):
        raise RuntimeError("database is down")

    monkeypatch.setattr(ssh_host_keys, "stored", broken)
    runner = FakeRunner()
    state, _, error = await run(maker, nas_id, runner)
    assert runner.payloads == []
    assert state == "error" and error == ssh_host_keys.STORE_UNREADABLE
