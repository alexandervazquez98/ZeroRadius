"""Credential profiles that take the password from a RADIUS user (#303)."""

import asyncio
import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AccessPolicyAssignment,
    AppAuditLog,
    AutomationRun,
    CredentialProfile,
    Module,
    Nas,
    NasBackupStatus,
    NasManagement,
    NasSecretRotation,
    Notification,
    RadCheck,
    RadUserGroup,
)
from app.services import ansible_engine, oxidized, radius_secret_rotation

GROUP = "zr-service-accounts"
USER = "svc-303"
RADIUS_PASSWORD = "Radius-Pass-303-aa"
NEW_RADIUS_PASSWORD = "Radius-Pass-303-bb"
VAULT_PASSWORD = "Vault-Pass-303-cc"
SECRETS = (RADIUS_PASSWORD, NEW_RADIUS_PASSWORD, VAULT_PASSWORD)
NOT_IN_GROUP = f"The RADIUS user is not in the group {GROUP}"
NO_USER = "The RADIUS user does not exist or has no password"
HASHED = "The RADIUS user's password is stored as MD5-Password; only Cleartext-Password can be used"
TWO = "The RADIUS user has more than one password"
OX_TOKEN = "ox-token-303"
URL = "/device-access/credential-profiles"


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            for model in (AutomationRun, NasSecretRotation, NasBackupStatus, NasManagement, CredentialProfile, Module, Notification):
                await db.execute(delete(model))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(RadCheck).where(RadCheck.username == USER))
            await db.execute(delete(RadUserGroup).where(RadUserGroup.username == USER))
            await db.execute(delete(AppAuditLog))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
async def on(maker, monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv(ansible_engine.TOKEN_ENV, "an-token")
    monkeypatch.setenv("NODE_ROLE", "primary")
    monkeypatch.setenv("OXIDIZED_API_TOKEN", OX_TOKEN)
    monkeypatch.setenv("OXIDIZED_HOST", "127.0.0.1")
    async with maker() as db:
        for key in ("device_access", "credential_rotation", "config_backup"):
            db.add(Module(key=key, enabled=True, updated_by="t"))
        await db.commit()


async def radius_user(maker, *rows, group=True):
    rows = rows or (("Cleartext-Password", RADIUS_PASSWORD),)
    async with maker() as db:
        db.add_all([RadCheck(username=USER, attribute=a, op=":=", value=v) for a, v in rows])
        if group:
            db.add(RadUserGroup(username=USER, groupname=GROUP, priority=1000))
        await db.commit()


async def set_password(maker, value=NEW_RADIUS_PASSWORD, attribute="Cleartext-Password"):
    async with maker() as db:
        await db.execute(update(RadCheck).where(RadCheck.username == USER).values(value=value, attribute=attribute))
        await db.commit()


async def leave_group(maker):
    async with maker() as db:
        await db.execute(delete(RadUserGroup).where(RadUserGroup.username == USER))
        await db.commit()


async def create(client, token, **extra):
    return await client.post(URL, headers=auth(token),
                             json={"name": "svc", "username": USER, "source": "radius", **extra})


async def managed_nas(maker, profile_id, last=10) -> int:
    async with maker() as db:
        nas = Nas(nasname=f"192.0.2.{last}", shortname=f"sw-{last}", secret="radius-secret", type="cisco")
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="cisco", model="ios", protocol="ssh", backup_enabled=True,
                             credential_profile_id=profile_id, updated_by="t"))
        await db.commit()
        return nas.id


async def vault_profile(maker) -> int:
    from app.services.vault import get_vault

    async with maker() as db:
        p = CredentialProfile(name="plain", username_enc=get_vault().encrypt("netops"),
                              password_enc=get_vault().encrypt(VAULT_PASSWORD), updated_by="t")
        db.add(p)
        await db.commit()
        return p.id


async def audit_text(maker) -> str:
    async with maker() as db:
        rows = (await db.execute(select(AppAuditLog))).scalars().all()
        return " ".join(f"{r.action} {r.target_user} {r.old_value} {r.new_value}" for r in rows)


# ── saving a profile ──────────────────────────────────────────────────────────


