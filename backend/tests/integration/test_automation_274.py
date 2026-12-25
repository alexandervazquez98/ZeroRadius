"""Automation engine (#274): module precondition, run API, execution and secrecy."""

from __future__ import annotations

import json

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
)
from app.services import ansible_engine

TOKEN = "an-token-0123456789abcdef0123456789"
PASSWORD = "An-Device-Pass-33cc"
ENABLE = "An-Enable-44dd"


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(AutomationRun))
            await db.execute(delete(NasManagement))
            await db.execute(delete(CredentialProfile))
            await db.execute(delete(Module))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(AppAuditLog).where(AppAuditLog.action.in_(
                ["credential_read", "automation_run_request"])))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv(ansible_engine.TOKEN_ENV, TOKEN)
    monkeypatch.setenv("NODE_ROLE", "primary")
    monkeypatch.setattr(ansible_engine, "container_state", lambda: "running")


async def enable(maker, *keys):
    async with maker() as db:
        for key in keys:
            db.add(Module(key=key, enabled=True, updated_by="t"))
        await db.commit()


@pytest.fixture
async def on(maker, env):
    await enable(maker, "device_access", "credential_rotation")


async def seed(maker, *, nasname="192.0.2.10", model="ios", profile=True) -> int:
    from app.services.vault import get_vault

    vault = get_vault()
    async with maker() as db:
        pid = None
        if profile:
            p = (await db.execute(select(CredentialProfile).where(CredentialProfile.name == "an"))).scalar_one_or_none()
            if p is None:
                p = CredentialProfile(name="an", username_enc=vault.encrypt("netops"),
                                      password_enc=vault.encrypt(PASSWORD),
                                      enable_secret_enc=vault.encrypt(ENABLE), updated_by="t")
                db.add(p)
                await db.flush()
            pid = p.id
        nas = Nas(nasname=nasname, shortname=f"sw-{nasname[-2:]}", secret="radius-secret", type="cisco")
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="cisco", model=model, protocol="ssh",
                             credential_profile_id=pid, updated_by="t"))
        await db.commit()
        return nas.id


async def request_run(client, token, nas_ids, playbook="zr_show_version", purpose="check versions"):
    return await client.post("/automation/runs", json={"playbook": playbook, "nas_ids": nas_ids,
                                                       "purpose": purpose}, headers=auth(token))


class FakeRunner:
    def __init__(self, answer=None, exc=None):
        self.answer, self.exc, self.payloads = answer, exc, []

    def __call__(self, payload, timeout):
        self.payloads.append(json.loads(json.dumps(payload)))
        self.timeout = timeout
        if self.exc:
            raise self.exc
        return self.answer(payload) if callable(self.answer) else self.answer


def ok_answer(payload):
    # The runner echoes a password in its output: it must be masked on the way back.
    host = payload["hosts"][0]
    return {"run_id": payload["run_id"], "status": "successful", "rc": 0,
            "hosts": {h["name"]: {"status": "ok", "msg": f"IOS 15.2 pw={h['password']}"} for h in payload["hosts"]},
            "output": f"PLAY RECAP {host['name']} ok=1 password={host['password']} enable={host['enable_secret']}"}


# ── S11: module precondition ──────────────────────────────────────────────────


async def test_enabling_needs_the_token(async_client, superadmin_token, maker, env, monkeypatch):
    await enable(maker, "device_access")
    monkeypatch.delenv(ansible_engine.TOKEN_ENV)

    resp = await async_client.put("/modules/credential_rotation", json={"enabled": True}, headers=auth(superadmin_token))

    assert resp.status_code == 409
    assert resp.json()["detail"] == "ANSIBLE_API_TOKEN is not set"


async def test_enabling_needs_the_container(async_client, superadmin_token, maker, env, monkeypatch):
    await enable(maker, "device_access")
    monkeypatch.setattr(ansible_engine, "container_state", lambda: "missing")

    resp = await async_client.put("/modules/credential_rotation", json={"enabled": True}, headers=auth(superadmin_token))

    assert resp.status_code == 409
    assert resp.json()["detail"] == "The automation engine is not installed: start the stack with the netdevops profile"


