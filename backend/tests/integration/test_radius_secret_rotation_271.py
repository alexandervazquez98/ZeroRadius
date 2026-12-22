"""RADIUS secret rotation (#271): eligibility, order, verification, revert, recovery, jobs and secrecy."""

from __future__ import annotations

import asyncio
import datetime
import json
import logging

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
    NasManagement,
    NasSecretRotation,
)
from app.services import ansible_engine, credential_rotation, radius_secret_rotation
from app.services.update_orders import naive_utc
from app.services.vault import get_vault

TOKEN = "an-token-0123456789abcdef0123456789"
SERVICE_PASSWORD = "Svc-Pass-77aa"
OLD_SECRET = "Old-Radius-Secret-00112233445566"
SERVERS = ["198.51.100.1", "198.51.100.2"]
AUDITS = [
    "credential_read",
    "radius_secret_rotation",
    "radius_secret_rotation_result",
    "credential_rotation_dry_run_request",
    "credential_rotation_confirm",
    "radius_secret_reveal",
    "radius_secret_resolve",
]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(CredentialRotationJob))
            await db.execute(delete(NasSecretRotation))
            await db.execute(delete(AutomationRun))
            await db.execute(delete(NasManagement))
            await db.execute(delete(CredentialProfile))
            await db.execute(delete(Module))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%") | Nas.nasname.like("radsw-%")))
            await db.execute(delete(NasCategory).where(NasCategory.name.like("rs-%")))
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
    monkeypatch.setenv("RADIUS_SERVER_ADDRESSES", " , ".join(SERVERS))
    monkeypatch.delenv("RADIUS_CLIENT_LIFETIME", raising=False)
    monkeypatch.setattr(ansible_engine, "container_state", lambda: "running")


@pytest.fixture
async def on(maker, env):
    async with maker() as db:
        for key in ("device_access", "credential_rotation"):
            db.add(Module(key=key, enabled=True, updated_by="t"))
        await db.commit()


async def seed(maker, *, nasname="192.0.2.10", model="ios", mgmt=True, profile=True, category=None) -> int:
    vault = get_vault()
    async with maker() as db:
        prof = None
        if profile:
            prof = (await db.execute(select(CredentialProfile).where(CredentialProfile.name == "rs"))).scalar_one_or_none()
            if prof is None:
                prof = CredentialProfile(name="rs", username_enc=vault.encrypt("svc"),
                                         password_enc=vault.encrypt(SERVICE_PASSWORD), updated_by="t")
                db.add(prof)
                await db.flush()
        nas = Nas(nasname=nasname, shortname=f"sw-{nasname[-2:]}", secret=OLD_SECRET, type="cisco",
                  category_id=category)
        db.add(nas)
        await db.flush()
        if mgmt:
            db.add(NasManagement(nas_id=nas.id, vendor="cisco", model=model, protocol="ssh",
                                 credential_profile_id=prof.id if prof else None, updated_by="t"))
        await db.commit()
        return nas.id


