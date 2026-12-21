"""Credential rotation (#270): reveal, jobs, rotation order, due scan and secrecy."""

from __future__ import annotations

import asyncio
import datetime
import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AppAuditLog,
    AutomationRun,
    CredentialProfile,
    CredentialRotationJob,
    Module,
    Nas,
    NasCategory,
    NasLocalAccount,
    NasManagement,
)
from app.services import ansible_engine, credential_rotation
from app.services.update_orders import naive_utc
from app.services.vault import get_vault

TOKEN = "an-token-0123456789abcdef0123456789"
SERVICE_PASSWORD = "Svc-Pass-55ee"
CURRENT_USER = "zrold001"
CURRENT_PASSWORD = "Current-Local-Pw1"
AUDITS = [
    "credential_read",
    "local_credential_reveal",
    "local_credential_rotation",
    "credential_rotation_dry_run_request",
    "credential_rotation_confirm",
    "credential_rotation_auto",
]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(CredentialRotationJob))
            await db.execute(delete(NasLocalAccount))
            await db.execute(delete(AutomationRun))
            await db.execute(delete(NasManagement))
            await db.execute(delete(CredentialProfile))
            await db.execute(delete(Module))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(NasCategory).where(NasCategory.name.like("rot-%")))
            await db.execute(delete(AppAuditLog).where(AppAuditLog.action.in_(AUDITS)))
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


@pytest.fixture
async def on(maker, env):
    async with maker() as db:
        for key in ("device_access", "credential_rotation"):
            db.add(Module(key=key, enabled=True, updated_by="t"))
        await db.commit()


async def seed(maker, *, nasname="192.0.2.10", model="ios", category=None, account=True,
               state="active") -> int:
    """A managed NAS; with ``account`` it already has a current local account."""
    vault = get_vault()
    async with maker() as db:
        profile = (await db.execute(select(CredentialProfile).where(CredentialProfile.name == "rot"))).scalar_one_or_none()
        if profile is None:
            profile = CredentialProfile(name="rot", username_enc=vault.encrypt("svc"),
                                        password_enc=vault.encrypt(SERVICE_PASSWORD), updated_by="t")
            db.add(profile)
            await db.flush()
        nas = Nas(nasname=nasname, shortname=f"sw-{nasname[-2:]}", secret="radius-secret", type="cisco",
                  category_id=category)
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="cisco", model=model, protocol="ssh",
                             credential_profile_id=profile.id, updated_by="t"))
        if account:
            now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
            db.add(NasLocalAccount(nas_id=nas.id, username_enc=vault.encrypt(CURRENT_USER),
                                   password_enc=vault.encrypt(CURRENT_PASSWORD), state=state,
                                   generation=1, created_at=now, updated_at=now))
        await db.commit()
        return nas.id


async def seed_category(maker, name="rot-a") -> int:
    async with maker() as db:
        cat = NasCategory(name=name, criticality="standard")
        db.add(cat)
        await db.commit()
        return cat.id