async def test_enabling_the_module_rotates_nothing(async_client, superadmin_token, maker, env):
    await enable(maker, "device_access")

    resp = await async_client.put("/modules/credential_rotation", json={"enabled": True}, headers=auth(superadmin_token))

    assert resp.status_code == 200
    async with maker() as db:
        assert (await db.execute(select(AutomationRun))).first() is None


# ── S2: API behind the module ─────────────────────────────────────────────────


async def test_routes_are_404_while_the_module_is_off(async_client, superadmin_token, maker, env):
    await enable(maker, "device_access")

    assert (await async_client.get("/automation/runs", headers=auth(superadmin_token))).status_code == 404
    assert (await request_run(async_client, superadmin_token, [1])).status_code == 404


async def test_only_a_superadmin_can_request_a_run(async_client, admin_token, auditor_token, maker, on):
    nas = await seed(maker)

    for token in (admin_token, auditor_token):
        assert (await request_run(async_client, token, [nas])).status_code == 403
    async with maker() as db:
        assert (await db.execute(select(AutomationRun))).first() is None


async def test_admin_and_auditor_can_read_runs(async_client, superadmin_token, admin_token, auditor_token, readonly_token, maker, on):
    nas = await seed(maker)
    created = await request_run(async_client, superadmin_token, [nas])

    for token in (admin_token, auditor_token):
        listed = await async_client.get("/automation/runs", headers=auth(token))
        assert listed.status_code == 200
        assert listed.json()["total"] == 1
        assert "output" not in listed.json()["items"][0]
        assert (await async_client.get(f"/automation/runs/{created.json()['id']}", headers=auth(token))).status_code == 200
    assert (await async_client.get("/automation/runs", headers=auth(readonly_token))).status_code == 403
    assert (await async_client.get("/automation/runs/999999", headers=auth(admin_token))).status_code == 404


# ── S3: validation ────────────────────────────────────────────────────────────


async def test_request_creates_a_pending_run_and_audits_it(async_client, superadmin_token, maker, on):
    nas = await seed(maker)

    resp = await request_run(async_client, superadmin_token, [nas, nas])

    assert resp.status_code == 201
    body = resp.json()
    assert body["state"] == "pending"
    assert body["target_nas_ids"] == [nas]
    assert body["playbook"] == "zr_show_version"
    assert body["purpose"] == "check versions"
    assert body["requested_by"]
    async with maker() as db:
        audit = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "automation_run_request"))).scalars().all()
    assert len(audit) == 1
    assert body["run_uuid"] in (audit[0].target_user or "")


async def test_request_validation(async_client, superadmin_token, maker, on):
    managed = await seed(maker)
    bare = await seed(maker, nasname="192.0.2.11", profile=False)

    unknown_playbook = await request_run(async_client, superadmin_token, [managed], playbook="rm_rf")
    unknown_nas = await request_run(async_client, superadmin_token, [managed, 999999])
    no_mgmt = await request_run(async_client, superadmin_token, [managed, bare])
    no_nas = await request_run(async_client, superadmin_token, [])
    no_purpose = await request_run(async_client, superadmin_token, [managed], purpose="")

    assert unknown_playbook.status_code == 422
    assert unknown_nas.status_code == 422 and "999999" in unknown_nas.json()["detail"]
    assert no_mgmt.status_code == 422 and str(bare) in no_mgmt.json()["detail"]
    assert no_nas.status_code == 422
    assert no_purpose.status_code == 422
    async with maker() as db:
        assert (await db.execute(select(AutomationRun))).first() is None


# ── S9: replica refusal ───────────────────────────────────────────────────────


async def test_a_run_requested_on_a_replica_is_refused(async_client, superadmin_token, maker, on, monkeypatch):
    nas = await seed(maker)
    monkeypatch.setenv("NODE_ROLE", "replica")

    resp = await request_run(async_client, superadmin_token, [nas])

    assert resp.status_code == 409
    assert resp.json()["detail"] == "Automation runs only on the primary node"
    async with maker() as db:
        assert (await db.execute(select(AutomationRun))).first() is None
        assert (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "automation_run_request"))).first() is None