async def test_create_stores_no_password(async_client, superadmin_token, maker, on):
    from app.services.vault import get_vault

    await radius_user(maker)
    resp = await create(async_client, superadmin_token)

    assert resp.status_code == 201, resp.text
    assert resp.json()["source"] == "radius"
    assert resp.json()["username"] == USER
    assert resp.json()["has_password"] is False
    listed = await async_client.get(URL, headers=auth(superadmin_token))
    async with maker() as db:
        profile = (await db.execute(select(CredentialProfile))).scalar_one()
    assert get_vault().decrypt(profile.password_enc) == ""
    for text in (resp.text, listed.text, await audit_text(maker)):
        assert not any(s in text for s in SECRETS)


@pytest.mark.parametrize(("rows", "group", "detail"), [
    ((), False, NOT_IN_GROUP),
    ((("MD5-Password", "0" * 32),), True, HASHED),
    ((("Expiration", "01 Jan 2030"),), True, NO_USER),
    ((("Cleartext-Password", ""),), True, NO_USER),
    ((("Cleartext-Password", "a"), ("NT-Password", "b")), True, TWO),
])
async def test_an_unusable_user_is_refused(async_client, superadmin_token, maker, on, rows, group, detail):
    await radius_user(maker, *rows, group=group)

    resp = await create(async_client, superadmin_token)

    assert (resp.status_code, resp.json()["detail"]) == (422, detail)
    async with maker() as db:
        assert (await db.execute(select(CredentialProfile))).first() is None


async def test_an_unknown_user_is_refused(async_client, superadmin_token, maker, on):
    resp = await create(async_client, superadmin_token)

    assert resp.status_code == 422


async def test_a_typed_password_is_refused_and_not_echoed(async_client, superadmin_token, maker, on):
    await radius_user(maker)

    resp = await create(async_client, superadmin_token, password=VAULT_PASSWORD)

    assert resp.status_code == 422
    assert VAULT_PASSWORD not in resp.text


async def test_only_superadmin_can_save_one(async_client, admin_token, superadmin_token, maker, on):
    await radius_user(maker)
    assert (await create(async_client, admin_token)).status_code == 403
    pid = await vault_profile(maker)

    resp = await async_client.put(f"{URL}/{pid}", json={"source": "radius", "username": USER},
                                  headers=auth(admin_token))

    assert resp.status_code == 403


async def test_a_vault_profile_still_needs_a_password(async_client, superadmin_token, maker, on):
    resp = await create(async_client, superadmin_token, source="vault")

    assert resp.status_code == 422


async def test_switching_between_both_kinds(async_client, superadmin_token, maker, on):
    from app.services.vault import get_vault

    await radius_user(maker)
    pid = await vault_profile(maker)

    async def put(**body):
        return await async_client.put(f"{URL}/{pid}", json=body, headers=auth(superadmin_token))

    assert (await put(source="radius")).status_code == 422  # "netops" is not a service account
    to_radius = await put(source="radius", username=USER)
    assert (to_radius.status_code, to_radius.json()["source"]) == (200, "radius")
    async with maker() as db:
        assert get_vault().decrypt((await db.get(CredentialProfile, pid)).password_enc) == ""

    assert (await put(password=VAULT_PASSWORD)).status_code == 422  # still a RADIUS profile
    assert (await put(source="vault")).status_code == 422  # needs its own password
    to_vault = await put(source="vault", password=VAULT_PASSWORD)
    assert (to_vault.json()["source"], to_vault.json()["has_password"]) == ("vault", True)
    async with maker() as db:
        assert get_vault().decrypt((await db.get(CredentialProfile, pid)).password_enc) == VAULT_PASSWORD


async def test_changing_the_username_is_checked_again(async_client, superadmin_token, maker, on):
    await radius_user(maker)
    pid = (await create(async_client, superadmin_token)).json()["id"]

    resp = await async_client.put(f"{URL}/{pid}", json={"username": "someone-else"}, headers=auth(superadmin_token))

    assert resp.status_code == 422


# ── automation runs and rotation ──────────────────────────────────────────────