class Device:
    """Fake runner: a device with a set of local accounts that answers the playbook."""

    def __init__(self, loop, maker=None, accounts=(CURRENT_USER,)):
        self.accounts = set(accounts)
        self.calls: list[dict] = []
        self.loop, self.maker = loop, maker
        self.create = "ok"  # ok | refused | refused_cleanup_failed | unreachable
        self.fail_delete = False
        self.seen_pending: list[bool] = []

    def _pending_stored(self):
        async def read():
            async with self.maker() as db:
                row = (await db.execute(select(NasLocalAccount))).scalars().first()
                return bool(row and row.pending_username_enc and row.state == "rotating")
        return asyncio.run_coroutine_threadsafe(read(), self.loop).result(10)

    def __call__(self, payload, timeout):
        self.calls.append(json.loads(json.dumps(payload)))
        action = payload["extravars"]["zr_action"]
        host = payload["hosts"][0]
        acc = host["account"]
        name = host["name"]
        leak = f"debug new={acc.get('new_password')} svc={host['password']}"

        def answer(status, summary=None, msg=None):
            body = {"status": status} if status != "unreachable" else {"status": "unreachable"}
            body["msg"] = json.dumps(summary) if summary is not None else (msg or "")
            return {"run_id": payload["run_id"], "status": "successful" if status == "ok" else "failed",
                    "rc": 0, "hosts": {name: body}, "output": leak}

        if action == "check":
            return answer("ok", {"action": "check", "ok": True,
                                 "old_present": acc.get("old_username") in self.accounts if acc.get("old_username") else None,
                                 "new_present": acc.get("new_username") in self.accounts if acc.get("new_username") else None})
        if action == "create":
            if self.maker is not None:
                self.seen_pending.append(self._pending_stored())
            if self.create == "unreachable":
                return answer("unreachable", msg=f"no route {acc['new_password']}")
            if self.create == "ok":
                self.accounts.add(acc["new_username"])
                return answer("ok", {"action": "create", "ok": True, "cleanup": "none", "reason": None})
            if self.create == "refused":
                return answer("ok", {"action": "create", "ok": False, "cleanup": "removed", "reason": "not confirmed"})
            self.accounts.add(acc["new_username"])
            return answer("ok", {"action": "create", "ok": False, "cleanup": "failed", "reason": "not confirmed"})
        if self.fail_delete:
            return answer("ok", {"action": "delete", "ok": False, "reason": "still present"})
        self.accounts.discard(acc["old_username"])
        return answer("ok", {"action": "delete", "ok": True, "reason": None})

    @property
    def actions(self):
        return [c["extravars"]["zr_action"] for c in self.calls]


@pytest.fixture
async def device(maker):
    return Device(asyncio.get_running_loop(), maker)


async def no_sleep(_):
    return None


async def state_of(maker, nas_id):
    async with maker() as db:
        return await db.get(NasLocalAccount, nas_id)


async def add_job(maker, kind, nas_ids, state="pending", results=None, requested_by="test_superadmin",
                  dry_run_job_id=None, rate=0):
    async with maker() as db:
        job = CredentialRotationJob(kind=kind, scope="nas", nas_ids=nas_ids, rate_seconds=rate, state=state,
                                    results=results, requested_by=requested_by, dry_run_job_id=dry_run_job_id,
                                    created_at=naive_utc(datetime.datetime.now(datetime.timezone.utc)))
        db.add(job)
        await db.commit()
        return job.id


async def run_jobs(maker, device):
    while await credential_rotation.run_next_job(maker, runner=device, sleep=no_sleep):
        pass


async def job(maker, job_id):
    async with maker() as db:
        return await db.get(CredentialRotationJob, job_id)


# ── Reveal (S7) ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("who", ["admin_token", "superadmin_token", "helpdesk_token"])
async def test_staff_roles_reveal_the_account_without_caching(async_client, maker, on, request, who):
    nas = await seed(maker)

    resp = await async_client.post(f"/credential-rotation/nas/{nas}/reveal", headers=auth(request.getfixturevalue(who)))

    assert resp.status_code == 200
    assert resp.json()["username"] == CURRENT_USER
    assert resp.json()["password"] == CURRENT_PASSWORD
    assert resp.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("who", ["auditor_token", "readonly_token"])
async def test_other_roles_cannot_reveal(async_client, maker, on, request, who):
    nas = await seed(maker)

    resp = await async_client.post(f"/credential-rotation/nas/{nas}/reveal", headers=auth(request.getfixturevalue(who)))

    assert resp.status_code == 403
    assert (await state_of(maker, nas)).first_revealed_at is None


async def test_a_reveal_is_audited_with_the_device_and_no_secret(async_client, helpdesk_token, maker, on):
    nas = await seed(maker)

    await async_client.post(f"/credential-rotation/nas/{nas}/reveal", headers=auth(helpdesk_token))

    async with maker() as db:
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "local_credential_reveal"))).scalars().all()
    assert len(audits) == 1
    assert audits[0].admin_user == "test_helpdesk"
    assert audits[0].target_user == "sw-10"
    blob = json.dumps([audits[0].target_user, str(audits[0].old_value), str(audits[0].new_value)])
    assert CURRENT_PASSWORD not in blob and CURRENT_USER not in blob


