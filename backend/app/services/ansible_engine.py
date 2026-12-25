"""
Automation engine (#274): run Ansible playbooks against the registered NAS.

The engine belongs to the ``credential_rotation`` module. Ansible runs in its
own container (compose profile ``netdevops``) that serves a small HTTP API.
While the module is enabled the primary's worker starts that container and
executes the pending runs one at a time: it builds the inventory from
``nas_management``, decrypts the credentials of the targets (one audited read
per run) and sends them in the body of the request to the runner. They are
never stored, logged, audited or returned: the run record holds the host
results and the output with every secret masked.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import urllib.error
import urllib.request
import uuid
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import AutomationRun, CredentialProfile, Nas, NasManagement
from app.services import ssh_host_keys
from app.services.audit import log_audit
from app.services.device_access import (
    CredentialsUnavailable,
    effective_mgmt_ip,
    effective_port,
    resolve_credentials,
)
from app.services.update_orders import naive_utc

logger = logging.getLogger(__name__)

TOKEN_ENV = "ANSIBLE_API_TOKEN"
TOKEN_HEADER = "X-ZR-Ansible-Token"
CONTAINER_NAME = os.getenv("ANSIBLE_CONTAINER", "radius-ansible")
RUNNER_PORT = 8890
# A runner that does not check SSH host keys (#389) does not serve this path, so
# an image older than the backend never connects unverified.
RUNS_PATH = "/v2/runs"
DOCKER_TIMEOUT = 10
WORKER_INTERVAL_SECONDS = 5
# Docker is asked to bring a stopped container back every this many passes.
START_EVERY_PASSES = 12

PLAYBOOKS = frozenset({"zr_show_version", "zr_local_account", "zr_radius_secret"})
# Playbooks a superadmin may start from /automation; zr_local_account and
# zr_radius_secret run only through credential rotation, which supplies their data.
GENERIC_PLAYBOOKS = frozenset({"zr_show_version"})
PLATFORM_ORDER = ("ios", "nxos", "aoscx", "routeros", "moxa")  # as shown to the operator
PLATFORMS = frozenset(PLATFORM_ORDER)
UNSUPPORTED_MODEL = (
    f"Not supported by Automation and Credential rotation (supported: {', '.join(PLATFORM_ORDER)})"
)
RUN_TIMEOUT_SECONDS = 600
HTTP_MARGIN_SECONDS = 30
OUTPUT_LIMIT = 64 * 1024
# The runner executes one run at a time: a busy runner (HTTP 409) is waited for.
BUSY_RETRY_SECONDS = 5.0
BUSY_MAX_WAIT_SECONDS = 900.0
RUN_STATES = frozenset({"successful", "failed", "timeout", "error"})
HOST_STATES = frozenset({"ok", "changed", "failed", "unreachable", "skipped"})
MASK = "********"

Runner = Callable[[dict, int], dict]


def platform_of(model: Optional[str]) -> Optional[str]:
    """Engine platform of a NAS model, or None when the engine cannot drive it.

    New models are saved in lowercase (#305); older rows may still hold ``Moxa``.
    """
    platform = (model or "").strip().lower()
    return platform if platform in PLATFORMS else None


def api_token() -> str:
    return os.getenv(TOKEN_ENV, "").strip()


def runner_url() -> str:
    host = os.getenv("ANSIBLE_HOST", "ansible").strip() or "ansible"
    return f"http://{host}:{RUNNER_PORT}"


def host_name(nas_id: int) -> str:
    return f"nas-{nas_id}"


# ---------------------------------------------------------------------------
# Container
# ---------------------------------------------------------------------------


def _container():
    import docker

    client = docker.from_env(timeout=DOCKER_TIMEOUT)
    return client.containers.get(CONTAINER_NAME)


def container_state() -> str:
    """running | stopped | missing | unknown (Docker unreachable)."""
    import docker

    try:
        container = _container()
    except docker.errors.NotFound:
        return "missing"
    except Exception:  # Docker socket missing or not answering
        return "unknown"
    return "running" if container.status == "running" else "stopped"


def ansible_problem() -> Optional[str]:
    """Why the automation engine cannot run, or None."""
    if not api_token():
        return f"{TOKEN_ENV} is not set"
    state = container_state()
    if state == "missing":
        return "The automation engine is not installed: start the stack with the netdevops profile"
    if state == "unknown":
        return "Cannot reach Docker to manage the automation engine"
    return None


def start_container() -> None:
    container = _container()
    if container.status != "running":
        container.start()
        logger.info("Automation: runner container started.")


def stop_container() -> None:
    import docker

    try:
        container = _container()
    except docker.errors.NotFound:
        return
    if container.status == "running":
        container.stop(timeout=20)
        logger.info("Automation: runner container stopped.")


# ---------------------------------------------------------------------------
# Runner HTTP client
# ---------------------------------------------------------------------------


def post_run(payload: dict, timeout: int) -> dict:
    """POST one run to the runner and return its JSON answer (blocking)."""
    request = urllib.request.Request(
        f"{runner_url()}{RUNS_PATH}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", TOKEN_HEADER: api_token()},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310 (fixed URL)
        return json.loads(resp.read().decode())


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------


def mask(text: Optional[str], secrets: list[str]) -> Optional[str]:
    """Replace every secret in ``text``, longest first."""
    if text is None:
        return None
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, MASK)
    return text


# ---------------------------------------------------------------------------
# Executing a run
# ---------------------------------------------------------------------------


def _short_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
        return "The automation engine is older than the backend: rebuild its image"
    if isinstance(exc, urllib.error.HTTPError):
        return f"The automation engine answered HTTP {exc.code}"
    if isinstance(exc, TimeoutError):
        return "The automation engine did not answer in time"
    return "The automation engine is unreachable"


async def _finish(db: AsyncSession, run: AutomationRun, state: str, **fields: Any) -> None:
    run.state = state
    run.finished_at = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    for key, value in fields.items():
        setattr(run, key, value)
    await db.commit()


async def fail_interrupted(db: AsyncSession) -> int:
    """Runs left ``running`` by a restart can never finish: mark them failed."""
    rows = (
        await db.execute(select(AutomationRun).where(AutomationRun.state == "running"))
    ).scalars().all()
    for run in rows:
        await _finish(db, run, "error", error="Interrupted by a restart of the backend")
    return len(rows)


async def run_once(db: AsyncSession, *, runner: Runner = post_run) -> bool:
    """Execute the oldest pending run. Returns False when none is waiting."""
    run = (
        await db.execute(
            select(AutomationRun)
            .where(AutomationRun.state == "pending")
            .order_by(AutomationRun.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if run is None:
        return False

    run.state = "running"
    run.started_at = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    await db.commit()
    await _execute_guarded(db, run, runner)
    return True


async def _execute_guarded(db: AsyncSession, run: AutomationRun, runner: Runner, **kwargs: Any) -> None:
    try:
        await _execute(db, run, runner, **kwargs)
    except ssh_host_keys.StoreUnreadable:
        logger.error("Automation: run %s: the SSH host keys cannot be read", run.id)
        await db.rollback()
        await _finish(db, run, "error", error=ssh_host_keys.STORE_UNREADABLE)
    except Exception as exc:  # never leave a run "running" and never echo the cause
        logger.error("Automation: run %s could not be executed: %s", run.id, type(exc).__name__)
        await db.rollback()
        await _finish(db, run, "error", error="The run could not be prepared")


async def run_playbook(
    db: AsyncSession,
    *,
    playbook: str,
    nas_ids: list[int],
    purpose: str,
    requested_by: str,
    extravars: Optional[dict] = None,
    host_accounts: Optional[dict[int, dict]] = None,
    host_radius: Optional[dict[int, dict]] = None,
    extra_secrets: tuple[str, ...] = (),
    runner: Runner = post_run,
) -> AutomationRun:
    """Record and execute one run right now; return it with its host results.

    ``host_accounts`` maps a NAS id to the ``account`` object sent with its
    host; ``host_radius`` does the same for the ``radius`` object (#271). Every secret of the run (host credentials, the new local password and
    ``extra_secrets``) is masked in the stored output and host messages.
    """
    if playbook not in PLAYBOOKS:
        raise ValueError(f"Unknown playbook: {playbook[:64]}")
    now = naive_utc(datetime.datetime.now(datetime.timezone.utc))
    run = AutomationRun(
        run_uuid=str(uuid.uuid4()),
        playbook=playbook,
        purpose=purpose[:200],
        requested_by=requested_by,
        state="running",
        target_nas_ids=list(nas_ids),
        created_at=now,
        started_at=now,
    )
    db.add(run)
    await db.commit()
    await _execute_guarded(
        db,
        run,
        runner,
        extravars=extravars,
        host_accounts=host_accounts,
        host_radius=host_radius,
        extra_secrets=extra_secrets,
    )
    await db.refresh(run)
    return run


async def _post_when_free(runner: Runner, payload: dict, timeout: int) -> dict:
    waited = 0.0
    while True:
        try:
            return await asyncio.to_thread(runner, payload, timeout)
        except urllib.error.HTTPError as exc:
            if exc.code != 409 or waited >= BUSY_MAX_WAIT_SECONDS:
                raise
            await asyncio.sleep(BUSY_RETRY_SECONDS)
            waited += BUSY_RETRY_SECONDS


async def _execute(
    db: AsyncSession,
    run: AutomationRun,
    runner: Runner,
    *,
    extravars: Optional[dict] = None,
    host_accounts: Optional[dict[int, dict]] = None,
    host_radius: Optional[dict[int, dict]] = None,
    extra_secrets: tuple[str, ...] = (),
) -> None:
    # Inventory: a host the engine cannot drive is recorded, not sent.
    results: dict[int, dict] = {}
    unavailable: Optional[str] = None  # why a RADIUS user could not be used (#303)
    hosts: list[dict] = []
    secrets: list[str] = [x for x in extra_secrets if x]
    for nas_id in run.target_nas_ids:
        nas = await db.get(Nas, nas_id)
        mgmt = await db.get(NasManagement, nas_id)
        entry = {"nas_id": nas_id, "name": nas.shortname or nas.nasname if nas else host_name(nas_id)}
        results[nas_id] = entry
        profile = (
            await db.get(CredentialProfile, mgmt.credential_profile_id)
            if mgmt is not None and mgmt.credential_profile_id is not None
            else None
        )
        ip = effective_mgmt_ip(nas, mgmt) if nas is not None else None
        if nas is None or mgmt is None or profile is None or ip is None:
            entry.update(status="skipped", msg="no management data")
        elif platform_of(mgmt.model) is None:
            entry.update(status="skipped", msg="unsupported platform")
        else:
            try:
                key = await ssh_host_keys.stored(db, nas_id)
            except Exception:
                raise ssh_host_keys.StoreUnreadable from None
            try:
                creds = await resolve_credentials(db, profile)
            except CredentialsUnavailable as exc:
                unavailable = unavailable or str(exc)
                entry.update(status="skipped", msg=str(exc))
                continue
            password, enable = creds.password, creds.enable_secret
            secrets += [password] + ([enable] if enable else [])
            host = {
                "name": host_name(nas_id),
                "host": ip,
                "port": effective_port(mgmt),
                "platform": platform_of(mgmt.model),
                "username": creds.username,
                "password": password,
                "enable_secret": enable,
                # None: trust the first key the device offers (#389).
                "host_key": {"key_type": key.key_type, "public_key": key.public_key} if key else None,
            }
            account = (host_accounts or {}).get(nas_id)
            if account is not None:
                host["account"] = account
                if account.get("new_password"):
                    secrets.append(account["new_password"])
            radius = (host_radius or {}).get(nas_id)
            if radius is not None:
                host["radius"] = radius
                if radius.get("new_secret"):
                    secrets.append(radius["new_secret"])
            hosts.append(host)
    if hosts:
        await log_audit(
            db,
            admin_user=run.requested_by,
            action="credential_read",
            table_affected="credential_profiles",
            target_user=f"automation run {run.run_uuid}",
            new_value={"nas_count": len(hosts), "purpose": f"automation run: {run.playbook}"},
            commit=False,
        )
        await db.commit()

    def _record(**fields: Any) -> dict:
        return {
            "host_results": [results[i] for i in run.target_nas_ids],
            **fields,
        }

    if not hosts:
        await _finish(db, run, "failed", error=unavailable or "No target supports the automation engine",
                      **_record())
        return

    payload = {
        "run_id": run.run_uuid,
        "playbook": run.playbook,
        "extravars": dict(extravars or {}),
        "timeout_seconds": RUN_TIMEOUT_SECONDS,
        "hosts": hosts,
    }
    try:
        answer = await _post_when_free(runner, payload, RUN_TIMEOUT_SECONDS + HTTP_MARGIN_SECONDS)
    except Exception as exc:
        await _finish(db, run, "error", error=_short_error(exc), **_record())
        return
    finally:
        payload.clear()
        hosts.clear()

    state = answer.get("status") if isinstance(answer, dict) else None
    if state not in RUN_STATES:
        await _finish(db, run, "error", error="The automation engine sent an invalid answer",
                      **_record())
        return
    await db.commit()  # the host keys are recorded in a session of their own
    reported = answer.get("hosts") if isinstance(answer.get("hosts"), dict) else {}
    for nas_id, entry in results.items():
        item = reported.get(host_name(nas_id))
        if entry.get("status") == "skipped" or not isinstance(item, dict):
            continue
        status = item.get("status")
        entry["status"] = status if status in HOST_STATES else "failed"
        entry["msg"] = mask(str(item.get("msg") or ""), secrets)[:500]
        refused = await _host_key_refusal(db, nas_id, item.get("host_key"))
        # Only the runner knows whether it refused the key. When it did not, the
        # work was done: a key stored meanwhile must not turn it into a failure.
        if refused and entry["status"] == "failed" and entry["msg"].startswith(ssh_host_keys.CHANGED_PREFIX):
            entry["msg"] = refused
    output = mask(str(answer.get("output") or ""), secrets)[:OUTPUT_LIMIT]
    await _finish(db, run, state, output=output, **_record())
    return


async def _host_key_refusal(db: AsyncSession, nas_id: int, offered: Any) -> Optional[str]:
    """Record the SSH host key a device offered (#389); why it was refused, or None.

    The device may already have been changed (a rotated password): nothing here
    may lose the result of the run, so it uses its own session. A key that is not
    recorded is offered again at the next connection.
    """
    if not isinstance(offered, dict):
        return None
    try:
        async with AsyncSession(db.bind, expire_on_commit=False) as own:
            nas = await own.get(Nas, nas_id)
            if nas is None:  # deleted during the run
                return None
            decision = await ssh_host_keys.offered(
                own, nas, str(offered.get("key_type")), str(offered.get("public_key"))
            )
            await own.commit()
    except Exception as exc:
        logger.warning("Automation: SSH host key of NAS %s not recorded: %s", nas_id, type(exc).__name__)
        return None
    return decision.reason


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


async def ansible_worker(
    *,
    execute: Callable[[], Awaitable[bool]],
    recover: Optional[Callable[[], Awaitable[Any]]] = None,
    start: Callable[[], None] = start_container,
    stop: Callable[[], None] = stop_container,
    interval: float = WORKER_INTERVAL_SECONDS,
) -> None:
    """Keep the runner up and execute pending runs until cancelled."""
    passes = 0
    try:
        if recover is not None:
            try:
                await recover()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Automation: could not recover interrupted runs: %s", exc)
        while True:
            try:
                if passes % START_EVERY_PASSES == 0:
                    await asyncio.to_thread(start)
                passes += 1
                while await execute():
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Docker not ready or the database busy: retry next pass.
                logger.warning("Automation: worker pass failed: %s", type(exc).__name__)
            await asyncio.sleep(interval)
    finally:
        try:
            await asyncio.to_thread(stop)
        except Exception as exc:
            logger.error("Automation: could not stop the runner: %s", exc)


async def _run_worker() -> None:
    from app.db.session import SessionLocal  # type: ignore[attr-defined]

    async def execute() -> bool:
        async with SessionLocal() as db:
            return await run_once(db)

    async def recover() -> None:
        async with SessionLocal() as db:
            await fail_interrupted(db)

    await ansible_worker(execute=execute, recover=recover)


async def _stop_when_disabled() -> None:
    await asyncio.to_thread(stop_container)


def _register() -> None:
    from app.services.modules import register_disabled_hook, register_worker

    register_worker("credential_rotation", _run_worker)
    register_disabled_hook("credential_rotation", _stop_when_disabled)


_register()