class Device:
    """Fake runner. The login of the service account works only while the device
    and ``nas.secret`` hold the same value, like the real RADIUS login."""

    def __init__(self, loop, maker, secret=OLD_SECRET):
        self.loop, self.maker = loop, maker
        self.secret = secret
        self.set_mode = "ok"  # ok | not_applied | garbled | refused | unreachable | partial | unconfirmed | unknown
        self.failing_checks = 0  # the next N checks fail as if the device did not answer
        self.calls: list[dict] = []
        self.events: list[str] = []
        self.at_set: dict = {}

    def _db(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def _read(self):
        async def read():
            async with self.maker() as db:
                nas = (await db.execute(select(Nas).where(Nas.nasname.like("192.0.2.%")))).scalars().first()
                row = (await db.execute(select(NasSecretRotation))).scalars().first()
                return {
                    "nas_secret": nas.secret,
                    "state": row.state if row else None,
                    "pending": bool(row and row.pending_secret_enc),
                    "previous": bool(row and row.previous_secret_enc),
                }
        return self._db(read())

    def __call__(self, payload, timeout):
        self.calls.append(json.loads(json.dumps(payload)))
        action = payload["extravars"]["zr_action"]
        host = payload["hosts"][0]
        name = host["name"]
        new = host["radius"]["new_secret"]
        # A careless device echoes secrets in its output and message.
        leak = f"debug new={new} dev={self.secret} svc={host['password']}"

        def answer(status, summary=None, msg=None):
            body = {"status": status, "msg": json.dumps(summary) if summary is not None else (msg or leak)}
            return {"run_id": payload["run_id"], "status": "successful" if status == "ok" else "failed",
                    "rc": 0, "hosts": {name: body}, "output": leak}

        if action == "set":
            self.events.append("set")
            self.at_set = self._read()
            if self.set_mode == "unreachable":
                return answer("unreachable", msg=f"no route {new}")
            if self.set_mode == "partial":
                self.secret = "mixed-on-the-device"
                return answer("ok", {"action": "set", "ok": False,
                                     "servers_changed": payload["extravars"]["zr_radius_servers"][:1],
                                     "reason": "command rejected"})
            if self.set_mode == "unknown":
                return answer("ok", {"action": "set", "ok": False, "all_changed": False, "unknown": True,
                                     "servers_changed": [], "reason": "no answer to the key change"})
            if self.set_mode == "refused":
                return answer("ok", {"action": "set", "ok": False, "servers_changed": [], "reason": "not confirmed"})
            if self.set_mode == "unconfirmed":
                # Every key changed, then the session broke (#306).
                self.secret = new
                return answer("ok", {"action": "set", "ok": False, "all_changed": True,
                                     "servers_changed": payload["extravars"]["zr_radius_servers"],
                                     "reason": "key changed, but saving or reading the configuration failed"})
            if self.set_mode == "ok":
                self.secret = new
            elif self.set_mode == "garbled":
                self.secret = "garbled-on-the-device"
            return answer("ok", {"action": "set", "ok": True,
                                 "servers_changed": payload["extravars"]["zr_radius_servers"], "reason": None})
        self.events.append("check")
        if self.failing_checks:
            self.failing_checks -= 1
            return answer("unreachable", msg="timed out")
        works = self.secret == self._read()["nas_secret"]
        return answer("ok", {"action": "check", "ok": works,
                             "servers_found": payload["extravars"]["zr_radius_servers"] if works else [],
                             "reason": None if works else "no RADIUS entry for the ZeroRadius servers"})

    @property
    def actions(self):
        return [c["extravars"]["zr_action"] for c in self.calls]


@pytest.fixture
async def device(maker):
    return Device(asyncio.get_running_loop(), maker)


class Waits:
    def __init__(self, device=None):
        self.values: list[float] = []
        self.device = device

    async def __call__(self, seconds):
        self.values.append(seconds)
        if self.device is not None:
            self.device.events.append("wait")


@pytest.fixture
def waits(device):
    return Waits(device)


async def rotate(maker, nas_id, device, waits):
    async with maker() as db:
        return await radius_secret_rotation.rotate_nas(db, nas_id, actor="test_superadmin", runner=device, sleep=waits)


async def check(maker, nas_id, device):
    async with maker() as db:
        return await radius_secret_rotation.check_nas(db, nas_id, actor="test_superadmin", runner=device)


async def nas_secret(maker, nas_id):
    async with maker() as db:
        return (await db.get(Nas, nas_id)).secret


async def row_of(maker, nas_id):
    async with maker() as db:
        return await db.get(NasSecretRotation, nas_id)


# ── Eligibility ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("case,reason", [
    ("cidr", "range or a hostname"),
    ("hostname", "range or a hostname"),
    ("no_mgmt", "No management data"),
    ("no_profile", "No management data"),
    ("platform", "Unsupported platform"),
    ("no_servers", "RADIUS_SERVER_ADDRESSES is not set"),
])
async def test_a_nas_that_is_not_eligible_is_refused_with_a_reason_and_never_contacted(
        maker, on, device, waits, monkeypatch, case, reason):
    kwargs = {
        "cidr": {"nasname": "192.0.2.0/24"},
        "hostname": {"nasname": "radsw-host.example"},
        "no_mgmt": {"mgmt": False},
        "no_profile": {"profile": False},
        "platform": {"model": "other"},
        "no_servers": {},
    }[case]
    nas = await seed(maker, **kwargs)
    if case == "no_servers":
        monkeypatch.setenv("RADIUS_SERVER_ADDRESSES", "")

    dry = await check(maker, nas, device)
    done = await rotate(maker, nas, device, waits)

    for result in (dry, done):
        assert result["status"] == "failed" and reason in result["msg"]
    assert device.calls == [] and waits.values == []
    assert await nas_secret(maker, nas) == OLD_SECRET
    assert await row_of(maker, nas) is None