async def run_on(maker, nas_ids):
    """One run through the real engine with a fake runner. Returns (payloads, run)."""
    payloads = []

    def runner(payload, timeout):
        payloads.append(json.loads(json.dumps(payload)))
        return {"status": "successful", "output": f"password={payload['hosts'][0]['password']}",
                "hosts": {h["name"]: {"status": "ok", "msg": f"pw={h['password']}"} for h in payload["hosts"]}}

    async with maker() as db:
        run = await ansible_engine.run_playbook(db, playbook="zr_show_version", nas_ids=nas_ids, purpose="t",
                                                requested_by="t", runner=runner)
        return payloads, (run.state, run.error, run.host_results, run.output)


async def test_a_run_uses_the_current_radius_password(async_client, superadmin_token, maker, on):
    await radius_user(maker)
    nas_id = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])

    for expected in (RADIUS_PASSWORD, NEW_RADIUS_PASSWORD):
        payloads, result = await run_on(maker, [nas_id])
        host = payloads[0]["hosts"][0]
        assert (host["username"], host["password"]) == (USER, expected)
        assert result[0] == "successful"
        assert expected not in json.dumps(result)
        await set_password(maker)

    text = await audit_text(maker)
    assert "credential_read" in text
    assert not any(s in text for s in SECRETS)


async def test_a_session_kept_open_still_reads_the_new_password(async_client, superadmin_token, maker, on):
    from app.services.device_access import reveal_credentials

    await radius_user(maker)
    nas_id = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])
    async with maker() as db:
        assert (await reveal_credentials(db, nas_id, actor="t", purpose="p")).password == RADIUS_PASSWORD
        await db.commit()
        await set_password(maker)
        assert (await reveal_credentials(db, nas_id, actor="t", purpose="p")).password == NEW_RADIUS_PASSWORD


async def test_a_run_skips_the_device_and_says_why(async_client, superadmin_token, maker, on):
    await radius_user(maker)
    bad = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])
    good = await managed_nas(maker, await vault_profile(maker), last=11)
    await leave_group(maker)

    payloads, (state, _, results, _) = await run_on(maker, [bad, good])

    assert state == "successful"
    assert [h["name"] for h in payloads[0]["hosts"]] == [f"nas-{good}"]
    assert (results[0]["status"], results[0]["msg"]) == ("skipped", NOT_IN_GROUP)

    payloads, (state, error, _, _) = await run_on(maker, [bad])
    assert (payloads, state, error) == ([], "failed", NOT_IN_GROUP)


# ── config backup ─────────────────────────────────────────────────────────────


async def nodes(client):
    resp = await client.get("/internal/oxidized/nodes", headers={"X-ZR-Oxidized-Token": OX_TOKEN})
    assert resp.status_code == 200
    return {n["name"]: n for n in resp.json()}


async def test_backups_follow_the_radius_password(async_client, superadmin_token, maker, on):
    await radius_user(maker)
    nas_id = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])
    assert (await nodes(async_client))[f"nas-{nas_id}"]["password"] == RADIUS_PASSWORD

    async def fingerprint():
        async with maker() as db:
            return await oxidized.node_list_fingerprint(db)

    before = await fingerprint()
    assert await fingerprint() == before
    await set_password(maker)

    after = await fingerprint()
    assert after != before
    assert (await nodes(async_client))[f"nas-{nas_id}"]["password"] == NEW_RADIUS_PASSWORD
    await leave_group(maker)
    assert await fingerprint() not in (before, after)


async def test_an_unusable_user_stops_only_its_backups_and_is_reported_once(
        async_client, superadmin_token, maker, on):
    await radius_user(maker)
    bad = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])
    good = await managed_nas(maker, await vault_profile(maker), last=11)
    await set_password(maker, "0" * 32, "MD5-Password")

    assert set(await nodes(async_client)) == {f"nas-{good}"}
    assert set(await nodes(async_client)) == {f"nas-{good}"}

    async with maker() as db:
        status = await db.get(NasBackupStatus, bad)
        assert (status.last_status, status.last_error) == ("failed", HASHED)
        assert status.failing_since is not None
        assert await db.get(NasBackupStatus, good) is None
        assert len((await db.execute(select(Notification))).scalars().all()) == 1


