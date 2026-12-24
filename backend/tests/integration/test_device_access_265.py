"""Device access module (#265): credential profiles, NAS management data, bulk."""

from __future__ import annotations

import json
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.limiter import limiter
from app.models.models import (
    AppAuditLog,
    CredentialProfile,
    Module,
    Nas,
    NasCategory,
    NasManagement,
)

PASSWORD = "Sup3r-Secret-Pass-9f2c"
ENABLE = "Enabl3-Secret-77ab"
NEW_PASSWORD = "Rotated-Pass-0000-xyz"


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def assert_no_secret(resp) -> None:
    for secret in (PASSWORD, ENABLE, NEW_PASSWORD):
        assert secret not in resp.text


@pytest.fixture(autouse=True)
def fresh_rate_limits():
    limiter.reset()  # the bulk endpoints take 10 requests per minute


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(NasManagement))
            await db.execute(delete(CredentialProfile))
            await db.execute(delete(Module))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(NasCategory).where(NasCategory.name.like("DA_%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
def vault_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("ZR_VAULT_KEY", key)
    return key


@pytest.fixture
async def enabled(maker, vault_key):
    async with maker() as db:
        db.add(Module(key="device_access", enabled=True, updated_by="t"))
        await db.commit()


async def make_category(maker) -> int:
    async with maker() as db:
        cat = NasCategory(name=f"DA_{uuid.uuid4().hex[:6]}", criticality="standard")
        db.add(cat)
        await db.commit()
        return cat.id


async def make_nas(maker, nasname: str, category_id: int | None = None) -> int:
    async with maker() as db:
        nas = Nas(nasname=nasname, shortname="sw", secret="radius-secret", type="cisco",
                  category_id=category_id)
        db.add(nas)
        await db.commit()
        return nas.id


async def create_profile(client, token, name="core", **extra):
    body = {"name": name, "username": "netops", "password": PASSWORD, **extra}
    return await client.post("/device-access/credential-profiles", json=body, headers=auth(token))


async def last_audit(maker, table: str) -> AppAuditLog:
    async with maker() as db:
        return (
            await db.execute(
                select(AppAuditLog).where(AppAuditLog.table_affected == table)
                .order_by(AppAuditLog.id.desc())
            )
        ).scalars().first()


# ── module gating ─────────────────────────────────────────────────────────────


async def test_routes_are_404_while_the_module_is_disabled(async_client, superadmin_token, maker, vault_key):
    resp = await async_client.get("/device-access/credential-profiles", headers=auth(superadmin_token))

    assert resp.status_code == 404


async def test_routes_are_503_when_enabled_without_a_key(async_client, superadmin_token, maker, monkeypatch):
    async with maker() as db:
        db.add(Module(key="device_access", enabled=True, updated_by="t"))
        await db.commit()
    monkeypatch.delenv("ZR_VAULT_KEY", raising=False)

    resp = await async_client.get("/device-access/nas", headers=auth(superadmin_token))

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Vault key not configured: ZR_VAULT_KEY is not set"


async def test_enabling_the_module_without_a_key_is_refused(async_client, superadmin_token, maker, monkeypatch):
    monkeypatch.delenv("ZR_VAULT_KEY", raising=False)

    resp = await async_client.put("/modules/device_access", json={"enabled": True}, headers=auth(superadmin_token))

    assert resp.status_code == 409
    assert "ZR_VAULT_KEY" in resp.json()["detail"]
    async with maker() as db:
        assert await db.get(Module, "device_access") is None


async def test_enabling_with_a_key_works(async_client, superadmin_token, maker, vault_key):
    resp = await async_client.put("/modules/device_access", json={"enabled": True}, headers=auth(superadmin_token))

    assert resp.status_code == 200
    assert resp.json()["enabled"] is True


@pytest.fixture
def oxidized_ready(monkeypatch):
    """Meet config_backup's own precondition (#266)."""
    from app.services import oxidized

    from app.services import ansible_engine

    monkeypatch.setenv("OXIDIZED_API_TOKEN", "test-token")
    monkeypatch.setattr(oxidized, "container_state", lambda: "running")
    # credential_rotation owns the automation engine (#274).
    monkeypatch.setenv("ANSIBLE_API_TOKEN", "test-token")
    monkeypatch.setattr(ansible_engine, "container_state", lambda: "running")


@pytest.mark.parametrize("dependent", ["config_backup", "credential_rotation"])
async def test_dependent_modules_need_device_access(async_client, superadmin_token, maker, vault_key, oxidized_ready, dependent):
    refused = await async_client.put(f"/modules/{dependent}", json={"enabled": True}, headers=auth(superadmin_token))
    await async_client.put("/modules/device_access", json={"enabled": True}, headers=auth(superadmin_token))
    allowed = await async_client.put(f"/modules/{dependent}", json={"enabled": True}, headers=auth(superadmin_token))

    assert refused.status_code == 409
    assert refused.json()["detail"] == "Enable Device access first"
    assert allowed.status_code == 200


async def test_device_access_cannot_be_disabled_while_a_dependent_is_on(async_client, superadmin_token, maker, vault_key, oxidized_ready):
    await async_client.put("/modules/device_access", json={"enabled": True}, headers=auth(superadmin_token))
    await async_client.put("/modules/config_backup", json={"enabled": True}, headers=auth(superadmin_token))

    resp = await async_client.put("/modules/device_access", json={"enabled": False}, headers=auth(superadmin_token))

    assert resp.status_code == 409
    assert resp.json()["detail"] == "Disable Config backup first"


async def test_disabling_a_module_never_needs_the_key(async_client, superadmin_token, maker, enabled, monkeypatch):
    monkeypatch.delenv("ZR_VAULT_KEY", raising=False)

    resp = await async_client.put("/modules/device_access", json={"enabled": False}, headers=auth(superadmin_token))

    assert resp.status_code == 200


# ── credential profiles ───────────────────────────────────────────────────────


async def test_create_profile_never_returns_secrets(async_client, superadmin_token, maker, enabled):
    resp = await create_profile(async_client, superadmin_token, enable_secret=ENABLE, description="core switches")

    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "core"
    assert body["username"] == "netops"
    assert body["has_password"] is True
    assert body["has_enable_secret"] is True
    assert body["nas_count"] == 0
    assert "password" not in body and "enable_secret" not in body
    assert_no_secret(resp)
    listed = await async_client.get("/device-access/credential-profiles", headers=auth(superadmin_token))
    assert listed.status_code == 200
    assert [p["name"] for p in listed.json()] == ["core"]
    assert_no_secret(listed)


async def test_stored_credentials_are_not_clear_text(async_client, superadmin_token, maker, enabled):
    await create_profile(async_client, superadmin_token, enable_secret=ENABLE)

    async with maker() as db:
        rows = (await db.execute(text("SELECT * FROM credential_profiles"))).mappings().all()
    dump = json.dumps([dict(r) for r in rows], default=str)
    assert PASSWORD not in dump
    assert ENABLE not in dump
    assert "netops" not in dump


async def test_profile_create_is_audited_without_secrets(async_client, superadmin_token, maker, enabled):
    await create_profile(async_client, superadmin_token, enable_secret=ENABLE)

    entry = await last_audit(maker, "credential_profiles")
    assert entry.action == "credential_profile_create"
    assert entry.target_user == "core"
    assert entry.admin_user == "test_superadmin"
    stored = f"{entry.old_value} {entry.new_value}"
    assert PASSWORD not in stored and ENABLE not in stored
    assert json.loads(entry.new_value)["fields"] == ["username", "password", "enable_secret"]


async def test_admin_can_list_but_not_write_profiles(async_client, admin_token, superadmin_token, maker, enabled):
    created = await create_profile(async_client, superadmin_token)
    pid = created.json()["id"]

    assert (await async_client.get("/device-access/credential-profiles", headers=auth(admin_token))).status_code == 200
    assert (await create_profile(async_client, admin_token, name="x")).status_code == 403
    assert (await async_client.put(f"/device-access/credential-profiles/{pid}", json={"name": "y"},
                                   headers=auth(admin_token))).status_code == 403
    assert (await async_client.delete(f"/device-access/credential-profiles/{pid}",
                                      headers=auth(admin_token))).status_code == 403


@pytest.mark.parametrize("token", ["helpdesk_token", "auditor_token", "readonly_token"])
async def test_other_roles_cannot_read(async_client, maker, enabled, request, token):
    resp = await async_client.get("/device-access/credential-profiles", headers=auth(request.getfixturevalue(token)))

    assert resp.status_code == 403


async def test_duplicate_profile_name_is_409(async_client, superadmin_token, maker, enabled):
    await create_profile(async_client, superadmin_token)

    resp = await create_profile(async_client, superadmin_token)

    assert resp.status_code == 409


async def test_update_without_password_keeps_it_and_empty_enable_clears(async_client, superadmin_token, maker, enabled):
    from app.services.device_access import reveal_credentials

    pid = (await create_profile(async_client, superadmin_token, enable_secret=ENABLE)).json()["id"]
    nas_id = await make_nas(maker, "192.0.2.50")
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "credential_profile_id": pid, "backup_enabled": True},
                           headers=auth(superadmin_token))

    resp = await async_client.put(f"/device-access/credential-profiles/{pid}",
                                  json={"description": "edited", "enable_secret": ""},
                                  headers=auth(superadmin_token))

    assert resp.status_code == 200
    assert resp.json()["has_password"] is True
    assert resp.json()["has_enable_secret"] is False
    assert resp.json()["nas_count"] == 1
    entry = await last_audit(maker, "credential_profiles")
    assert entry.action == "credential_profile_update"
    assert json.loads(entry.new_value)["fields"] == ["description", "enable_secret"]
    async with maker() as db:
        creds = await reveal_credentials(db, nas_id, actor="test", purpose="unit test")
    assert creds.password == PASSWORD
    assert creds.enable_secret is None