async def test_the_first_reveal_schedules_the_rotation_8_hours_later_and_later_ones_do_not_move_it(
        async_client, admin_token, helpdesk_token, maker, on):
    nas = await seed(maker)
    before = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    await async_client.post(f"/credential-rotation/nas/{nas}/reveal", headers=auth(admin_token))
    first = await state_of(maker, nas)
    await async_client.post(f"/credential-rotation/nas/{nas}/reveal", headers=auth(helpdesk_token))
    second = await state_of(maker, nas)

    assert first.first_revealed_at is not None
    delta = first.rotate_due_at - before
    assert datetime.timedelta(hours=7, minutes=59) < delta < datetime.timedelta(hours=8, minutes=1)
    assert second.rotate_due_at == first.rotate_due_at
    assert second.first_revealed_at == first.first_revealed_at


async def test_revealing_a_nas_without_a_managed_account_is_404(async_client, admin_token, maker, on):
    nas = await seed(maker, account=False)

    resp = await async_client.post(f"/credential-rotation/nas/{nas}/reveal", headers=auth(admin_token))

    assert resp.status_code == 404


async def test_the_routes_are_404_while_the_module_is_off(async_client, admin_token, maker, env):
    assert (await async_client.get("/credential-rotation/accounts", headers=auth(admin_token))).status_code == 404


# ── Accounts list ─────────────────────────────────────────────────────────────


async def test_the_account_list_never_holds_a_secret(async_client, admin_token, auditor_token, helpdesk_token, readonly_token, maker, on):
    cat = await seed_category(maker)
    managed = await seed(maker, category=cat)
    bare = await seed(maker, nasname="192.0.2.11", account=False)

    for token in (admin_token, auditor_token, helpdesk_token):
        resp = await async_client.get("/credential-rotation/accounts", headers=auth(token))
        assert resp.status_code == 200
        for secret in (CURRENT_PASSWORD, CURRENT_USER, SERVICE_PASSWORD, "_enc"):
            assert secret not in resp.text
    items = {i["nas_id"]: i for i in resp.json()}
    assert items[managed]["state"] == "active" and items[managed]["generation"] == 1
    assert items[managed]["category_name"] == "rot-a"
    assert items[bare]["state"] == "none"
    only = await async_client.get(f"/credential-rotation/accounts?category_id={cat}", headers=auth(admin_token))
    assert [i["nas_id"] for i in only.json()] == [managed]
    assert (await async_client.get("/credential-rotation/accounts", headers=auth(readonly_token))).status_code == 403


# ── Jobs and confirmation (S8) ────────────────────────────────────────────────


async def dry_run(client, token, **body):
    return await client.post("/credential-rotation/jobs", json=body, headers=auth(token))


async def test_only_a_superadmin_can_request_a_dry_run(async_client, admin_token, helpdesk_token, auditor_token, maker, on):
    nas = await seed(maker)

    for token in (admin_token, helpdesk_token, auditor_token):
        assert (await dry_run(async_client, token, scope="all")).status_code == 403
    async with maker() as db:
        assert (await db.execute(select(CredentialRotationJob))).first() is None
    assert nas


async def test_the_scope_resolves_the_right_nas(async_client, superadmin_token, maker, on):
    cat = await seed_category(maker)
    other_cat = await seed_category(maker, "rot-b")
    a = await seed(maker, category=cat)
    b = await seed(maker, nasname="192.0.2.11", category=other_cat)
    c = await seed(maker, nasname="192.0.2.12", model="unknown_os")

    everything = await dry_run(async_client, superadmin_token, scope="all")
    in_cat = await dry_run(async_client, superadmin_token, scope="category", category_id=cat)
    some = await dry_run(async_client, superadmin_token, scope="nas", nas_ids=[b, b])
    unsupported = await dry_run(async_client, superadmin_token, scope="nas", nas_ids=[a, c])
    empty = await dry_run(async_client, superadmin_token, scope="category", category_id=999999)

    assert everything.status_code == 201 and everything.json()["nas_ids"] == [a, b]
    assert everything.json()["kind"] == "dry_run" and everything.json()["state"] == "pending"
    assert in_cat.json()["nas_ids"] == [a]
    assert some.json()["nas_ids"] == [b]
    assert unsupported.status_code == 422 and str(c) in unsupported.json()["detail"]
    assert empty.status_code == 422


