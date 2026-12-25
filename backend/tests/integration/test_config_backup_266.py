"""Config backup module (#266): Oxidized node source, run events, status API."""

from __future__ import annotations

import datetime
import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AppAuditLog,
    CredentialProfile,
    Module,
    Nas,
    NasBackupStatus,
    NasCategory,
    NasManagement,
)
from app.services import oxidized

TOKEN = "ox-token-0123456789abcdef0123456789"
PASSWORD = "Ox-Device-Pass-11aa"
ENABLE = "Ox-Enable-22bb"
HDR = {"X-ZR-Oxidized-Token": TOKEN}


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(NasBackupStatus))
            await db.execute(delete(NasManagement))
            await db.execute(delete(CredentialProfile))
            await db.execute(delete(Module))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(NasCategory).where(NasCategory.name.like("OX_%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("OXIDIZED_API_TOKEN", TOKEN)
    # The ASGI test client connects from 127.0.0.1.
    monkeypatch.setenv("OXIDIZED_HOST", "127.0.0.1")
    monkeypatch.setattr(oxidized, "container_state", lambda: "running")


async def enable(maker, *keys):
    async with maker() as db:
        for key in keys:
            db.add(Module(key=key, enabled=True, updated_by="t"))
        await db.commit()


@pytest.fixture
async def on(maker, env):
    await enable(maker, "device_access", "config_backup")


async def seed(maker, *, nasname="192.0.2.10", backup=True, profile=True, mgmt_ip=None,
               protocol="ssh", port=None, enable_secret=ENABLE, category=None) -> int:
    from app.services.vault import get_vault

    vault = get_vault()
    async with maker() as db:
        pid = None
        if profile:
            p = (await db.execute(select(CredentialProfile).where(CredentialProfile.name == "ox"))).scalar_one_or_none()
            if p is None:
                p = CredentialProfile(name="ox", username_enc=vault.encrypt("backup"),
                                      password_enc=vault.encrypt(PASSWORD),
                                      enable_secret_enc=vault.encrypt(enable_secret) if enable_secret else None,
                                      updated_by="t")
                db.add(p)
                await db.flush()
            pid = p.id
        nas = Nas(nasname=nasname, shortname="sw", secret="radius-secret", type="cisco", category_id=category)
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="cisco", model="ios", mgmt_ip=mgmt_ip, protocol=protocol,
                             port=port, credential_profile_id=pid, backup_enabled=backup, updated_by="t"))
        await db.commit()
        return nas.id


# ── module precondition ───────────────────────────────────────────────────────


async def test_enabling_needs_the_token(async_client, superadmin_token, maker, env, monkeypatch):
    await enable(maker, "device_access")
    monkeypatch.delenv("OXIDIZED_API_TOKEN")

    resp = await async_client.put("/modules/config_backup", json={"enabled": True}, headers=auth(superadmin_token))

    assert resp.status_code == 409
    assert resp.json()["detail"] == "OXIDIZED_API_TOKEN is not set"


@pytest.mark.parametrize(("state", "detail"), [
    ("missing", "Oxidized is not installed: start the stack with the netdevops profile"),
    ("unknown", "Cannot reach Docker to manage Oxidized"),
])
async def test_enabling_needs_the_container(async_client, superadmin_token, maker, env, monkeypatch, state, detail):
    await enable(maker, "device_access")
    monkeypatch.setattr(oxidized, "container_state", lambda: state)

    resp = await async_client.put("/modules/config_backup", json={"enabled": True}, headers=auth(superadmin_token))

    assert resp.status_code == 409
    assert resp.json()["detail"] == detail


async def test_enabling_with_token_and_container(async_client, superadmin_token, maker, env):
    await enable(maker, "device_access")

    resp = await async_client.put("/modules/config_backup", json={"enabled": True}, headers=auth(superadmin_token))

    assert resp.status_code == 200


# ── node source ───────────────────────────────────────────────────────────────


async def test_node_list_is_404_while_the_module_is_off(async_client, maker, env):
    await enable(maker, "device_access")

    resp = await async_client.get("/internal/oxidized/nodes", headers=HDR)

    assert resp.status_code == 404


@pytest.mark.parametrize("headers", [{}, {"X-ZR-Oxidized-Token": "wrong"}])
async def test_node_list_needs_the_token(async_client, maker, on, headers):
    resp = await async_client.get("/internal/oxidized/nodes", headers=headers)

    assert resp.status_code == 401