async def test_update_password_changes_it(async_client, superadmin_token, maker, enabled):
    from app.services.device_access import reveal_credentials

    pid = (await create_profile(async_client, superadmin_token)).json()["id"]
    nas_id = await make_nas(maker, "192.0.2.51")
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "credential_profile_id": pid, "backup_enabled": False},
                           headers=auth(superadmin_token))

    resp = await async_client.put(f"/device-access/credential-profiles/{pid}", json={"password": NEW_PASSWORD},
                                  headers=auth(superadmin_token))

    assert_no_secret(resp)
    async with maker() as db:
        assert (await reveal_credentials(db, nas_id, actor="t", purpose="p")).password == NEW_PASSWORD


async def test_profile_in_use_cannot_be_deleted(async_client, superadmin_token, maker, enabled):
    pid = (await create_profile(async_client, superadmin_token)).json()["id"]
    nas_id = await make_nas(maker, "192.0.2.52")
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "credential_profile_id": pid, "backup_enabled": False},
                           headers=auth(superadmin_token))

    in_use = await async_client.delete(f"/device-access/credential-profiles/{pid}", headers=auth(superadmin_token))
    await async_client.delete(f"/device-access/nas/{nas_id}", headers=auth(superadmin_token))
    freed = await async_client.delete(f"/device-access/credential-profiles/{pid}", headers=auth(superadmin_token))

    assert in_use.status_code == 409
    assert freed.status_code == 204
    assert (await last_audit(maker, "credential_profiles")).action == "credential_profile_delete"