async def test_a_dry_run_requested_on_a_replica_is_refused_and_recorded_nowhere(async_client, superadmin_token, maker, on, monkeypatch):
    await seed(maker)
    monkeypatch.setenv("NODE_ROLE", "replica")

    resp = await dry_run(async_client, superadmin_token, scope="all")

    assert resp.status_code == 409
    async with maker() as db:
        assert (await db.execute(select(CredentialRotationJob))).first() is None
        assert (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "credential_rotation_dry_run_request"))).first() is None


async def test_the_dry_run_checks_every_nas_and_changes_nothing(async_client, superadmin_token, auditor_token, maker, on, device):
    a = await seed(maker)
    b = await seed(maker, nasname="192.0.2.11", account=False)
    job_id = (await dry_run(async_client, superadmin_token, scope="all")).json()["id"]

    await run_jobs(maker, device)

    done = await job(maker, job_id)
    assert done.state == "done"
    assert [r["status"] for r in done.results] == ["passed", "passed"]
    assert device.actions == ["check", "check"]
    assert (await state_of(maker, a)).generation == 1 and await state_of(maker, b) is None
    shown = await async_client.get(f"/credential-rotation/jobs/{job_id}", headers=auth(auditor_token))
    assert shown.status_code == 200 and shown.json()["results"][0]["name"] == "sw-10"


async def test_confirm_only_a_finished_dry_run_and_only_the_nas_that_passed(async_client, superadmin_token, admin_token, maker, on):
    a = await seed(maker)
    b = await seed(maker, nasname="192.0.2.11")
    pending = await add_job(maker, "dry_run", [a, b])
    finished = await add_job(maker, "dry_run", [a, b], state="done", results=[
        {"nas_id": a, "name": "sw-10", "status": "passed", "msg": ""},
        {"nas_id": b, "name": "sw-11", "status": "failed", "msg": "login"}])
    rotation = await add_job(maker, "rotate", [a], state="done")

    refused = [await async_client.post(f"/credential-rotation/jobs/{i}/confirm", headers=auth(superadmin_token))
               for i in (pending, rotation)]
    by_admin = await async_client.post(f"/credential-rotation/jobs/{finished}/confirm", headers=auth(admin_token))
    ok = await async_client.post(f"/credential-rotation/jobs/{finished}/confirm", headers=auth(superadmin_token))
    again = await async_client.post(f"/credential-rotation/jobs/{finished}/confirm", headers=auth(superadmin_token))
    missing = await async_client.post("/credential-rotation/jobs/999999/confirm", headers=auth(superadmin_token))

    assert [r.status_code for r in refused] == [409, 409]
    assert by_admin.status_code == 403
    assert ok.status_code == 201
    assert ok.json()["kind"] == "rotate" and ok.json()["nas_ids"] == [a]
    assert ok.json()["dry_run_job_id"] == finished and ok.json()["state"] == "pending"
    assert again.status_code == 409
    assert missing.status_code == 404


async def test_confirm_on_a_replica_is_refused(async_client, superadmin_token, maker, on, monkeypatch):
    a = await seed(maker)
    finished = await add_job(maker, "dry_run", [a], state="done", results=[
        {"nas_id": a, "name": "sw-10", "status": "passed", "msg": ""}])
    monkeypatch.setenv("NODE_ROLE", "replica")

    resp = await async_client.post(f"/credential-rotation/jobs/{finished}/confirm", headers=auth(superadmin_token))

    assert resp.status_code == 409


# ── Rotation order (S5, S9, S10) ──────────────────────────────────────────────