async def test_node_list_refuses_other_hosts(async_client, maker, on, monkeypatch):
    monkeypatch.setenv("OXIDIZED_HOST", "192.0.2.250")

    resp = await async_client.get("/internal/oxidized/nodes", headers=HDR)

    assert resp.status_code == 403


async def test_node_list_refuses_when_token_unset(async_client, maker, on, monkeypatch):
    monkeypatch.delenv("OXIDIZED_API_TOKEN")

    resp = await async_client.get("/internal/oxidized/nodes", headers={"X-ZR-Oxidized-Token": ""})

    assert resp.status_code == 401


async def test_node_list_has_only_eligible_nas_with_credentials(async_client, maker, on):
    ok = await seed(maker, nasname="192.0.2.10")
    telnet = await seed(maker, nasname="192.0.2.11", mgmt_ip="198.51.100.11", protocol="telnet", port=2323)
    await seed(maker, nasname="192.0.2.12", backup=False)
    await seed(maker, nasname="192.0.2.13", profile=False)
    await seed(maker, nasname="192.0.2.0/24")  # subnet without mgmt_ip: no address

    resp = await async_client.get("/internal/oxidized/nodes", headers=HDR)

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    nodes = {n["name"]: n for n in resp.json()}
    assert set(nodes) == {f"nas-{ok}", f"nas-{telnet}"}
    assert nodes[f"nas-{ok}"] == {
        "name": f"nas-{ok}", "ip": "192.0.2.10", "model": "ios", "input": "ssh",
        "username": "backup", "password": PASSWORD, "enable": ENABLE, "ssh_port": 22,
    }
    assert nodes[f"nas-{telnet}"]["ip"] == "198.51.100.11"
    assert nodes[f"nas-{telnet}"]["input"] == "telnet"
    assert nodes[f"nas-{telnet}"]["telnet_port"] == 2323
    assert "ssh_port" not in nodes[f"nas-{telnet}"]


async def test_an_https_node_uses_the_http_input(async_client, maker, on):
    default = await seed(maker, nasname="192.0.2.14", protocol="https")
    other = await seed(maker, nasname="192.0.2.15", protocol="https", port=8443)

    resp = await async_client.get("/internal/oxidized/nodes", headers=HDR)

    nodes = {n["name"]: (n["input"], n["https_port"]) for n in resp.json()}
    assert nodes == {f"nas-{default}": ("http", 443), f"nas-{other}": ("http", 8443)}


async def test_node_without_enable_secret_has_no_enable(async_client, maker, on):
    nas_id = await seed(maker, enable_secret=None)

    nodes = (await async_client.get("/internal/oxidized/nodes", headers=HDR)).json()

    assert "enable" not in nodes[0]
    assert nodes[0]["name"] == f"nas-{nas_id}"


async def test_each_fetch_is_audited_once_without_secrets(async_client, maker, on):
    await seed(maker, nasname="192.0.2.10")
    await seed(maker, nasname="192.0.2.11")

    await async_client.get("/internal/oxidized/nodes", headers=HDR)

    async with maker() as db:
        entries = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "credential_read")
                                    .order_by(AppAuditLog.id.desc()))).scalars().all()
    entry = entries[0]
    assert entry.admin_user == "oxidized"
    assert entry.target_user == "oxidized"
    assert json.loads(entry.new_value) == {"nas_count": 2, "purpose": "config backup node list"}
    assert PASSWORD not in f"{entry.old_value}{entry.new_value}"


# ── run events ────────────────────────────────────────────────────────────────


async def post_event(client, **form):
    return await client.post("/internal/oxidized/events", data=form, headers=HDR)


async def test_success_event_records_the_backup(async_client, maker, on):
    nas_id = await seed(maker)

    resp = await post_event(async_client, node=f"nas-{nas_id}", event="node_success", status="success")

    assert resp.status_code == 204
    async with maker() as db:
        row = await db.get(NasBackupStatus, nas_id)
    assert row.last_status == "ok"
    assert row.last_success_at is not None
    assert row.last_attempt_at == row.last_success_at
    assert row.last_error is None


async def test_fail_event_keeps_the_last_success(async_client, maker, on):
    nas_id = await seed(maker)
    await post_event(async_client, node=f"nas-{nas_id}", event="node_success", status="success")
    async with maker() as db:
        first = (await db.get(NasBackupStatus, nas_id)).last_success_at

    await post_event(async_client, node=f"nas-{nas_id}", event="node_fail", status="fail",
                     err_type="Timeout::Error", err_reason="execution expired " + PASSWORD)

    async with maker() as db:
        row = await db.get(NasBackupStatus, nas_id)
    assert row.last_status == "failed"
    assert row.last_success_at == first
    assert row.last_error.startswith("Timeout::Error: execution expired")
    assert PASSWORD not in row.last_error