# ── service reads ─────────────────────────────────────────────────────────────


async def test_service_read_is_audited(async_client, superadmin_token, maker, enabled):
    from app.services.device_access import reveal_credentials

    pid = (await create_profile(async_client, superadmin_token, enable_secret=ENABLE)).json()["id"]
    nas_id = await make_nas(maker, "192.0.2.53")
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "credential_profile_id": pid, "backup_enabled": True},
                           headers=auth(superadmin_token))

    async with maker() as db:
        creds = await reveal_credentials(db, nas_id, actor="oxidized", purpose="config backup")

    assert (creds.username, creds.password, creds.enable_secret) == ("netops", PASSWORD, ENABLE)
    entry = await last_audit(maker, "credential_profiles")
    assert entry.action == "credential_read"
    assert entry.admin_user == "oxidized"
    assert entry.target_user == "192.0.2.53"
    assert json.loads(entry.new_value) == {"profile": "core", "purpose": "config backup"}


async def test_service_read_of_unmanaged_nas_fails(maker, enabled):
    from app.services.device_access import NoCredentials, reveal_credentials

    nas_id = await make_nas(maker, "192.0.2.54")

    async with maker() as db:
        with pytest.raises(NoCredentials):
            await reveal_credentials(db, nas_id, actor="t", purpose="p")


# ── NAS management data ───────────────────────────────────────────────────────


async def test_nas_list_includes_unmanaged_nas(async_client, admin_token, maker, enabled):
    cat = await make_category(maker)
    nas_id = await make_nas(maker, "192.0.2.60", category_id=cat)

    resp = await async_client.get(f"/device-access/nas?category_id={cat}", headers=auth(admin_token))

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["nas_id"] == nas_id
    assert item["managed"] is False
    assert item["vendor"] is None
    assert item["effective_mgmt_ip"] == "192.0.2.60"


async def test_put_management_data_with_defaults(async_client, admin_token, superadmin_token, maker, enabled):
    pid = (await create_profile(async_client, superadmin_token)).json()["id"]
    nas_id = await make_nas(maker, "192.0.2.61/32")

    resp = await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                                  "protocol": "telnet", "credential_profile_id": pid, "backup_enabled": True},
                                  headers=auth(admin_token))

    assert resp.status_code == 200
    item = resp.json()
    assert item["managed"] is True
    assert item["mgmt_ip"] is None
    assert item["effective_mgmt_ip"] == "192.0.2.61"
    assert item["port"] is None
    assert item["effective_port"] == 23
    assert item["credential_profile_name"] == "core"
    assert item["updated_by"] == "test_admin"
    entry = await last_audit(maker, "nas_management")
    assert entry.action == "nas_management_update"
    assert entry.target_user == "192.0.2.61/32"


async def test_put_with_explicit_ip_and_port(async_client, admin_token, maker, enabled):
    nas_id = await make_nas(maker, "192.0.2.62")

    resp = await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "mikrotik", "model": "routeros",
                                  "mgmt_ip": "198.51.100.7", "protocol": "ssh", "port": 2222,
                                  "backup_enabled": False}, headers=auth(admin_token))

    assert resp.status_code == 200
    assert resp.json()["effective_mgmt_ip"] == "198.51.100.7"
    assert resp.json()["effective_port"] == 2222


@pytest.mark.parametrize("bad", [{"protocol": "http"}, {"mgmt_ip": "not-an-ip"}, {"port": 70000}, {"vendor": ""}])
async def test_put_validates_fields(async_client, admin_token, maker, enabled, bad):
    nas_id = await make_nas(maker, "192.0.2.63")
    body = {"vendor": "cisco", "model": "ios", "protocol": "ssh", "backup_enabled": False, **bad}

    resp = await async_client.put(f"/device-access/nas/{nas_id}", json=body, headers=auth(admin_token))

    assert resp.status_code == 422


HTTPS_ERROR = "https is only supported by the models: cambiumepmp"