async def test_the_list_says_which_nas_are_eligible_and_why_not(async_client, auditor_token, readonly_token, maker, on):
    ok = await seed(maker)
    cidr = await seed(maker, nasname="192.0.2.0/24")

    resp = await async_client.get("/credential-rotation/radius-secrets", headers=auth(auditor_token))
    denied = await async_client.get("/credential-rotation/radius-secrets", headers=auth(readonly_token))

    assert resp.status_code == 200 and denied.status_code == 403
    by_id = {r["nas_id"]: r for r in resp.json()}
    assert by_id[ok]["eligible"] is True and by_id[ok]["reason"] is None and by_id[ok]["state"] == "none"
    assert by_id[cidr]["eligible"] is False and "range or a hostname" in by_id[cidr]["reason"]


# ── Order, verification and revert ────────────────────────────────────────────


async def test_the_rotation_stores_both_secrets_first_then_changes_both_sides_waits_and_verifies(maker, on, device, waits):
    nas = await seed(maker)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "rotated"
    # Stored (encrypted) and committed before the device was contacted; nas.secret not touched yet.
    assert device.at_set == {"nas_secret": OLD_SECRET, "state": "rotating", "pending": True, "previous": True}
    assert device.events == ["set", "wait", "check"] and waits.values == [90]
    new = await nas_secret(maker, nas)
    assert new != OLD_SECRET and len(new) == 32 and new.isalnum() and device.secret == new
    row = await row_of(maker, nas)
    assert row.state == "done" and row.pending_secret_enc is None and row.previous_secret_enc is None
    assert row.last_rotated_at is not None and row.last_error is None


async def test_the_runner_receives_the_servers_and_the_new_secret_only_for_set(maker, on, device, waits):
    nas = await seed(maker)

    await rotate(maker, nas, device, waits)

    new = await nas_secret(maker, nas)
    first, second = device.calls
    assert first["playbook"] == second["playbook"] == "zr_radius_secret"
    assert first["extravars"] == {"zr_action": "set", "zr_radius_servers": SERVERS}
    assert second["extravars"] == {"zr_action": "check", "zr_radius_servers": SERVERS}
    assert first["hosts"][0]["radius"] == {"new_secret": new}
    assert second["hosts"][0]["radius"] == {"new_secret": None}
    assert "account" not in first["hosts"][0]


async def test_the_wait_follows_the_client_lifetime(maker, on, device, waits, monkeypatch):
    monkeypatch.setenv("RADIUS_CLIENT_LIFETIME", "120")
    nas = await seed(maker)

    await rotate(maker, nas, device, waits)

    assert waits.values == [150]


async def test_a_failed_verification_restores_the_previous_secret_and_confirms_it(maker, on, device, waits):
    device.set_mode = "not_applied"  # the device kept the old secret
    nas = await seed(maker)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "reverted"
    assert await nas_secret(maker, nas) == OLD_SECRET
    # Verification, one retry after VERIFY_RETRY_SECONDS, then the revert and its check.
    assert device.events == ["set", "wait", "check", "wait", "check", "wait", "check"]
    assert waits.values == [90, 15, 90]
    row = await row_of(maker, nas)
    assert row.state == "reverted" and row.pending_secret_enc is None and row.previous_secret_enc is None
    assert "no RADIUS entry" in row.last_error