async def test_a_backup_error_never_shows_the_radius_password(async_client, superadmin_token, maker, on):
    await radius_user(maker)
    nas_id = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])
    await leave_group(maker)  # the password was already sent to Oxidized

    await async_client.post("/internal/oxidized/events", headers={"X-ZR-Oxidized-Token": OX_TOKEN},
                            data={"node": f"nas-{nas_id}", "event": "node_fail",
                                  "err_reason": f"login {USER} {RADIUS_PASSWORD} refused"})

    async with maker() as db:
        assert (await db.get(NasBackupStatus, nas_id)).last_error == "login *** *** refused"


# ── RADIUS secret rotation: a device that was never contacted ─────────────────


class SecretDevice:
    """Answers ``set`` and ``check``; ``before`` runs code ahead of a call number."""

    def __init__(self, maker, loop, leave_after=None):
        self.maker, self.loop, self.leave_after, self.actions = maker, loop, leave_after, []

    def __call__(self, payload, timeout):
        self.actions.append(payload["extravars"]["zr_action"])
        if len(self.actions) == self.leave_after:
            asyncio.run_coroutine_threadsafe(leave_group(self.maker), self.loop).result(10)
        summary = json.dumps({"action": self.actions[-1], "ok": True})
        return {"status": "successful", "output": "",
                "hosts": {h["name"]: {"status": "ok", "msg": summary} for h in payload["hosts"]}}


async def rotate(maker, nas_id, device):
    async def no_wait(_seconds):
        return None

    async with maker() as db:
        return await radius_secret_rotation.rotate_nas(db, nas_id, actor="t", runner=device, sleep=no_wait)


async def rotation_of(maker, nas_id):
    async with maker() as db:
        return (await db.get(Nas, nas_id)).secret, await db.get(NasSecretRotation, nas_id)


@pytest.fixture
def servers(monkeypatch):
    monkeypatch.setenv(radius_secret_rotation.SERVERS_ENV, "192.0.2.250")


async def join_group(maker):
    async with maker() as db:
        db.add(RadUserGroup(username=USER, groupname=GROUP, priority=1000))
        await db.commit()


async def test_a_rotation_does_not_start_without_a_usable_user(async_client, superadmin_token, maker, on, servers):
    await radius_user(maker)
    nas_id = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])
    await leave_group(maker)
    device = SecretDevice(maker, asyncio.get_running_loop())

    result = await rotate(maker, nas_id, device)

    assert (result["status"], result["msg"], device.actions) == ("failed", NOT_IN_GROUP, [])
    secret, row = await rotation_of(maker, nas_id)
    assert (secret, row) == ("radius-secret", None)
    await join_group(maker)
    assert (await rotate(maker, nas_id, device))["status"] == "rotated"


async def test_losing_the_user_before_the_verification_keeps_the_new_secret(
        async_client, superadmin_token, maker, on, servers):
    await radius_user(maker)
    nas_id = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])
    device = SecretDevice(maker, asyncio.get_running_loop(), leave_after=1)  # during ``set``

    result = await rotate(maker, nas_id, device)

    assert result["status"] == "failed" and NOT_IN_GROUP in result["msg"]
    secret, row = await rotation_of(maker, nas_id)
    assert secret != "radius-secret"  # what the device holds
    assert row.state == "verifying" and row.pending_secret_enc and row.previous_secret_enc

    assert (await rotate(maker, nas_id, device))["msg"] == NOT_IN_GROUP  # still unusable: untouched
    assert (await rotation_of(maker, nas_id))[1].state == "verifying"
    await join_group(maker)
    assert (await rotate(maker, nas_id, device))["status"] == "rotated"
    after, row = await rotation_of(maker, nas_id)
    assert (after, row.state, row.pending_secret_enc) == (secret, "done", None)
    assert device.actions == ["set", "check"]


async def test_losing_the_user_right_before_the_change_leaves_nothing_pending(
        async_client, superadmin_token, maker, on, servers, monkeypatch):
    await radius_user(maker)
    nas_id = await managed_nas(maker, (await create(async_client, superadmin_token)).json()["id"])
    await leave_group(maker)

    async def usable(db, nas_id):  # it was still usable when the rotation started
        return None

    monkeypatch.setattr(radius_secret_rotation, "credentials_problem", usable)
    device = SecretDevice(maker, asyncio.get_running_loop())

    result = await rotate(maker, nas_id, device)

    assert result["status"] == "failed" and NOT_IN_GROUP in result["msg"] and device.actions == []
    secret, row = await rotation_of(maker, nas_id)
    assert (secret, row.state, row.pending_secret_enc) == ("radius-secret", "failed", None)