async def test_https_is_accepted_only_for_the_models_that_support_it(async_client, admin_token, maker, enabled):
    nas_id = await make_nas(maker, "192.0.2.63")
    body = {"vendor": "cambium", "model": "cambiumepmp", "protocol": "https", "backup_enabled": False}

    ok = await async_client.put(f"/device-access/nas/{nas_id}", json=body, headers=auth(admin_token))
    refused = await async_client.put(f"/device-access/nas/{nas_id}", json={**body, "model": "ios"},
                                     headers=auth(admin_token))
    found = await async_client.get("/device-access/nas", params={"q": "443"}, headers=auth(admin_token))

    assert ok.status_code == 200, ok.text
    assert (ok.json()["protocol"], ok.json()["effective_port"]) == ("https", 443)
    assert refused.status_code == 422
    assert HTTPS_ERROR in refused.text
    assert found.json()["total"] == 1


@pytest.mark.parametrize("change", [{"protocol": "https"}, {"model": "ios"}])
async def test_bulk_never_leaves_https_on_another_model(async_client, admin_token, maker, enabled, change):
    epmp, other = await make_nas(maker, "192.0.2.64"), await make_nas(maker, "192.0.2.65")
    for nas_id, model, protocol in ((epmp, "cambiumepmp", "https"), (other, "routeros", "ssh")):
        await async_client.put(f"/device-access/nas/{nas_id}", headers=auth(admin_token), json={
            "vendor": "x", "model": model, "protocol": protocol, "backup_enabled": False})

    resp = await async_client.post("/device-access/nas/bulk", json={"nas_ids": [epmp, other], **change},
                                   headers=auth(admin_token))

    assert resp.status_code == 422
    assert HTTPS_ERROR in resp.json()["detail"]
    async with maker() as db:
        assert [(m.model, m.protocol) for m in (await db.get(NasManagement, epmp), await db.get(NasManagement, other))
                ] == [("cambiumepmp", "https"), ("routeros", "ssh")]


async def test_bulk_and_csv_accept_https(async_client, admin_token, maker, enabled):
    a, b = await make_nas(maker, "192.0.2.66"), await make_nas(maker, "192.0.2.67")

    bulk = await async_client.post("/device-access/nas/bulk", headers=auth(admin_token), json={
        "nas_ids": [a], "vendor": "cambium", "model": "cambiumepmp", "protocol": "https"})
    sheet = await post_csv(async_client, admin_token, "nasname;vendor;model;mgmt_ip;protocol;port;credential_profile;"
                           "backup_enabled\n192.0.2.67;cambium;cambiumepmp;;https;;;no\n192.0.2.66;cisco;ios;;https;;;no\n")

    assert bulk.status_code == 200, bulk.text
    assert (sheet.json()["created"], sheet.json()["updated"]) == (1, 0)
    assert [(e["row"], HTTPS_ERROR in e["error"]) for e in sheet.json()["errors"]] == [(2, True)]
    async with maker() as db:
        assert {(await db.get(NasManagement, i)).protocol for i in (a, b)} == {"https"}


async def test_put_unknown_nas_or_profile(async_client, admin_token, maker, enabled):
    nas_id = await make_nas(maker, "192.0.2.64")
    body = {"vendor": "cisco", "model": "ios", "protocol": "ssh", "backup_enabled": False}

    unknown_nas = await async_client.put("/device-access/nas/999999", json=body, headers=auth(admin_token))
    unknown_profile = await async_client.put(f"/device-access/nas/{nas_id}",
                                             json={**body, "credential_profile_id": 999999},
                                             headers=auth(admin_token))

    assert unknown_nas.status_code == 404
    assert unknown_profile.status_code == 422


UNSUPPORTED = "Not supported by Automation and Credential rotation (supported: ios, nxos, aoscx, routeros, moxa)"


@pytest.mark.parametrize("model,stored,supported", [
    ("ios", "ios", True), (" Moxa ", "moxa", True), ("EDS", "eds", False), ("aosw", "aosw", False)])
async def test_put_normalizes_the_model_and_says_if_automation_supports_it(
        async_client, admin_token, maker, enabled, model, stored, supported):
    nas_id = await make_nas(maker, "192.0.2.68")

    resp = await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "x", "model": model},
                                  headers=auth(admin_token))

    assert resp.status_code == 200
    assert (resp.json()["model"], resp.json()["automation_supported"]) == (stored, supported)


async def test_put_rejects_a_blank_model(async_client, admin_token, maker, enabled):
    nas_id = await make_nas(maker, "192.0.2.68")

    resp = await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "x", "model": "  "},
                                  headers=auth(admin_token))

    assert resp.status_code == 422


async def test_list_flags_existing_models_without_changing_them(async_client, admin_token, maker, enabled):
    cat = await make_category(maker)
    ids = {m: await make_nas(maker, ip, category_id=cat) for m, ip in (
        ("EDS", "192.0.2.60"), ("Moxa", "192.0.2.61"), (None, "192.0.2.62"))}
    async with maker() as db:
        for model in ("EDS", "Moxa"):
            db.add(NasManagement(nas_id=ids[model], vendor="moxa", model=model, protocol="ssh", updated_by="t"))
        await db.commit()

    body = (await async_client.get(f"/device-access/nas?category_id={cat}", headers=auth(admin_token))).json()

    assert body["automation_platforms"] == ["ios", "nxos", "aoscx", "routeros", "moxa"]
    assert [(i["model"], i["automation_supported"]) for i in body["items"]] == [
        ("EDS", False), ("Moxa", True), (None, None)]