# ── S3/S5/S7: execution ───────────────────────────────────────────────────────


async def execute(maker, runner):
    async with maker() as db:
        return await ansible_engine.run_once(db, runner=runner)


async def get_run(maker, run_id):
    async with maker() as db:
        return await db.get(AutomationRun, run_id)


async def test_run_once_without_pending_runs_does_nothing(maker, on):
    runner = FakeRunner(ok_answer)

    assert await execute(maker, runner) is False
    assert runner.payloads == []


async def test_a_run_is_executed_and_its_result_recorded(async_client, superadmin_token, maker, on):
    nas = await seed(maker)
    run_id = (await request_run(async_client, superadmin_token, [nas])).json()["id"]
    runner = FakeRunner(ok_answer)

    assert await execute(maker, runner) is True

    sent = runner.payloads[0]
    assert sent["playbook"] == "zr_show_version"
    assert sent["hosts"] == [{"name": f"nas-{nas}", "host": "192.0.2.10", "port": 22, "platform": "ios",
                              "username": "netops", "password": PASSWORD, "enable_secret": ENABLE,
                              "host_key": None}]
    assert runner.timeout > sent["timeout_seconds"]
    run = await get_run(maker, run_id)
    assert run.state == "successful"
    assert run.started_at and run.finished_at
    assert run.host_results == [{"nas_id": nas, "name": f"sw-10", "status": "ok", "msg": "IOS 15.2 pw=********"}]
    assert "PLAY RECAP" in run.output