async def test_unrecognized_prompt_says_the_login_worked_and_keeps_the_end(async_client, maker, on):
    nas_id = await seed(maker)
    banner = "AUTHORIZED STAFF ONLY " * 30

    await post_event(async_client, node=f"nas-{nas_id}", event="node_fail", status="no_connection",
                     err_type="Oxidized::PromptUndetect",
                     err_reason=f"{banner}{PASSWORD}\r\n Site North# not matching configured prompt (?-mix:^x$)")

    async with maker() as db:
        row = await db.get(NasBackupStatus, nas_id)
    assert row.last_error.startswith("Logged in, but the prompt was not recognized. Device text ends with: ")
    assert row.last_error.endswith("Site North#")
    assert len(row.last_error) <= 255
    assert PASSWORD not in row.last_error


async def test_unrecognized_telnet_prompt_does_not_claim_a_login(async_client, maker, on):
    nas_id = await seed(maker)

    await post_event(async_client, node=f"nas-{nas_id}", event="node_fail", status="no_connection",
                     err_type="Oxidized::PromptUndetect", err_reason="unable to detect prompt: (?-mix:^x$)")

    async with maker() as db:
        row = await db.get(NasBackupStatus, nas_id)
    assert row.last_error == "Oxidized::PromptUndetect: unable to detect prompt: (?-mix:^x$)"


async def test_post_store_records_the_commit(async_client, maker, on):
    nas_id = await seed(maker)

    await post_event(async_client, node=f"nas-{nas_id}", event="post_store", commitref="a1b2c3d4e5f6")

    async with maker() as db:
        assert (await db.get(NasBackupStatus, nas_id)).last_commit == "a1b2c3d4e5f6"


@pytest.mark.parametrize("node", ["nas-999999", "sw-1", "nas-", "nas-\u00b2", "nas-" + "9" * 40])
async def test_unknown_node_is_404(async_client, maker, on, node):
    resp = await post_event(async_client, node=node, event="node_success")

    assert resp.status_code == 404


async def test_unknown_event_is_422(async_client, maker, on):
    nas_id = await seed(maker)

    resp = await post_event(async_client, node=f"nas-{nas_id}", event="nodes_done")

    assert resp.status_code == 422


async def test_events_need_the_token(async_client, maker, on):
    nas_id = await seed(maker)

    resp = await async_client.post("/internal/oxidized/events", data={"node": f"nas-{nas_id}", "event": "node_success"})

    assert resp.status_code == 401


# ── status API ────────────────────────────────────────────────────────────────


async def test_status_flags_stale_nas(async_client, admin_token, maker, on):
    fresh = await seed(maker, nasname="192.0.2.20")
    old = await seed(maker, nasname="192.0.2.21")
    never = await seed(maker, nasname="192.0.2.22")
    await seed(maker, nasname="192.0.2.23", backup=False)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    async with maker() as db:
        db.add(NasBackupStatus(nas_id=fresh, last_status="ok", last_success_at=now - datetime.timedelta(hours=2),
                               last_attempt_at=now - datetime.timedelta(hours=2)))
        db.add(NasBackupStatus(nas_id=old, last_status="failed", last_success_at=now - datetime.timedelta(hours=25),
                               last_attempt_at=now, last_error="Timeout::Error"))
        await db.commit()

    resp = await async_client.get("/config-backup/status", headers=auth(admin_token))

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    assert body["stale_count"] == 2
    assert body["stale_after_hours"] == 24
    assert body["service"] == "running"
    items = {i["nas_id"]: i for i in body["items"]}
    assert items[fresh]["stale"] is False
    assert items[fresh]["last_status"] == "ok"
    assert items[old]["stale"] is True
    assert items[old]["last_error"] == "Timeout::Error"
    assert items[never]["stale"] is True
    assert items[never]["last_success_at"] is None
    assert items[never]["has_credentials"] is True

    only_stale = (await async_client.get("/config-backup/status?stale=true", headers=auth(admin_token))).json()
    assert {i["nas_id"] for i in only_stale["items"]} == {old, never}
    assert only_stale["total"] == 2


async def test_status_is_404_while_module_off(async_client, admin_token, maker, env):
    await enable(maker, "device_access")

    resp = await async_client.get("/config-backup/status", headers=auth(admin_token))

    assert resp.status_code == 404


