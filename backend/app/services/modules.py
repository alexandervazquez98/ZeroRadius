"""
Optional modules (#264).

The NetDevOps features are optional: a superadmin enables or disables each
module, and a disabled module exposes no routes and runs no workers. The
state lives in the ``modules`` table so it replicates to every node; a
missing row means disabled.

Later issues plug into this module:

- routes: ``APIRouter(..., dependencies=[require_module("config_backup")])``
- workers: ``register_worker("config_backup", factory)`` where ``factory()``
  returns a coroutine that runs until cancelled.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Awaitable, Callable, Iterable, Mapping, Optional

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.models.models import Module

logger = logging.getLogger(__name__)

SUPERVISOR_INTERVAL_SECONDS = 30


@dataclass(frozen=True)
class ModuleInfo:
    key: str
    name: str
    description: str
    # Modules that must be enabled first.
    requires: tuple[str, ...] = ()
    # Returns why the module cannot be enabled right now, or None.
    precondition: Optional[Callable[[], Optional[str]]] = None


def _oxidized_problem() -> Optional[str]:
    from app.services.oxidized import oxidized_problem

    return oxidized_problem()


def _vault_problem() -> Optional[str]:
    from app.services.vault import vault_key_problem

    problem = vault_key_problem()
    return f"Vault key not configured: {problem}" if problem else None


# Known modules, in display order. Adding one here is enough: its row is
# created the first time a superadmin toggles it.
MODULES: dict[str, ModuleInfo] = {
    m.key: m
    for m in (
        ModuleInfo(
            "device_access",
            "Device access",
            "Management data and encrypted login credentials for each NAS.",
            precondition=_vault_problem,
        ),
        ModuleInfo(
            "config_backup",
            "Config backup",
            "Back up and version NAS configurations with Oxidized.",
            requires=("device_access",),
            precondition=_oxidized_problem,
        ),
        ModuleInfo(
            "credential_rotation",
            "Credential rotation",
            "Rotate device credentials and RADIUS shared secrets.",
            requires=("device_access",),
        ),
        ModuleInfo(
            "change_control",
            "Change control",
            "Reconcile configuration changes with change records.",
        ),
        ModuleInfo(
            "compliance",
            "Compliance",
            "Compare device configurations against a golden configuration.",
        ),
    )
}


async def enabled_keys(db: AsyncSession) -> set[str]:
    rows = await db.execute(select(Module.key).where(Module.enabled.is_(True)))
    return {key for key in rows.scalars() if key in MODULES}


def toggle_problem(key: str, enabled: bool, currently_enabled: set[str]) -> Optional[str]:
    """Why ``key`` cannot be switched to ``enabled``, or None.

    Enabling needs every required module on and the module's precondition
    met; disabling is refused while an enabled module requires this one.
    Disabling never checks the precondition, so a module can always be
    turned off.
    """
    info = MODULES[key]
    if enabled:
        for req in info.requires:
            if req not in currently_enabled:
                return f"Enable {MODULES[req].name} first"
        if info.precondition:
            return info.precondition()
        return None
    for other in MODULES.values():
        if key in other.requires and other.key in currently_enabled:
            return f"Disable {other.name} first"
    return None


async def is_enabled(db: AsyncSession, key: str) -> bool:
    row = await db.get(Module, key)
    return bool(row and row.enabled)


def require_module(key: str):
    """
    Route dependency: answer 404 while ``key`` is disabled, the same response
    as a route that does not exist.
    """
    if key not in MODULES:
        raise KeyError(f"Unknown module: {key}")

    async def check(db: AsyncSession = Depends(get_db)) -> None:
        if not await is_enabled(db, key):
            raise HTTPException(status_code=404, detail="Not Found")

    return Depends(check)


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------

WorkerFactory = Callable[[], Awaitable[None]]

# Workers registered by the modules, by module key.
WORKERS: dict[str, list[WorkerFactory]] = {}

# Called once each time the supervisor finds a module disabled (at startup and
# after a disable), e.g. to stop a container the stack started anyway.
DISABLED_HOOKS: dict[str, list[WorkerFactory]] = {}


def register_worker(key: str, factory: WorkerFactory) -> None:
    if key not in MODULES:
        raise KeyError(f"Unknown module: {key}")
    WORKERS.setdefault(key, []).append(factory)


def register_disabled_hook(key: str, hook: WorkerFactory) -> None:
    if key not in MODULES:
        raise KeyError(f"Unknown module: {key}")
    DISABLED_HOOKS.setdefault(key, []).append(hook)


def should_run_module_workers() -> bool:
    """Module workers run only on the primary node."""
    return os.getenv("NODE_ROLE", "primary") == "primary"


class ModuleWorkerSupervisor:
    """Keep each module's workers running exactly while the module is enabled."""

    def __init__(
        self,
        read_enabled: Callable[[], Awaitable[set[str]]],
        workers: Mapping[str, Iterable[WorkerFactory]] | None = None,
        disabled_hooks: Mapping[str, Iterable[WorkerFactory]] | None = None,
    ) -> None:
        self._read_enabled = read_enabled
        self._workers = workers if workers is not None else WORKERS
        self._disabled_hooks = disabled_hooks if disabled_hooks is not None else DISABLED_HOOKS
        self._tasks: dict[str, list[asyncio.Task]] = {}
        # Modules whose disabled hooks already ran since they were last enabled.
        self._seen_disabled: set[str] = set()

    def running(self) -> set[str]:
        return {key for key, tasks in self._tasks.items() if any(not t.done() for t in tasks)}

    async def reconcile(self) -> None:
        enabled = await self._read_enabled()
        for key, factories in self._workers.items():
            if key in enabled:
                self._start(key, list(factories))
            elif key in self._tasks:
                await self._cancel(key)
                logger.info("Module %s disabled: workers stopped.", key)
        for key, hooks in self._disabled_hooks.items():
            if key in enabled:
                self._seen_disabled.discard(key)
                continue
            if key in self._seen_disabled:
                continue
            self._seen_disabled.add(key)
            for hook in hooks:
                try:
                    await hook()
                except Exception as exc:
                    logger.error("Module %s disabled hook failed: %s", key, exc)

    def _start(self, key: str, factories: list[WorkerFactory]) -> None:
        tasks = self._tasks.get(key)
        if tasks is None:
            tasks = [None] * len(factories)  # type: ignore[list-item]
            logger.info("Module %s enabled: starting %d worker(s).", key, len(factories))
        for i, factory in enumerate(factories):
            task = tasks[i]
            if task is not None and not task.done():
                continue
            if task is not None and not task.cancelled() and task.exception():
                logger.error("Module %s worker crashed: %s; restarting.", key, task.exception())
            tasks[i] = asyncio.create_task(factory())
        self._tasks[key] = tasks

    async def _cancel(self, key: str) -> None:
        tasks = self._tasks.pop(key, [])
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def stop(self) -> None:
        for key in list(self._tasks):
            await self._cancel(key)


async def run_supervisor(session_maker, interval: float = SUPERVISOR_INTERVAL_SECONDS) -> None:
    """Primary only: reconcile module workers with the enabled flags forever."""

    async def read_enabled() -> set[str]:
        async with session_maker() as db:
            return await enabled_keys(db)

    supervisor = ModuleWorkerSupervisor(read_enabled)
    try:
        while True:
            try:
                await supervisor.reconcile()
            except Exception as exc:  # pragma: no cover
                logger.error("Module supervisor error: %s", exc)
            await asyncio.sleep(interval)
    finally:
        await supervisor.stop()