async def test_rotation_creates_b_then_promotes_it_and_deletes_a(maker, on, device):
    nas = await seed(maker)
    job_id = await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.actions == ["create", "delete"]
    create, delete_call = device.calls
    assert create["hosts"][0]["account"]["old_username"] == CURRENT_USER
    new_user, new_pass = create["hosts"][0]["account"]["new_username"], create["hosts"][0]["account"]["new_password"]
    assert new_user.startswith("zr") and len(new_user) == 8 and len(new_pass) == 16
    assert delete_call["hosts"][0]["account"] == {"new_username": None, "new_password": None, "old_username": CURRENT_USER}
    assert device.accounts == {new_user}
    row = await state_of(maker, nas)
    vault = get_vault()
    assert (vault.decrypt(row.username_enc), vault.decrypt(row.password_enc)) == (new_user, new_pass)
    assert row.state == "active" and row.generation == 2 and row.last_rotated_at is not None
    assert row.pending_username_enc is None and row.retiring_username_enc is None
    assert (await job(maker, job_id)).results[0]["status"] == "rotated"


async def test_b_is_stored_as_pending_before_the_device_is_contacted(maker, on, device):
    nas = await seed(maker)
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.seen_pending == [True]


async def test_the_first_rotation_only_creates_b_and_deletes_nothing(maker, on, device):
    nas = await seed(maker, account=False)
    device.accounts = {"preexisting"}
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.actions == ["create"]
    assert device.calls[0]["hosts"][0]["account"]["old_username"] is None
    assert "preexisting" in device.accounts and len(device.accounts) == 2
    row = await state_of(maker, nas)
    assert row.state == "active" and row.generation == 1 and row.retiring_username_enc is None


async def test_a_failed_create_cleans_up_and_keeps_a_as_current(maker, on, device):
    nas = await seed(maker)
    device.create = "refused"
    job_id = await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.actions == ["create"]
    row = await state_of(maker, nas)
    assert get_vault().decrypt(row.username_enc) == CURRENT_USER and row.generation == 1
    assert row.state == "active" and row.pending_username_enc is None
    assert row.last_error == "not confirmed"
    assert device.accounts == {CURRENT_USER}
    assert (await job(maker, job_id)).results[0]["status"] == "failed"


async def test_a_create_whose_cleanup_failed_removes_b_afterwards(maker, on, device):
    nas = await seed(maker)
    device.create = "refused_cleanup_failed"
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.actions == ["create", "delete"]
    assert device.accounts == {CURRENT_USER}
    assert (await state_of(maker, nas)).state == "active"


async def test_an_unreachable_device_keeps_a_and_leaves_b_to_be_resumed(maker, on, device):
    nas = await seed(maker)
    device.create = "unreachable"
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    row = await state_of(maker, nas)
    assert get_vault().decrypt(row.username_enc) == CURRENT_USER
    assert row.state == "failed" and row.pending_username_enc is not None


async def test_a_failed_delete_leaves_cleanup_pending_and_the_next_rotation_retries_it(maker, on, device):
    nas = await seed(maker)
    device.fail_delete = True
    first = await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    row = await state_of(maker, nas)
    assert row.state == "cleanup_pending" and row.retiring_username_enc is not None
    assert get_vault().decrypt(row.retiring_username_enc) == CURRENT_USER
    assert row.generation == 2
    assert (await job(maker, first)).results[0]["status"] == "rotated_cleanup_pending"
    device.fail_delete = False
    device.calls.clear()
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.actions[0] == "delete"
    assert device.calls[0]["hosts"][0]["account"]["old_username"] == CURRENT_USER
    row = await state_of(maker, nas)
    assert row.state == "active" and row.retiring_username_enc is None and row.generation == 3


async def test_a_nas_left_rotating_is_resumed_by_checking_the_device(maker, on, device):
    nas = await seed(maker, state="rotating")
    vault = get_vault()
    async with maker() as db:
        row = await db.get(NasLocalAccount, nas)
        row.pending_username_enc = vault.encrypt("zrpend01")
        row.pending_password_enc = vault.encrypt("Pend-Pass-123456")
        await db.commit()
    device.accounts = {CURRENT_USER, "zrpend01"}
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.actions == ["check", "delete"]
    row = await state_of(maker, nas)
    assert (vault.decrypt(row.username_enc), vault.decrypt(row.password_enc)) == ("zrpend01", "Pend-Pass-123456")
    assert row.state == "active" and row.pending_username_enc is None and row.generation == 2
    assert device.accounts == {"zrpend01"}