async def test_when_the_previous_secret_does_not_work_either_the_nas_is_marked_manual(maker, on, device, waits):
    device.set_mode = "garbled"
    nas = await seed(maker)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "manual"
    assert await nas_secret(maker, nas) == OLD_SECRET
    row = await row_of(maker, nas)
    assert row.state == "manual" and "did not work either" in row.last_error


async def test_a_refused_set_leaves_nas_secret_alone_and_is_failed_when_the_device_still_answers(maker, on, device, waits):
    device.set_mode = "refused"
    nas = await seed(maker)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "failed" and "not confirmed" in result["msg"]
    assert await nas_secret(maker, nas) == OLD_SECRET
    assert device.actions == ["set", "check"] and waits.values == []
    row = await row_of(maker, nas)
    assert row.state == "failed" and row.pending_secret_enc is None


async def test_a_refused_set_on_a_device_that_no_longer_logs_in_is_manual(maker, on, device, waits):
    device.set_mode = "refused"
    device.secret = "somebody-changed-it"
    nas = await seed(maker)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "manual"
    assert await nas_secret(maker, nas) == OLD_SECRET
    assert (await row_of(maker, nas)).state == "manual"


async def test_regression_a_device_that_took_the_new_key_is_verified_with_it_even_if_the_set_failed(
        maker, on, device, waits):
    device.set_mode = "unconfirmed"
    nas = await seed(maker)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "rotated" and "saving or reading" in result["msg"]
    assert device.events == ["set", "wait", "check"]
    assert await nas_secret(maker, nas) == device.secret != OLD_SECRET
    row = await row_of(maker, nas)
    assert row.state == "done" and row.last_rotated_at is not None and row.pending_secret_enc is None
    assert "saving or reading" in row.last_error  # the operator must check it was saved


async def test_an_unanswered_key_change_goes_to_manual_review_and_keeps_both_secrets(maker, on, device, waits):
    # The login could still work through the second RADIUS server: it proves nothing here.
    device.set_mode = "unknown"
    nas = await seed(maker)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "manual" and "no answer" in result["msg"]
    assert await nas_secret(maker, nas) == OLD_SECRET
    row = await row_of(maker, nas)
    assert row.state == "manual" and row.pending_secret_enc and row.previous_secret_enc


async def test_an_unreachable_device_is_treated_as_a_failed_set(maker, on, device, waits):
    device.set_mode = "unreachable"
    nas = await seed(maker)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "failed"
    assert await nas_secret(maker, nas) == OLD_SECRET


async def test_a_rotation_is_audited_without_the_secret(maker, on, device, waits):
    nas = await seed(maker)

    await rotate(maker, nas, device, waits)

    new = await nas_secret(maker, nas)
    async with maker() as db:
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "radius_secret_rotation"))).scalars().all()
    assert len(audits) == 1 and audits[0].target_user == "sw-10"
    assert OLD_SECRET not in json.dumps(str(audits[0].new_value)) and new not in json.dumps(str(audits[0].new_value))


# ── Restart recovery ──────────────────────────────────────────────────────────


async def leave(maker, nas_id, state, *, nas_has, device_has, device):
    """A restart left the NAS in ``state`` with the new secret NEW stored."""
    vault = get_vault()
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    new = "N" * 32
    async with maker() as db:
        nas = await db.get(Nas, nas_id)
        nas.secret = new if nas_has == "new" else OLD_SECRET
        db.add(NasSecretRotation(nas_id=nas_id, state=state, pending_secret_enc=vault.encrypt(new),
                                 previous_secret_enc=vault.encrypt(OLD_SECRET), created_at=now, updated_at=now))
        await db.commit()
    device.secret = new if device_has == "new" else (OLD_SECRET if device_has == "old" else "other")