@pytest.mark.parametrize("token", ["helpdesk_token", "readonly_token"])
async def test_status_roles(async_client, maker, on, request, token):
    resp = await async_client.get("/config-backup/status", headers=auth(request.getfixturevalue(token)))

    assert resp.status_code == 403


async def test_simultaneous_events_for_a_new_nas_both_apply(async_client, maker, on, monkeypatch):
    """Oxidized fires node_success and post_store at once: the second insert
    of the status row must not fail (seen on MariaDB: duplicate key, 500)."""
    from sqlalchemy.ext.asyncio import AsyncSession as _Session

    nas_id = await seed(maker)
    await post_event(async_client, node=f"nas-{nas_id}", event="node_success")
    real_get = _Session.get
    seen = {"n": 0}

    async def stale_get(self, entity, ident, **kw):
        # Pretend the row did not exist yet, as the concurrent request saw it.
        if entity is NasBackupStatus and seen["n"] == 0:
            seen["n"] += 1
            return None
        return await real_get(self, entity, ident, **kw)

    monkeypatch.setattr(_Session, "get", stale_get)
    resp = await post_event(async_client, node=f"nas-{nas_id}", event="post_store", commitref="c0ffee")

    assert resp.status_code == 204
    monkeypatch.setattr(_Session, "get", real_get)
    async with maker() as db:
        row = await db.get(NasBackupStatus, nas_id)
    assert row.last_commit == "c0ffee"
    assert row.last_status == "ok"


# ── search ────────────────────────────────────────────────────────────────────


@pytest.fixture
async def searchable(maker, on):
    async with maker() as db:
        cat = NasCategory(name="OX_TOWERS")
        prof = CredentialProfile(name="ox-login", username_enc="u", password_enc="p", updated_by="t")
        db.add_all([cat, prof])
        await db.flush()
        a = Nas(nasname="192.0.2.21", shortname="SW_north", secret="hidden-radius-key", type="cisco", category_id=cat.id)
        b = Nas(nasname="192.0.2.22", shortname="SWxsouth", secret="s2", type="moxa")
        off = Nas(nasname="192.0.2.23", shortname="SW_off", secret="s3", type="cisco")
        db.add_all([a, b, off])
        await db.flush()
        db.add_all([
            NasManagement(nas_id=a.id, vendor="cisco", model="ios", protocol="ssh", mgmt_ip="198.51.100.9",
                          backup_enabled=True, credential_profile_id=prof.id, updated_by="t"),
            NasManagement(nas_id=b.id, vendor="moxa", model="moxa", protocol="telnet",
                          backup_enabled=True, updated_by="t"),
            NasManagement(nas_id=off.id, vendor="cisco", model="ios", protocol="ssh",
                          backup_enabled=False, updated_by="t"),
            NasBackupStatus(nas_id=a.id, last_status="ok", last_commit="abc1234" + "0" * 33,
                            last_success_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)),
            NasBackupStatus(nas_id=b.id, last_status="failed", last_error="Connection refused"),
        ])
        await db.commit()


async def found(client, token, q, **params):
    resp = await client.get("/config-backup/status", params={"q": q, **params}, headers=auth(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == len(body["items"])
    return {i["shortname"] for i in body["items"]}


async def test_status_search_matches_any_field(async_client, admin_token, searchable):
    for q in ("NORTH", "2.21", "ox_tow", "cisco", "ios", "198.51", "ssh", "ox-login", "abc1234", "ok"):
        assert await found(async_client, admin_token, q) == {"SW_north"}, q
    for q in ("south", "moxa", "telnet", "23", "refused", "failed"):
        assert await found(async_client, admin_token, q) == {"SWxsouth"}, q
    assert await found(async_client, admin_token, "SW_") == {"SW_north"}  # _ is not a wildcard; backup off stays out
    assert await found(async_client, admin_token, "hidden-radius-key") == set()
    for q in ("c12", "bc1234"):  # a commit matches by its start, from 4 characters
        assert await found(async_client, admin_token, q) == set(), q
    assert await found(async_client, admin_token, "  ") == {"SW_north", "SWxsouth"}
    assert await found(async_client, admin_token, "SW", stale=True) == {"SWxsouth"}


async def test_status_search_of_an_auditor_only_uses_what_the_page_shows(async_client, auditor_token, searchable):
    for q in ("north", "2.21", "ox_tow", "abc1234"):
        assert await found(async_client, auditor_token, q) == {"SW_north"}, q
    for q in ("198.51", "ox-login", "telnet"):  # management data is not for auditors
        assert await found(async_client, auditor_token, q) == set(), q