async def test_an_interrupted_rotation_whose_b_never_reached_the_device_starts_over(maker, on, device):
    nas = await seed(maker, state="rotating")
    vault = get_vault()
    async with maker() as db:
        row = await db.get(NasLocalAccount, nas)
        row.pending_username_enc = vault.encrypt("zrpend02")
        row.pending_password_enc = vault.encrypt("Pend-Pass-654321")
        await db.commit()
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.actions == ["check", "delete", "create", "delete"]
    row = await state_of(maker, nas)
    assert vault.decrypt(row.username_enc) != "zrpend02" and row.generation == 2


async def test_a_job_left_running_is_requeued_and_skips_the_nas_already_done(maker, on, device):
    a = await seed(maker)
    b = await seed(maker, nasname="192.0.2.11")
    job_id = await add_job(maker, "rotate", [a, b], state="running", results=[
        {"nas_id": a, "name": "sw-10", "status": "rotated", "msg": "rotated"}])

    assert await credential_rotation.requeue_interrupted(maker) == 1
    await run_jobs(maker, device)

    assert device.actions == ["create", "delete"]
    assert device.calls[0]["hosts"][0]["name"] == f"nas-{b}"
    done = await job(maker, job_id)
    assert done.state == "done" and [r["nas_id"] for r in done.results] == [a, b]


async def test_the_job_waits_the_rate_between_nas(maker, on, device):
    a = await seed(maker)
    b = await seed(maker, nasname="192.0.2.11")
    await add_job(maker, "dry_run", [a, b], rate=7)
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    await credential_rotation.run_next_job(maker, runner=device, sleep=sleep)

    assert waits == [7]


async def test_a_rotation_is_audited_per_device_without_secrets(maker, on, device):
    nas = await seed(maker)
    await add_job(maker, "rotate", [nas], requested_by="test_superadmin")

    await run_jobs(maker, device)

    async with maker() as db:
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "local_credential_rotation"))).scalars().all()
    assert len(audits) == 1 and audits[0].admin_user == "test_superadmin" and audits[0].target_user == "sw-10"
    assert "rotated" in str(audits[0].new_value)
    new_pass = device.calls[0]["hosts"][0]["account"]["new_password"]
    assert new_pass not in str(audits[0].new_value) and CURRENT_PASSWORD not in str(audits[0].new_value)


# ── Due scan (S7) ─────────────────────────────────────────────────────────────


async def test_the_scan_queues_only_due_nas_once_and_the_rotation_clears_the_schedule(maker, on, device):
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    due = await seed(maker)
    later = await seed(maker, nasname="192.0.2.11")
    untouched = await seed(maker, nasname="192.0.2.12")
    async with maker() as db:
        for nas_id, delta in ((due, -1), (later, 5)):
            row = await db.get(NasLocalAccount, nas_id)
            row.first_revealed_at = now - datetime.timedelta(hours=8)
            row.rotate_due_at = now + datetime.timedelta(minutes=delta)
        await db.commit()

    job_id = await credential_rotation.scan_due(maker)
    again = await credential_rotation.scan_due(maker)

    assert job_id is not None and again is None
    queued = await job(maker, job_id)
    assert (queued.kind, queued.nas_ids, queued.requested_by, queued.state) == ("auto", [due], "system", "pending")
    await run_jobs(maker, device)
    row = await state_of(maker, due)
    assert row.first_revealed_at is None and row.rotate_due_at is None and row.generation == 2
    assert (await state_of(maker, later)).rotate_due_at is not None
    assert (await state_of(maker, untouched)).generation == 1


async def test_the_scan_with_nothing_due_creates_nothing(maker, on):
    await seed(maker)

    assert await credential_rotation.scan_due(maker) is None


# ── Secrecy (S10) ─────────────────────────────────────────────────────────────