@pytest.mark.parametrize("state,nas_has,device_has,status,waited", [
    ("rotating", "old", "old", "failed", 0),
    ("rotating", "old", "other", "manual", 0),
    ("verifying", "new", "new", "rotated", 1),
    ("verifying", "new", "old", "reverted", 3),
    ("verifying", "new", "other", "manual", 3),
    # The restart came while the previous secret was being verified again.
    ("verifying", "old", "old", "reverted", 1),
    ("verifying", "old", "other", "manual", 1),
])
async def test_a_nas_left_in_flight_by_a_restart_is_decided_with_check(
        maker, on, device, waits, state, nas_has, device_has, status, waited):
    nas = await seed(maker)
    await leave(maker, nas, state, nas_has=nas_has, device_has=device_has, device=device)

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == status
    assert "set" not in device.actions and device.actions.count("check") >= 1
    assert len(waits.values) == waited
    expected_secret = "N" * 32 if status == "rotated" else OLD_SECRET
    assert await nas_secret(maker, nas) == expected_secret
    row = await row_of(maker, nas)
    assert row.state == {"failed": "failed", "manual": "manual", "rotated": "done", "reverted": "reverted"}[status]


# ── Jobs ──────────────────────────────────────────────────────────────────────


async def no_sleep(_):
    return None


async def run_jobs(maker, device):
    while await credential_rotation.run_next_job(maker, runner=device, sleep=no_sleep):
        pass


async def post_job(client, token, **body):
    return await client.post("/credential-rotation/jobs", json=body, headers=auth(token))


async def test_a_radius_secret_dry_run_keeps_its_target_through_the_confirmation(
        async_client, superadmin_token, maker, on, device):
    nas = await seed(maker)
    cidr = await seed(maker, nasname="192.0.2.0/24")

    created = await post_job(async_client, superadmin_token, scope="all", target="radius_secret", rate_seconds=0)
    assert created.status_code == 201 and created.json()["target"] == "radius_secret"
    await run_jobs(maker, device)
    dry = (await async_client.get(f"/credential-rotation/jobs/{created.json()['id']}", headers=auth(superadmin_token))).json()
    assert {r["nas_id"]: r["status"] for r in dry["results"]} == {nas: "passed", cidr: "failed"}
    assert device.actions == ["check"] and await nas_secret(maker, nas) == OLD_SECRET

    confirmed = await async_client.post(f"/credential-rotation/jobs/{dry['id']}/confirm", headers=auth(superadmin_token))
    assert confirmed.status_code == 201 and confirmed.json()["target"] == "radius_secret"
    assert confirmed.json()["kind"] == "rotate" and confirmed.json()["nas_ids"] == [nas]
    await run_jobs(maker, device)
    async with maker() as db:
        rotated = await db.get(CredentialRotationJob, confirmed.json()["id"])
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "radius_secret_rotation_result"))).scalars().all()
    assert [r["status"] for r in rotated.results] == ["rotated"]
    assert await nas_secret(maker, nas) != OLD_SECRET and device.actions == ["check", "set", "check"]
    assert len(audits) == 1


async def test_a_job_without_target_is_still_a_local_account_job(async_client, superadmin_token, maker, on):
    await seed(maker)

    created = await post_job(async_client, superadmin_token, scope="all")

    assert created.status_code == 201 and created.json()["target"] == "local_account"
    async with maker() as db:
        assert (await db.get(CredentialRotationJob, created.json()["id"])).target == "local_account"


async def test_a_bad_target_is_rejected(async_client, superadmin_token, maker, on):
    await seed(maker)

    assert (await post_job(async_client, superadmin_token, scope="all", target="root")).status_code == 422


async def test_radius_secret_jobs_are_superadmin_only_and_primary_only(
        async_client, admin_token, superadmin_token, maker, on, monkeypatch):
    nas = await seed(maker)

    assert (await post_job(async_client, admin_token, scope="all", target="radius_secret")).status_code == 403
    monkeypatch.setenv("NODE_ROLE", "replica")
    resp = await post_job(async_client, superadmin_token, scope="all", target="radius_secret")

    assert resp.status_code == 409
    async with maker() as db:
        assert (await db.execute(select(CredentialRotationJob))).first() is None
    assert nas