async def test_a_requested_run_still_sends_no_extravars_and_no_account_and_waits_for_a_busy_runner(
        async_client, superadmin_token, maker, on, monkeypatch):
    import io
    import urllib.error

    monkeypatch.setattr(ansible_engine, "BUSY_RETRY_SECONDS", 0.001)
    nas = await seed(maker)
    run_id = (await request_run(async_client, superadmin_token, [nas])).json()["id"]
    inner = FakeRunner(ok_answer)
    calls = []

    def busy_once(payload, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError("http://ansible/runs", 409, "busy", {}, io.BytesIO(b""))
        return inner(payload, timeout)

    await execute(maker, busy_once)

    assert len(calls) == 2
    assert inner.payloads[0]["extravars"] == {}
    assert "account" not in inner.payloads[0]["hosts"][0]
    assert (await get_run(maker, run_id)).state == "successful"


async def test_unsupported_platform_is_skipped_and_not_sent(async_client, superadmin_token, maker, on):
    ios = await seed(maker)
    other = await seed(maker, nasname="192.0.2.11", model="mikrotik_old")
    run_id = (await request_run(async_client, superadmin_token, [ios, other])).json()["id"]
    runner = FakeRunner(ok_answer)

    await execute(maker, runner)

    assert [h["name"] for h in runner.payloads[0]["hosts"]] == [f"nas-{ios}"]
    run = await get_run(maker, run_id)
    assert run.state == "successful"
    assert run.host_results[1] == {"nas_id": other, "name": "sw-11", "status": "skipped", "msg": "unsupported platform"}


async def test_a_run_with_only_unsupported_hosts_fails_without_calling_the_runner(async_client, superadmin_token, maker, on):
    other = await seed(maker, model="foo")
    run_id = (await request_run(async_client, superadmin_token, [other])).json()["id"]
    runner = FakeRunner(ok_answer)

    await execute(maker, runner)

    assert runner.payloads == []
    run = await get_run(maker, run_id)
    assert run.state == "failed"
    assert run.host_results[0]["status"] == "skipped"


@pytest.mark.parametrize("status", ["failed", "timeout", "error"])
async def test_the_state_follows_the_runner_status(async_client, superadmin_token, maker, on, status):
    nas = await seed(maker)
    run_id = (await request_run(async_client, superadmin_token, [nas])).json()["id"]
    runner = FakeRunner(lambda p: {"run_id": p["run_id"], "status": status, "rc": 2,
                                   "hosts": {f"nas-{nas}": {"status": "unreachable", "msg": "no route"}}, "output": "x"})

    await execute(maker, runner)

    run = await get_run(maker, run_id)
    assert run.state == status
    assert run.host_results[0]["status"] == "unreachable"


async def test_an_unreachable_runner_ends_in_error_without_leaking(async_client, superadmin_token, maker, on):
    nas = await seed(maker)
    run_id = (await request_run(async_client, superadmin_token, [nas])).json()["id"]
    runner = FakeRunner(exc=OSError(f"connect failed password={PASSWORD}"))

    await execute(maker, runner)

    run = await get_run(maker, run_id)
    assert run.state == "error"
    assert run.error == "The automation engine is unreachable"
    assert run.finished_at
    assert PASSWORD not in json.dumps([run.error, run.output, run.host_results])


async def test_an_invalid_runner_answer_ends_in_error(async_client, superadmin_token, maker, on):
    nas = await seed(maker)
    run_id = (await request_run(async_client, superadmin_token, [nas])).json()["id"]

    await execute(maker, FakeRunner({"status": "weird"}))

    assert (await get_run(maker, run_id)).state == "error"


async def test_runs_execute_oldest_first(async_client, superadmin_token, maker, on):
    nas = await seed(maker)
    first = (await request_run(async_client, superadmin_token, [nas])).json()["id"]
    second = (await request_run(async_client, superadmin_token, [nas])).json()["id"]

    await execute(maker, FakeRunner(ok_answer))

    assert (await get_run(maker, first)).state == "successful"
    assert (await get_run(maker, second)).state == "pending"


async def test_interrupted_runs_are_failed_at_startup(async_client, superadmin_token, maker, on):
    nas = await seed(maker)
    run_id = (await request_run(async_client, superadmin_token, [nas])).json()["id"]
    async with maker() as db:
        (await db.get(AutomationRun, run_id)).state = "running"
        await db.commit()

    async with maker() as db:
        assert await ansible_engine.fail_interrupted(db) == 1

    assert (await get_run(maker, run_id)).state == "error"


# ── S4/S8/S12: credentials never kept ─────────────────────────────────────────


async def test_credentials_are_not_stored_audited_or_returned(async_client, superadmin_token, admin_token, maker, on):
    nas = await seed(maker)
    created = await request_run(async_client, superadmin_token, [nas])
    run_id = created.json()["id"]
    await execute(maker, FakeRunner(ok_answer))

    detail = await async_client.get(f"/automation/runs/{run_id}", headers=auth(admin_token))
    listed = await async_client.get("/automation/runs", headers=auth(admin_token))
    async with maker() as db:
        run = await db.get(AutomationRun, run_id)
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action.in_(
            ["credential_read", "automation_run_request"])))).scalars().all()
    stored = json.dumps({c.name: str(getattr(run, c.name)) for c in AutomationRun.__table__.columns})
    audit_text = json.dumps([[a.action, a.target_user, str(a.old_value), str(a.new_value)] for a in audits])

    for blob in (created.text, detail.text, listed.text, stored, audit_text):
        assert PASSWORD not in blob
        assert ENABLE not in blob
    assert "********" in detail.json()["output"]


async def test_one_credential_read_is_audited_per_run(async_client, superadmin_token, maker, on):
    first, second = await seed(maker), await seed(maker, nasname="192.0.2.11")
    await request_run(async_client, superadmin_token, [first, second])

    await execute(maker, FakeRunner(ok_answer))

    async with maker() as db:
        reads = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "credential_read"))).scalars().all()
    assert len(reads) == 1
    new_value = reads[0].new_value if isinstance(reads[0].new_value, dict) else json.loads(reads[0].new_value)
    assert new_value["nas_count"] == 2
    assert "automation" in new_value["purpose"]


