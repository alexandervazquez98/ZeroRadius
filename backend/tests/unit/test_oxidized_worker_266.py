"""Oxidized worker (#266): container lifecycle and node list reloads."""

from __future__ import annotations

import asyncio

import pytest

from app.services import modules, oxidized


class Fake:
    def __init__(self, fingerprints):
        self.calls: list[str] = []
        self._fps = list(fingerprints)

    async def fingerprint(self):
        return self._fps.pop(0) if len(self._fps) > 1 else self._fps[0]

    def start(self):
        self.calls.append("start")

    def stop(self):
        self.calls.append("stop")

    def reload(self):
        self.calls.append("reload")


async def run_for(fake, ticks):
    task = asyncio.create_task(oxidized.oxidized_worker(
        fingerprint=fake.fingerprint, start=fake.start, stop=fake.stop, reload=fake.reload, interval=0.01,
    ))
    await asyncio.sleep(0.01 * ticks + 0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_starts_the_container_and_stops_it_when_cancelled():
    fake = Fake(["a"])

    await run_for(fake, 2)

    assert fake.calls[0] == "start"
    assert fake.calls[-1] == "stop"


async def test_reloads_only_when_the_node_list_changes():
    fake = Fake(["a", "a", "b", "b", "b"])

    await run_for(fake, 6)

    # First pass after start reloads once (Oxidized may have started with an
    # older list), then once per change.
    assert fake.calls.count("reload") == 2


async def test_a_failed_reload_does_not_stop_the_worker():
    fake = Fake(["a", "b", "c"])

    def boom():
        fake.calls.append("reload")
        raise OSError("oxidized not ready")

    fake.reload = boom
    await run_for(fake, 5)

    assert fake.calls.count("reload") >= 2
    assert fake.calls[-1] == "stop"


def test_worker_is_registered_for_config_backup():
    assert modules.WORKERS.get("config_backup")


async def test_a_container_stopped_by_hand_is_started_again():
    fake = Fake(["a"])

    await run_for(fake, 4)

    # Started at the beginning and checked again on later passes.
    assert fake.calls.count("start") >= 3


async def test_each_pass_runs_the_housekeeping_even_after_a_failure():
    # #269: the stale-backup notifications run on every pass, isolated from
    # the reload.
    fake = Fake(["a"])
    passes = []

    async def housekeeping():
        passes.append(1)
        if len(passes) == 1:
            raise RuntimeError("database busy")

    task = asyncio.create_task(oxidized.oxidized_worker(
        fingerprint=fake.fingerprint, start=fake.start, stop=fake.stop, reload=fake.reload,
        housekeeping=housekeeping, interval=0.01,
    ))
    await asyncio.sleep(0.045)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(passes) >= 3
    assert fake.calls.count("reload") == 1