async def test_the_due_scan_stays_local_account_only(maker, on):
    await seed(maker)

    assert await credential_rotation.scan_due(maker) is None


# ── Secrets never leak ────────────────────────────────────────────────────────


async def test_no_radius_secret_reaches_runs_jobs_lists_audit_or_logs(
        async_client, superadmin_token, auditor_token, maker, on, device, waits, caplog):
    caplog.set_level(logging.DEBUG)
    nas = await seed(maker)

    # A rotation through the jobs, then one that is reverted.
    dry = (await post_job(async_client, superadmin_token, scope="all", target="radius_secret", rate_seconds=0)).json()
    await run_jobs(maker, device)
    job = (await async_client.post(f"/credential-rotation/jobs/{dry['id']}/confirm", headers=auth(superadmin_token))).json()
    await run_jobs(maker, device)
    second = await nas_secret(maker, nas)
    device.set_mode = "not_applied"
    reverted = await rotate(maker, nas, device, waits)

    assert reverted["status"] == "reverted" and await nas_secret(maker, nas) == second
    tried = [c["hosts"][0]["radius"]["new_secret"] for c in device.calls if c["extravars"]["zr_action"] == "set"]
    assert len(tried) == 2 and second == tried[0] and tried[1] != second
    async with maker() as db:
        row = await db.get(NasSecretRotation, nas)
        runs = (await db.execute(select(AutomationRun))).scalars().all()
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action.in_(AUDITS)))).scalars().all()
    blob = json.dumps({
        "row": [row.pending_secret_enc, row.previous_secret_enc, row.last_error],
        "runs": [[r.output, r.host_results, r.purpose, r.error] for r in runs],
        "audits": [[a.target_user, str(a.old_value), str(a.new_value)] for a in audits],
        "job": (await async_client.get(f"/credential-rotation/jobs/{job['id']}", headers=auth(superadmin_token))).json(),
        "jobs": (await async_client.get("/credential-rotation/jobs", headers=auth(auditor_token))).json(),
        "list": (await async_client.get("/credential-rotation/radius-secrets", headers=auth(auditor_token))).json(),
        "logs": [r.getMessage() for r in caplog.records if r.name.startswith("app")],
    }, default=str)
    assert len(runs) == 7 and "********" in blob  # the failed verification is retried once
    for secret in (OLD_SECRET, *tried, SERVICE_PASSWORD):
        assert secret not in blob


# ── Verifier findings ─────────────────────────────────────────────────────────


async def test_a_nas_in_manual_review_is_never_rotated_again_and_keeps_its_secrets(maker, on, device, waits):
    nas = await seed(maker)
    await leave(maker, nas, "manual", nas_has="old", device_has="other", device=device)
    before = await row_of(maker, nas)

    result = await rotate(maker, nas, device, waits)
    dry = await check(maker, nas, device)

    assert result["status"] == "failed" and "manual review" in result["msg"]
    assert dry["status"] == "failed" and "manual review" in dry["msg"]
    assert device.calls == []
    after = await row_of(maker, nas)
    assert (after.state, after.pending_secret_enc, after.previous_secret_enc) == (
        "manual", before.pending_secret_enc, before.previous_secret_enc)


async def test_the_list_says_a_nas_needs_manual_review(async_client, admin_token, maker, on, device):
    nas = await seed(maker)
    await leave(maker, nas, "manual", nas_has="old", device_has="other", device=device)

    items = (await async_client.get("/credential-rotation/radius-secrets", headers=auth(admin_token))).json()

    item = [i for i in items if i["nas_id"] == nas][0]
    assert item["eligible"] is False and "manual review" in item["reason"]


