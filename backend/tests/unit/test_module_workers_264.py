"""Module worker supervisor (#264): workers follow the enabled flag."""

from __future__ import annotations

import asyncio

import pytest

from app.services.modules import ModuleWorkerSupervisor, should_run_module_workers


def make_supervisor(enabled: set[str]):
    started: list[str] = []
    cancelled: list[str] = []

    async def worker(name: str):
        started.append(name)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(name)
            raise

    async def read_enabled() -> set[str]:
        return set(enabled)

    sup = ModuleWorkerSupervisor(
        read_enabled,
        workers={
            "config_backup": [lambda: worker("backup")],
            "compliance": [lambda: worker("drift")],
        },
    )
    return sup, started, cancelled


async def test_starts_workers_of_enabled_modules_only():
    enabled = {"config_backup"}
    sup, started, _ = make_supervisor(enabled)

    await sup.reconcile()
    await asyncio.sleep(0)

    assert started == ["backup"]
    assert sup.running() == {"config_backup"}
    await sup.stop()


async def test_stops_workers_when_module_is_disabled():
    enabled = {"config_backup", "compliance"}
    sup, _, cancelled = make_supervisor(enabled)
    await sup.reconcile()
    await asyncio.sleep(0)

    enabled.discard("compliance")
    await sup.reconcile()

    assert cancelled == ["drift"]
    assert sup.running() == {"config_backup"}
    await sup.stop()


async def test_reconcile_does_not_restart_running_workers():
    enabled = {"config_backup"}
    sup, started, _ = make_supervisor(enabled)

    await sup.reconcile()
    await asyncio.sleep(0)
    await sup.reconcile()
    await asyncio.sleep(0)

    assert started == ["backup"]
    await sup.stop()


async def test_stop_cancels_everything():
    sup, _, cancelled = make_supervisor({"config_backup", "compliance"})
    await sup.reconcile()
    await asyncio.sleep(0)

    await sup.stop()

    assert sorted(cancelled) == ["backup", "drift"]
    assert sup.running() == set()


async def test_a_crashed_worker_is_restarted_on_next_reconcile():
    runs: list[int] = []

    async def flaky():
        runs.append(1)
        raise RuntimeError("boom")

    async def read_enabled():
        return {"config_backup"}

    sup = ModuleWorkerSupervisor(read_enabled, workers={"config_backup": [flaky]})
    await sup.reconcile()
    await asyncio.sleep(0)
    await sup.reconcile()
    await asyncio.sleep(0)

    assert len(runs) == 2
    await sup.stop()


@pytest.mark.parametrize(
    ("role", "expected"),
    [(None, True), ("primary", True), ("replica", False), ("anything", False)],
)
def test_only_the_primary_runs_module_workers(monkeypatch, role, expected):
    if role is None:
        monkeypatch.delenv("NODE_ROLE", raising=False)
    else:
        monkeypatch.setenv("NODE_ROLE", role)

    assert should_run_module_workers() is expected


async def test_disabled_hooks_run_on_every_pass_while_disabled():
    calls = []
    enabled: set[str] = set()

    async def read():
        return set(enabled)

    async def hook():
        calls.append("hook")

    sup = ModuleWorkerSupervisor(read, workers={}, disabled_hooks={"config_backup": [hook]})
    await sup.reconcile()
    await sup.reconcile()
    assert calls == ["hook", "hook"]
    enabled.add("config_backup")
    await sup.reconcile()
    assert calls == ["hook", "hook"]
    enabled.clear()
    await sup.reconcile()
    assert calls == ["hook", "hook", "hook"]