async def test_delete_management_keeps_the_nas(async_client, admin_token, maker, enabled):
    nas_id = await make_nas(maker, "192.0.2.65")
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "backup_enabled": False}, headers=auth(admin_token))

    resp = await async_client.delete(f"/device-access/nas/{nas_id}", headers=auth(admin_token))

    assert resp.status_code == 204
    async with maker() as db:
        assert await db.get(NasManagement, nas_id) is None
        assert await db.get(Nas, nas_id) is not None


async def test_deleting_a_nas_removes_its_management_data(async_client, admin_token, superadmin_token, maker, enabled):
    nas_id = await make_nas(maker, "192.0.2.66")
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "backup_enabled": False}, headers=auth(admin_token))

    resp = await async_client.delete(f"/nas/{nas_id}", headers=auth(superadmin_token))

    assert resp.status_code in (200, 204)
    async with maker() as db:
        assert await db.get(NasManagement, nas_id) is None


async def test_nas_api_is_unchanged_by_management_data(async_client, admin_token, maker, enabled):
    nas_id = await make_nas(maker, "192.0.2.67")
    before = (await async_client.get(f"/nas/{nas_id}", headers=auth(admin_token))).json()
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "backup_enabled": False}, headers=auth(admin_token))

    after = (await async_client.get(f"/nas/{nas_id}", headers=auth(admin_token))).json()

    assert after == before


async def seed_search(maker) -> tuple[int, dict[str, int]]:
    """Four NAS of one category, one of them unmanaged, plus one of another category."""
    from app.services.vault import get_vault

    cat, other = await make_category(maker), await make_category(maker)
    vault = get_vault()
    async with maker() as db:
        # Straight to the database: the create endpoint is rate limited.
        profile = CredentialProfile(name="Core_Switches", username_enc=vault.encrypt("netops"),
                                    password_enc=vault.encrypt(PASSWORD), updated_by="t")
        db.add(profile)
        # A fixed name: the random one could match a searched number.
        (await db.get(NasCategory, cat)).name = "DA-Zone"
        await db.commit()
        pid = profile.id
    rows = {
        "Tower-North": ("192.0.2.140", cat, dict(vendor="moxa", model="moxa", mgmt_ip="198.51.100.7", port=2222,
                                                 credential_profile_id=pid, backup_enabled=True)),
        "tower-south": ("192.0.2.141", cat, dict(vendor="mikrotik", model="routeros", protocol="telnet")),
        "edge%1": ("192.0.2.142", cat, dict(vendor="cisco", model="ios")),
        "bare": ("192.0.2.143", cat, None),
        "Tower-Other": ("192.0.2.144", other, dict(vendor="moxa", model="moxa")),
    }
    ids = {}
    async with maker() as db:
        for name, (ip, category_id, mgmt) in rows.items():
            nas = Nas(nasname=ip, shortname=name, secret="radius-secret", type="cisco", category_id=category_id)
            db.add(nas)
            await db.flush()
            ids[name] = nas.id
            if mgmt is not None:
                db.add(NasManagement(nas_id=nas.id, updated_by="t",
                                     **{"protocol": "ssh", "backup_enabled": False, **mgmt}))
        await db.commit()
    return cat, ids


@pytest.mark.parametrize("q,expected", [
    ("tower", {"Tower-North", "tower-south"}),  # name, any case
    ("192.0.2.14", {"Tower-North", "tower-south", "edge%1", "bare"}),  # NAS address
    ("198.51", {"Tower-North"}),  # management IP
    ("da-zone", {"Tower-North", "tower-south", "edge%1", "bare"}),  # category
    ("MIKRO", {"tower-south"}),  # vendor
    ("router", {"tower-south"}),  # model
    ("telnet", {"tower-south"}),  # protocol
    ("2222", {"Tower-North"}),  # stored port
    ("23", {"tower-south"}),  # default port, as the table shows it
    ("core_sw", {"Tower-North"}),  # credential profile
    ("yes", {"Tower-North"}),  # backup flag
    ("no", {"Tower-North", "tower-south", "edge%1"}),  # backup flag, and "North"
    ("%", {"edge%1"}),  # wildcards are literal
    ("_", {"Tower-North"}),
    ("  tower  ", {"Tower-North", "tower-south"}),
    ("   ", {"Tower-North", "tower-south", "edge%1", "bare"}),
    ("nothing-like-this", set()),
    ("netops", set()), (PASSWORD, set()), ("radius-secret", set()),  # never a credential
])
async def test_search_matches_any_column_within_the_category(
        async_client, admin_token, maker, enabled, q, expected):
    cat, _ = await seed_search(maker)

    resp = await async_client.get("/device-access/nas", params={"q": q, "category_id": cat}, headers=auth(admin_token))

    assert resp.status_code == 200
    assert {i["shortname"] for i in resp.json()["items"]} == expected
    assert resp.json()["total"] == len(expected)