async def test_no_local_password_reaches_runs_jobs_lists_or_audit(async_client, superadmin_token, admin_token, maker, on, device, caplog):
    nas = await seed(maker)
    await add_job(maker, "dry_run", [nas])
    job_id = await add_job(maker, "rotate", [nas])
    caplog.set_level("DEBUG")

    await run_jobs(maker, device)

    new_pass = next(c["hosts"][0]["account"]["new_password"] for c in device.calls if c["extravars"]["zr_action"] == "create")
    async with maker() as db:
        runs = (await db.execute(select(AutomationRun))).scalars().all()
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action.in_(AUDITS)))).scalars().all()
        jobs = (await db.execute(select(CredentialRotationJob))).scalars().all()
    stored = json.dumps([[r.output, r.host_results, r.error, r.purpose] for r in runs])
    audit_text = json.dumps([[a.target_user, str(a.old_value), str(a.new_value)] for a in audits])
    job_text = json.dumps([j.results for j in jobs])
    api = [(await async_client.get(path, headers=auth(admin_token))).text
           for path in ("/credential-rotation/accounts", "/credential-rotation/jobs",
                        f"/credential-rotation/jobs/{job_id}", "/automation/runs")]
    assert len(runs) == 3 and all(r.playbook == "zr_local_account" for r in runs)
    for blob in (stored, audit_text, job_text, caplog.text, *api):
        for secret in (new_pass, CURRENT_PASSWORD, SERVICE_PASSWORD):
            assert secret not in blob
    assert "********" in stored


# ── Verifier findings ─────────────────────────────────────────────────────────


async def test_b_that_could_not_be_removed_is_kept_for_cleanup_and_removed_later(maker, on, device):
    nas = await seed(maker)
    device.create = "refused_cleanup_failed"
    device.fail_delete = True
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    row = await state_of(maker, nas)
    leftover = get_vault().decrypt(row.retiring_username_enc)
    assert leftover != CURRENT_USER and leftover in device.accounts
    assert row.state == "cleanup_pending" and row.pending_password_enc is None
    assert get_vault().decrypt(row.username_enc) == CURRENT_USER
    device.create, device.fail_delete = "ok", False
    device.calls.clear()
    await add_job(maker, "rotate", [nas])

    await run_jobs(maker, device)

    assert device.calls[0]["extravars"]["zr_action"] == "delete"
    assert device.calls[0]["hosts"][0]["account"]["old_username"] == leftover
    assert leftover not in device.accounts


async def test_a_failed_automatic_rotation_is_retried_an_hour_later_not_every_scan(maker, on, device):
    nas = await seed(maker)
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    async with maker() as db:
        row = await db.get(NasLocalAccount, nas)
        row.first_revealed_at = now - datetime.timedelta(hours=9)
        row.rotate_due_at = now - datetime.timedelta(minutes=1)
        await db.commit()
    device.create = "refused"

    assert await credential_rotation.scan_due(maker) is not None
    await run_jobs(maker, device)

    assert await credential_rotation.scan_due(maker) is None
    row = await state_of(maker, nas)
    assert row.rotate_due_at >= now + datetime.timedelta(minutes=55)


async def test_a_reveal_on_a_replica_is_refused_and_changes_nothing(async_client, admin_token, maker, on, monkeypatch):
    nas = await seed(maker)
    monkeypatch.setenv("NODE_ROLE", "replica")

    resp = await async_client.post(f"/credential-rotation/nas/{nas}/reveal", headers=auth(admin_token))

    assert resp.status_code == 409
    assert CURRENT_PASSWORD not in resp.text
    row = await state_of(maker, nas)
    assert row.first_revealed_at is None and row.rotate_due_at is None
    async with maker() as db:
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "local_credential_reveal"))).scalars().all()
    assert audits == []


async def test_a_dry_run_can_be_confirmed_only_once_even_by_direct_inserts(maker, on):
    from sqlalchemy.exc import IntegrityError

    dry = await add_job(maker, "dry_run", [1], state="done")
    await add_job(maker, "rotate", [1], dry_run_job_id=dry)

    with pytest.raises(IntegrityError):
        await add_job(maker, "rotate", [1], dry_run_job_id=dry)