async def test_the_rotation_playbook_cannot_be_started_as_a_generic_run(async_client, superadmin_token, maker, on):
    """zr_local_account runs only through credential rotation (#270)."""
    managed = await seed(maker)
    resp = await request_run(async_client, superadmin_token, [managed], playbook="zr_local_account")

    assert resp.status_code == 422
    assert "Unknown playbook" in resp.text


async def test_a_platform_saved_in_uppercase_is_supported_everywhere(async_client, superadmin_token, maker, on):
    """#305: rows saved before the model was normalized keep working."""
    from app.services import credential_rotation, radius_secret_rotation

    nas_id = await seed(maker, model="Moxa")
    async with maker() as db:
        assert await credential_rotation.supported_nas_ids(db) == [nas_id]
        nas, mgmt = await db.get(Nas, nas_id), await db.get(NasManagement, nas_id)
        assert radius_secret_rotation.ineligible_reason(nas, mgmt, None) is None
        fake = FakeRunner(ok_answer)
        await ansible_engine.run_playbook(db, playbook="zr_show_version", nas_ids=[nas_id], purpose="t",
                                          requested_by="t", runner=fake)
    assert fake.payloads[0]["hosts"][0]["platform"] == "moxa"
    rows = (await async_client.get("/credential-rotation/accounts", headers=auth(superadmin_token))).json()
    assert [r["supported"] for r in rows if r["nas_id"] == nas_id] == [True]


# ── devices of each run and search ────────────────────────────────────────────


async def test_runs_name_their_devices_and_can_be_searched(async_client, superadmin_token, auditor_token, maker, on):
    a, b = await seed(maker, nasname="192.0.2.31"), await seed(maker, nasname="192.0.2.32")
    first = (await request_run(async_client, superadmin_token, [a], purpose="check north")).json()
    both = (await request_run(async_client, superadmin_token, [b, a], purpose="audit")).json()
    assert both["target_names"] == ["sw-32", "sw-31"]
    async with maker() as db:
        run = await db.get(AutomationRun, first["id"])
        run.state = "successful"
        await db.commit()

    async def search(q, **params):
        resp = await async_client.get("/automation/runs", params={"q": q, **params}, headers=auth(auditor_token))
        assert resp.status_code == 200
        body = resp.json()
        return body["total"], [r["id"] for r in body["items"]]

    listed = (await async_client.get("/automation/runs", headers=auth(auditor_token))).json()["items"]
    assert [r["target_names"] for r in listed] == [["sw-32", "sw-31"], ["sw-31"]]
    detail = await async_client.get(f"/automation/runs/{first['id']}", headers=auth(auditor_token))
    assert detail.json()["target_names"] == ["sw-31"]

    assert await search("SW-31") == (2, [both["id"], first["id"]])
    assert await search("192.0.2.32") == (1, [both["id"]])
    assert await search("north") == (1, [first["id"]])
    assert await search("success") == (1, [first["id"]])
    assert await search("zr_show") == (2, [both["id"], first["id"]])
    assert await search(f"#{first['id']}") == (1, [first["id"]])
    assert await search("%") == (0, [])
    assert await search("  ") == (2, [both["id"], first["id"]])
    assert await search("sw-31", skip=1, limit=1) == (2, [first["id"]])


async def test_a_run_keeps_the_name_of_a_deleted_device(async_client, superadmin_token, maker, on):
    a, b = await seed(maker, nasname="192.0.2.33"), await seed(maker, nasname="192.0.2.34")
    run_id = (await request_run(async_client, superadmin_token, [a, b])).json()["id"]
    async with maker() as db:
        run = await db.get(AutomationRun, run_id)
        run.host_results = [{"nas_id": a, "name": "old-name", "status": "ok", "msg": ""}]
        await db.execute(delete(NasManagement).where(NasManagement.nas_id.in_([a, b])))
        await db.execute(delete(Nas).where(Nas.id.in_([a, b])))
        await db.commit()

    detail = await async_client.get(f"/automation/runs/{run_id}", headers=auth(superadmin_token))

    assert detail.json()["target_names"] == ["old-name", f"NAS {b} (deleted)"]