async def test_search_covers_every_page_and_reports_the_filtered_total(
        async_client, admin_token, maker, enabled):
    await seed_search(maker)

    pages = [(await async_client.get("/device-access/nas", params={"q": "tower", "skip": s, "limit": 2},
                                     headers=auth(admin_token))).json() for s in (0, 2)]

    assert [p["total"] for p in pages] == [3, 3]
    assert [i["shortname"] for p in pages for i in p["items"]] == ["Tower-North", "tower-south", "Tower-Other"]


async def test_search_text_is_limited(async_client, admin_token, maker, enabled):
    resp = await async_client.get("/device-access/nas", params={"q": "x" * 129}, headers=auth(admin_token))

    assert resp.status_code == 422


# ── bulk ──────────────────────────────────────────────────────────────────────


async def test_bulk_by_category(async_client, admin_token, superadmin_token, maker, enabled):
    pid = (await create_profile(async_client, superadmin_token)).json()["id"]
    cat = await make_category(maker)
    a = await make_nas(maker, "192.0.2.70", category_id=cat)
    b = await make_nas(maker, "192.0.2.71", category_id=cat)
    other = await make_nas(maker, "192.0.2.72")
    await async_client.put(f"/device-access/nas/{a}", json={"vendor": "aruba", "model": "aoscx",
                           "protocol": "ssh", "port": 2200, "backup_enabled": False}, headers=auth(admin_token))

    resp = await async_client.post("/device-access/nas/bulk", json={"category_id": cat, "vendor": "cisco",
                                   "model": "ios", "credential_profile_id": pid, "backup_enabled": True},
                                   headers=auth(admin_token))

    assert resp.status_code == 200
    assert resp.json() == {"created": 1, "updated": 1, "warnings": []}
    async with maker() as db:
        ma, mb = await db.get(NasManagement, a), await db.get(NasManagement, b)
        assert (ma.vendor, ma.port, ma.credential_profile_id, ma.backup_enabled) == ("cisco", 2200, pid, True)
        assert (mb.vendor, mb.protocol, mb.backup_enabled) == ("cisco", "ssh", True)
        assert await db.get(NasManagement, other) is None


async def test_bulk_by_category_warns_about_an_unsupported_model_and_still_applies(
        async_client, admin_token, maker, enabled):
    cat = await make_category(maker)
    nas_id = await make_nas(maker, "192.0.2.70", category_id=cat)

    resp = await async_client.post("/device-access/nas/bulk", json={"category_id": cat, "vendor": "moxa",
                                   "model": "EDS"}, headers=auth(admin_token))

    assert resp.status_code == 200
    assert resp.json() == {"created": 1, "updated": 0, "warnings": [f"eds: {UNSUPPORTED}"]}
    async with maker() as db:
        assert (await db.get(NasManagement, nas_id)).model == "eds"


async def test_bulk_by_category_needs_vendor_and_model_for_new_rows(async_client, admin_token, maker, enabled):
    cat = await make_category(maker)
    await make_nas(maker, "192.0.2.73", category_id=cat)

    resp = await async_client.post("/device-access/nas/bulk", json={"category_id": cat, "backup_enabled": True},
                                   headers=auth(admin_token))

    assert resp.status_code == 422


CSV = (
    "nasname;vendor;model;mgmt_ip;protocol;port;credential_profile;backup_enabled\n"
    "192.0.2.80;cisco;ios;;ssh;;core;yes\n"
    "192.0.2.81;mikrotik;routeros;198.51.100.9;ssh;2222;;no\n"
    "192.0.2.99;cisco;ios;;ssh;;core;yes\n"
    "192.0.2.80;cisco;ios;;ssh;;nope;yes\n"
    "192.0.2.82;cisco;ios;;ftp;;core;yes\n"
    "192.0.2.83;cisco;ios;;ssh;;nope;yes\n"
)


async def post_csv(client, token, content: str, dry_run: bool = False):
    return await client.post(f"/device-access/nas/bulk/csv?dry_run={str(dry_run).lower()}",
                             files={"file": ("m.csv", content.encode(), "text/csv")}, headers=auth(token))


async def test_bulk_csv_dry_run_changes_nothing(async_client, admin_token, superadmin_token, maker, enabled):
    await create_profile(async_client, superadmin_token)
    for ip in ("192.0.2.80", "192.0.2.81", "192.0.2.82", "192.0.2.83"):
        await make_nas(maker, ip)

    resp = await post_csv(async_client, admin_token, CSV, dry_run=True)

    assert resp.status_code == 200
    body = resp.json()
    assert body["dry_run"] is True
    assert (body["created"], body["updated"]) == (2, 0)
    assert [(e["row"], e["error"]) for e in body["errors"]] == [
        (3, "NAS not found"),
        (4, "duplicate nasname in file"),
        (5, "protocol must be ssh, telnet or https"),
        (6, "Unknown credential profile: nope"),
    ]
    async with maker() as db:
        assert (await db.execute(select(NasManagement))).scalars().all() == []