# ── the group follows the user ────────────────────────────────────────────────


async def groups_of(maker, username=USER):
    async with maker() as db:
        rows = await db.execute(select(RadUserGroup.groupname).where(RadUserGroup.username == username))
        return set(rows.scalars().all())


@pytest.mark.parametrize("how", ["delete", "rename"])
async def test_a_name_without_password_stops_being_a_service_account(
        async_client, admin_token, maker, on, how):
    await radius_user(maker, ("Cleartext-Password", RADIUS_PASSWORD), ("Expiration", "01 Jan 2030"))
    async with maker() as db:
        db.add(RadUserGroup(username=USER, groupname="other-group", priority=1))
        await db.commit()
        ids = dict((await db.execute(select(RadCheck.attribute, RadCheck.id).where(RadCheck.username == USER))).all())

    await async_client.delete(f"/users/check/{ids['Expiration']}", headers=auth(admin_token))
    assert await groups_of(maker) == {GROUP, "other-group"}
    url = f"/users/check/{ids['Cleartext-Password']}"
    if how == "delete":
        resp = await async_client.delete(url, headers=auth(admin_token))
    else:
        resp = await async_client.put(url, json={"username": "svc-303-new"}, headers=auth(admin_token))

    assert resp.status_code == 200
    assert await groups_of(maker) == {"other-group"}
    async with maker() as db:
        await db.execute(delete(RadCheck).where(RadCheck.username == "svc-303-new"))
        await db.commit()


# ── choosing the RADIUS user in the profile form ──────────────────────────────

ACCOUNTS = "/device-access/service-accounts"


async def test_service_accounts_lists_the_group_with_what_stops_each_one(async_client, superadmin_token, maker, on):
    await radius_user(maker)
    other = f"{USER}-person"
    try:
        async with maker() as db:
            db.add(RadCheck(username=other, attribute="Cleartext-Password", op=":=", value=VAULT_PASSWORD))
            await db.commit()
        resp = await async_client.get(ACCOUNTS, headers=auth(superadmin_token))
        assert resp.status_code == 200
        assert resp.json() == [{"username": USER, "problem": None, "has_policy": False}]  # not the user outside the group
        assert not any(s in resp.text for s in SECRETS)

        await set_password(maker, attribute="MD5-Password")
        resp = await async_client.get(ACCOUNTS, headers=auth(superadmin_token))
        assert resp.json() == [{"username": USER, "problem": HASHED, "has_policy": False}]
    finally:
        async with maker() as db:
            await db.execute(delete(RadCheck).where(RadCheck.username == other))
            await db.commit()


async def test_service_accounts_is_empty_without_members(async_client, superadmin_token, maker, on):
    await radius_user(maker, group=False)
    assert (await async_client.get(ACCOUNTS, headers=auth(superadmin_token))).json() == []


@pytest.mark.parametrize("token", ["admin_token", "auditor_token"])
async def test_service_accounts_only_for_who_edits_profiles(async_client, request, maker, on, token):
    resp = await async_client.get(ACCOUNTS, headers=auth(request.getfixturevalue(token)))
    assert resp.status_code == 403


async def test_service_accounts_say_whether_the_user_has_an_active_policy(async_client, superadmin_token, maker, on):
    await radius_user(maker)

    async def has_policy():
        return (await async_client.get(ACCOUNTS, headers=auth(superadmin_token))).json()[0]["has_policy"]

    try:
        async with maker() as db:
            row = AccessPolicyAssignment(username=USER, nas_ip="192.0.2.50", radius_group="g", is_active=0)
            db.add(row)
            await db.commit()
            assert await has_policy() is False
            row.is_active = 1
            await db.commit()
            assert await has_policy() is True
    finally:
        async with maker() as db:
            await db.execute(delete(AccessPolicyAssignment).where(AccessPolicyAssignment.username == USER))
            await db.commit()