async def test_a_superadmin_reveals_the_candidate_secrets_of_a_nas_in_manual_review(
        async_client, superadmin_token, admin_token, maker, on, device):
    nas = await seed(maker)
    await leave(maker, nas, "manual", nas_has="old", device_has="other", device=device)

    denied = await async_client.post(f"/credential-rotation/radius-secrets/{nas}/reveal", headers=auth(admin_token))
    resp = await async_client.post(f"/credential-rotation/radius-secrets/{nas}/reveal", headers=auth(superadmin_token))

    assert denied.status_code == 403
    assert resp.status_code == 200 and resp.headers["cache-control"] == "no-store"
    assert resp.json() == {"nas_id": nas, "current": OLD_SECRET, "new": "N" * 32, "previous": OLD_SECRET}
    async with maker() as db:
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "radius_secret_reveal"))).scalars().all()
    assert len(audits) == 1 and OLD_SECRET not in str(audits[0].new_value) and "N" * 32 not in str(audits[0].new_value)


async def test_revealing_or_resolving_a_nas_that_is_not_in_manual_review_is_refused(async_client, superadmin_token, maker, on):
    nas = await seed(maker)

    reveal = await async_client.post(f"/credential-rotation/radius-secrets/{nas}/reveal", headers=auth(superadmin_token))
    resolve = await async_client.post(f"/credential-rotation/radius-secrets/{nas}/resolve",
                                      json={"outcome": "new"}, headers=auth(superadmin_token))

    assert reveal.status_code == 409 and resolve.status_code == 409


@pytest.mark.parametrize("outcome,state", [("new", "done"), ("previous", "reverted")])
async def test_resolving_a_manual_review_records_the_outcome_clears_the_secrets_and_allows_rotations_again(
        async_client, superadmin_token, maker, on, device, waits, outcome, state):
    nas = await seed(maker)
    await leave(maker, nas, "manual", nas_has="old", device_has="old", device=device)
    before = (await row_of(maker, nas)).updated_at

    resp = await async_client.post(f"/credential-rotation/radius-secrets/{nas}/resolve",
                                   json={"outcome": outcome}, headers=auth(superadmin_token))

    assert resp.status_code == 200 and resp.json() == {"nas_id": nas, "state": state}
    row = await row_of(maker, nas)
    assert (row.state, row.pending_secret_enc, row.previous_secret_enc, row.last_error) == (state, None, None, None)
    assert row.updated_at > before
    assert (row.last_rotated_at is not None) == (outcome == "new")
    async with maker() as db:
        audits = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "radius_secret_resolve"))).scalars().all()
    assert len(audits) == 1 and outcome in str(audits[0].new_value)
    assert "N" * 32 not in str(audits[0].new_value) and OLD_SECRET not in str(audits[0].new_value)
    assert (await rotate(maker, nas, device, waits))["status"] == "rotated"


@pytest.mark.parametrize("body", [None, {}, {"outcome": "none"}])
async def test_resolving_without_a_valid_outcome_is_refused_and_changes_nothing(
        async_client, superadmin_token, maker, on, device, body):
    nas = await seed(maker)
    await leave(maker, nas, "manual", nas_has="old", device_has="old", device=device)

    resp = await async_client.post(f"/credential-rotation/radius-secrets/{nas}/resolve",
                                   json=body, headers=auth(superadmin_token))

    assert resp.status_code == 422
    row = await row_of(maker, nas)
    assert row.state == "manual" and row.pending_secret_enc and row.previous_secret_enc


async def test_a_verification_that_times_out_once_is_retried_before_reverting(maker, on, device, waits):
    nas = await seed(maker)
    device.failing_checks = 1

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "rotated"
    assert device.actions == ["set", "check", "check"]
    assert await nas_secret(maker, nas) == device.secret != OLD_SECRET


async def test_a_partly_applied_change_goes_to_manual_review_with_both_secrets_kept(maker, on, device, waits):
    nas = await seed(maker)
    device.set_mode = "partial"

    result = await rotate(maker, nas, device, waits)

    assert result["status"] == "manual"
    assert device.actions == ["set"]
    assert await nas_secret(maker, nas) == OLD_SECRET
    row = await row_of(maker, nas)
    assert row.state == "manual" and row.pending_secret_enc and row.previous_secret_enc