async def test_bulk_csv_applies_valid_rows(async_client, admin_token, superadmin_token, maker, enabled):
    pid = (await create_profile(async_client, superadmin_token)).json()["id"]
    ids = {ip: await make_nas(maker, ip) for ip in ("192.0.2.80", "192.0.2.81", "192.0.2.82", "192.0.2.83")}

    resp = await post_csv(async_client, admin_token, CSV)

    assert resp.status_code == 200
    assert (resp.json()["created"], resp.json()["updated"]) == (2, 0)
    async with maker() as db:
        m80 = await db.get(NasManagement, ids["192.0.2.80"])
        m81 = await db.get(NasManagement, ids["192.0.2.81"])
        assert (m80.credential_profile_id, m80.backup_enabled) == (pid, True)
        assert (m81.mgmt_ip, m81.port, m81.credential_profile_id) == ("198.51.100.9", 2222, None)
        assert await db.get(NasManagement, ids["192.0.2.82"]) is None
        assert await db.get(NasManagement, ids["192.0.2.83"]) is None
    entry = await last_audit(maker, "nas_management")
    assert entry.action == "nas_management_bulk_csv"


@pytest.mark.parametrize("dry_run", [True, False])
async def test_bulk_csv_warns_per_row_about_unsupported_models(async_client, admin_token, maker, enabled, dry_run):
    ids = [await make_nas(maker, ip) for ip in ("192.0.2.80", "192.0.2.81")]
    content = ("nasname;vendor;model;mgmt_ip;protocol;port;credential_profile;backup_enabled\n"
               "192.0.2.80;moxa;MOXA;;ssh;;;no\n192.0.2.81;moxa;EDS;;ssh;;;no\n")

    body = (await post_csv(async_client, admin_token, content, dry_run=dry_run)).json()

    assert (body["created"], body["errors"]) == (2, [])
    assert body["warnings"] == [{"row": 2, "nasname": "192.0.2.81", "warning": f"eds: {UNSUPPORTED}"}]
    if not dry_run:
        async with maker() as db:
            assert [(await db.get(NasManagement, i)).model for i in ids] == ["moxa", "eds"]


async def test_bulk_csv_missing_header_is_422(async_client, admin_token, maker, enabled):
    resp = await post_csv(async_client, admin_token, "nasname,vendor\n192.0.2.80,cisco\n")

    assert resp.status_code == 422
    assert "model" in resp.json()["detail"]


async def test_bulk_template(async_client, admin_token, maker, enabled):
    resp = await async_client.get("/device-access/nas/bulk/template", headers=auth(admin_token))

    assert resp.status_code == 200
    assert resp.text.splitlines()[0] == "nasname,vendor,model,mgmt_ip,protocol,port,credential_profile,backup_enabled"


@pytest.mark.parametrize("field", ["password", "enable_secret", "username"])
async def test_rejected_secret_is_not_echoed(async_client, superadmin_token, maker, enabled, field):
    long_secret = "LeakMe-" + "x" * 300
    body = {"name": "core", "username": "netops", "password": PASSWORD, field: long_secret}

    resp = await async_client.post("/device-access/credential-profiles", json=body, headers=auth(superadmin_token))

    assert resp.status_code == 422
    assert "LeakMe" not in resp.text
    assert field in resp.text


async def test_empty_password_is_rejected(async_client, superadmin_token, maker, enabled):
    resp = await create_profile(async_client, superadmin_token, password="")

    assert resp.status_code == 422


# ── regressions from the independent verification ─────────────────────────────


@pytest.mark.parametrize(
    "field,value",
    [("password", 12345678), ("password", {"x": PASSWORD}), ("enable_secret", [ENABLE]), ("username", [PASSWORD])],
)
async def test_non_string_secret_is_not_echoed(async_client, superadmin_token, maker, enabled, field, value):
    body = {"name": "core", "username": "netops", "password": "p", field: value}

    resp = await async_client.post("/device-access/credential-profiles", json=body, headers=auth(superadmin_token))

    assert resp.status_code == 422
    assert_no_secret(resp)
    assert "12345678" not in resp.text
    assert "input" not in resp.json()["detail"][0]
    assert resp.json()["detail"][0]["loc"] == ["body", field]


async def test_non_string_password_on_update_is_not_echoed(async_client, superadmin_token, maker, enabled):
    pid = (await create_profile(async_client, superadmin_token)).json()["id"]

    resp = await async_client.put(f"/device-access/credential-profiles/{pid}", json={"password": 4242424242},
                                  headers=auth(superadmin_token))

    assert resp.status_code == 422
    assert "4242424242" not in resp.text


async def test_other_routes_keep_the_default_validation_error(async_client, superadmin_token):
    resp = await async_client.put("/modules/compliance", json={"enabled": "maybe"}, headers=auth(superadmin_token))

    assert resp.status_code == 422
    assert resp.json()["detail"][0]["input"] == "maybe"


@pytest.mark.parametrize("field", ["vendor", "model", "protocol", "backup_enabled"])
async def test_bulk_by_category_rejects_null_for_required_fields(async_client, admin_token, maker, enabled, field):
    cat = await make_category(maker)
    nas_id = await make_nas(maker, "192.0.2.74", category_id=cat)
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "backup_enabled": False}, headers=auth(admin_token))

    resp = await async_client.post("/device-access/nas/bulk", json={"category_id": cat, field: None},
                                   headers=auth(admin_token))

    assert resp.status_code == 422
    assert resp.json()["detail"] == f"{field} cannot be null"


