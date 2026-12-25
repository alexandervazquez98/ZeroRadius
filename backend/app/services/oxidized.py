"""
Config backup module (#266): run Oxidized against the registered NAS.

Oxidized runs in its own container (compose profile ``netdevops``). While the
``config_backup`` module is enabled the primary's worker starts it, tells it
to reload its node list when the NAS change, and stops it when the module is
disabled. Oxidized reads the node list from ``/internal/oxidized/nodes`` and
reports each run to ``/internal/oxidized/events``, both authenticated with
``OXIDIZED_API_TOKEN`` and accepted only from the Oxidized container.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import hmac
import logging
import os
import socket
import urllib.error
import urllib.request
from typing import Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import CredentialProfile, Nas, NasManagement
from app.services.device_access import SOURCE_RADIUS, CredentialsUnavailable, resolve_credentials

logger = logging.getLogger(__name__)

TOKEN_ENV = "OXIDIZED_API_TOKEN"
CONTAINER_NAME = os.getenv("OXIDIZED_CONTAINER", "radius-oxidized")
RELOAD_URL = "http://oxidized:8888/reload?format=json"
NEXT_URL = "http://oxidized:8888/node/next/{name}?format=json"
WORKER_INTERVAL_SECONDS = 60
NODE_PREFIX = "nas-"
DOCKER_TIMEOUT = 10


# ---------------------------------------------------------------------------
# Access to the internal endpoints
# ---------------------------------------------------------------------------


def api_token() -> str:
    return os.getenv(TOKEN_ENV, "").strip()


def token_matches(given: Optional[str]) -> bool:
    expected = api_token()
    if not expected or not given:
        return False
    return hmac.compare_digest(expected.encode(), given.encode())


def oxidized_addresses() -> set[str]:
    """Addresses of the Oxidized container (``OXIDIZED_HOST``, default ``oxidized``)."""
    host = os.getenv("OXIDIZED_HOST", "oxidized")
    try:
        return {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return set()


def node_name(nas_id: int) -> str:
    return f"{NODE_PREFIX}{nas_id}"


def nas_id_of(name: str) -> Optional[int]:
    if not name.startswith(NODE_PREFIX):
        return None
    rest = name[len(NODE_PREFIX):]
    # ASCII digits only ("²" is a digit to str.isdigit) and within INT range.
    if not (rest.isascii() and rest.isdigit()) or len(rest) > 10:
        return None
    value = int(rest)
    return value if value <= 2**31 - 1 else None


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


def oxidized_problem() -> Optional[str]:
    """Why the config_backup module cannot be enabled, or None."""
    if not api_token():
        return f"{TOKEN_ENV} is not set"
    state = container_state()
    if state == "missing":
        return "Oxidized is not installed: start the stack with the netdevops profile"
    if state == "unknown":
        return "Cannot reach Docker to manage Oxidized"
    return None


def start_container() -> None:
    container = _container()
    if container.status != "running":
        container.start()
        logger.info("Config backup: Oxidized container started.")


def stop_container() -> None:
    import docker

    try:
        container = _container()
    except docker.errors.NotFound:
        return
    if container.status == "running":
        container.stop(timeout=20)
        logger.info("Config backup: Oxidized container stopped.")


def reload_nodes() -> None:
    with urllib.request.urlopen(RELOAD_URL, timeout=10) as resp:  # noqa: S310 (fixed URL)
        resp.read()


# Backups asked for from the panel (#357) and still without a result: NAS id ->
# naive UTC time. In memory, like the requests of #267: the backend is a single
# process, and Oxidized forgets its own queue when it restarts.
manual_requests: dict[int, datetime.datetime] = {}


def request_backup(nas_id: int) -> None:
    """Ask Oxidized to back up one node next (#267)."""
    url = NEXT_URL.format(name=node_name(nas_id))
    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 (fixed host)
        resp.read()


NOT_RUNNING = "Oxidized is not running"
NO_ANSWER = "Oxidized does not answer"
NOT_LOADED = "Oxidized has not loaded this NAS yet. Try again in a minute"


def request_error(exc: OSError) -> str:
    """Why ``request_backup`` failed: an HTTP error means an unknown node."""
    return NOT_LOADED if isinstance(exc, urllib.error.HTTPError) else NO_ANSWER


def backup_refusal(mgmt: Optional[NasManagement]) -> Optional[str]:
    """Why this NAS cannot be backed up, or None."""
    if mgmt is None or not mgmt.backup_enabled:
        return "Backup is off for this NAS"
    if mgmt.credential_profile_id is None:
        return "This NAS has no credential profile"
    return None


# ---------------------------------------------------------------------------
# Node list
# ---------------------------------------------------------------------------


def eligible_nodes():
    """NAS that Oxidized backs up: backup enabled and a credential profile."""
    return (
        select(Nas, NasManagement, CredentialProfile)
        .join(NasManagement, NasManagement.nas_id == Nas.id)
        .join(CredentialProfile, CredentialProfile.id == NasManagement.credential_profile_id)
        .where(NasManagement.backup_enabled.is_(True))
        .order_by(Nas.id)
    )


async def node_list_fingerprint(db: AsyncSession) -> str:
    """Changes whenever the node list would change.

    Vault passwords are not decrypted: saving a profile changes ``updated_at``.
    A RADIUS user changes on its own (#303), so its current state is hashed in.
    """
    rows = (await db.execute(eligible_nodes())).all()
    digest = hashlib.sha256()
    radius_profiles = {p.id: p for _, _, p in rows if p.source == SOURCE_RADIUS}
    for pid, profile in sorted(radius_profiles.items()):
        try:
            state = f"ok|{(await resolve_credentials(db, profile)).password}"
        except CredentialsUnavailable as exc:
            state = f"unavailable|{exc}"
        digest.update(f"{pid}|{state}\n".encode())
    for nas, mgmt, profile in rows:
        digest.update(
            f"{nas.id}|{nas.nasname}|{mgmt.updated_at}|{profile.id}|{profile.updated_at}\n".encode()
        )
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


async def oxidized_worker(
    *,
    fingerprint: Callable[[], Awaitable[str]],
    start: Callable[[], None] = start_container,
    stop: Callable[[], None] = stop_container,
    reload: Callable[[], None] = reload_nodes,
    housekeeping: Optional[Callable[[], Awaitable[None]]] = None,
    interval: float = WORKER_INTERVAL_SECONDS,
) -> None:
    """Keep Oxidized running and its node list current until cancelled."""
    last: Optional[str] = None
    try:
        while True:
            try:
                # Also brings back a container stopped by hand.
                await asyncio.to_thread(start)
                current = await fingerprint()
                if current != last:
                    await asyncio.to_thread(reload)
                    last = current
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Docker or Oxidized not ready, or the database busy: retry next pass.
                logger.warning("Config backup: node list reload failed: %s", exc)
            if housekeeping is not None:
                try:
                    await housekeeping()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Config backup: stale backup check failed: %s", exc)
            await asyncio.sleep(interval)
    finally:
        try:
            await asyncio.to_thread(stop)
        except Exception as exc:
            logger.error("Config backup: could not stop Oxidized: %s", exc)


def _session_fingerprint():
    from app.db.session import SessionLocal  # type: ignore[attr-defined]

    async def fingerprint() -> str:
        async with SessionLocal() as db:
            return await node_list_fingerprint(db)

    return fingerprint


async def _notify_stale() -> None:
    from app.db.session import SessionLocal  # type: ignore[attr-defined]
    from app.services.config_history import notify_stale

    async with SessionLocal() as db:
        await notify_stale(db)


async def _run_worker() -> None:
    from app.services.config_originals import reencrypt_at_start

    await reencrypt_at_start()
    await oxidized_worker(fingerprint=_session_fingerprint(), housekeeping=_notify_stale)


async def _stop_when_disabled() -> None:
    await asyncio.to_thread(stop_container)


def _register() -> None:
    from app.services.modules import register_disabled_hook, register_worker

    register_worker("config_backup", _run_worker)
    register_disabled_hook("config_backup", _stop_when_disabled)


_register()