async def test_bulk_by_category_null_port_and_profile_reset_them(async_client, admin_token, maker, enabled):
    cat = await make_category(maker)
    nas_id = await make_nas(maker, "192.0.2.75", category_id=cat)
    await async_client.put(f"/device-access/nas/{nas_id}", json={"vendor": "cisco", "model": "ios",
                           "protocol": "ssh", "port": 2222, "backup_enabled": False}, headers=auth(admin_token))

    resp = await async_client.post("/device-access/nas/bulk", json={"category_id": cat, "port": None},
                                   headers=auth(admin_token))

    assert resp.status_code == 200
    async with maker() as db:
        assert (await db.get(NasManagement, nas_id)).port is None


async def test_lone_surrogate_secret_is_422(async_client, superadmin_token, maker, enabled):
    raw = '{"name": "core", "username": "netops", "password": "\\ud800abc"}'

    resp = await async_client.post("/device-access/credential-profiles", content=raw,
                                   headers={**auth(superadmin_token), "Content-Type": "application/json"})

    assert resp.status_code == 422
    assert resp.json()["detail"] == "password is not valid text"


async def test_service_read_after_profile_vanishes_fails_cleanly(maker, enabled):
    from app.services.device_access import NoCredentials, reveal_credentials

    nas_id = await make_nas(maker, "192.0.2.76")
    async with maker() as db:
        db.add(CredentialProfile(name="gone", username_enc="x", password_enc="x", updated_by="t"))
        await db.commit()
        pid = (await db.execute(select(CredentialProfile.id).where(CredentialProfile.name == "gone"))).scalar_one()
        db.add(NasManagement(nas_id=nas_id, vendor="cisco", model="ios", credential_profile_id=pid, updated_by="t"))
        await db.commit()
        await db.execute(text("PRAGMA foreign_keys=OFF"))
        await db.execute(delete(CredentialProfile).where(CredentialProfile.id == pid))
        await db.commit()
        await db.execute(text("PRAGMA foreign_keys=ON"))

    async with maker() as db:
        with pytest.raises(NoCredentials):
            await reveal_credentials(db, nas_id, actor="t", purpose="p")


# ── bulk assignment to chosen NAS ─────────────────────────────────────────────


async def test_bulk_by_selection_changes_only_those_nas(async_client, superadmin_token, admin_token, maker, enabled):
    pid = (await create_profile(async_client, superadmin_token)).json()["id"]
    a, b, other = [await make_nas(maker, f"192.0.2.{n}") for n in (76, 77, 78)]
    await async_client.put(f"/device-access/nas/{a}", json={"vendor": "aruba", "model": "aoscx",
                           "protocol": "ssh", "port": 2200, "backup_enabled": False}, headers=auth(admin_token))

    resp = await async_client.post("/device-access/nas/bulk", json={"nas_ids": [a, b, b], "vendor": "cisco",
                                   "model": "ios", "credential_profile_id": pid}, headers=auth(admin_token))

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"created": 1, "updated": 1, "warnings": []}
    async with maker() as db:
        ma, mb = await db.get(NasManagement, a), await db.get(NasManagement, b)
        assert (ma.vendor, ma.model, ma.port, ma.credential_profile_id) == ("cisco", "ios", 2200, pid)
        assert (mb.vendor, mb.model, mb.credential_profile_id, mb.backup_enabled) == ("cisco", "ios", pid, False)
        assert await db.get(NasManagement, other) is None
        entry = (await db.execute(select(AppAuditLog).where(
            AppAuditLog.action == "nas_management_bulk_selection").order_by(AppAuditLog.id.desc()))).scalars().first()
        assert entry.target_user == "2 NAS"
        assert json.loads(entry.new_value)["nas_ids"] == [a, b]


async def test_bulk_needs_vendor_and_model_for_selected_nas_without_data(async_client, admin_token, maker, enabled):
    a = await make_nas(maker, "192.0.2.76")
    resp = await async_client.post("/device-access/nas/bulk", json={"nas_ids": [a], "backup_enabled": True},
                                   headers=auth(admin_token))
    assert resp.status_code == 422
    assert resp.json()["detail"] == "1 of the NAS have no management data: vendor and model are required"


async def test_bulk_takes_a_category_or_a_selection(async_client, admin_token, maker, enabled):
    limiter.reset()  # the other bulk tests spend the 10 requests per minute
    cat = await make_category(maker)
    a = await make_nas(maker, "192.0.2.76", category_id=cat)
    fields = {"vendor": "cisco", "model": "ios"}
    for target in ({}, {"category_id": cat, "nas_ids": [a]}, {"nas_ids": []}, {"nas_ids": [a, 99999999]}):
        resp = await async_client.post("/device-access/nas/bulk", json={**target, **fields}, headers=auth(admin_token))
        assert resp.status_code == 422, target
    async with maker() as db:
        assert await db.get(NasManagement, a) is None
