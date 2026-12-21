"""Automation worker (#274): runner container lifecycle and run execution."""

from __future__ import annotations

import asyncio

import pytest

from app.services import ansible_engine, modules


class Fake:
    def __init__(self, pending=0):
        self.calls: list[str] = []
        self.pending = pending

    async def execute(self):
        self.calls.append("execute")
        if self.pending:
            self.pending -= 1
            return True
        return False

    async def recover(self):
        self.calls.append("recover")

    def start(self):
        self.calls.append("start")

    def stop(self):
        self.calls.append("stop")


async def run_for(fake, ticks, **kw):
    task = asyncio.create_task(ansible_engine.ansible_worker(
        execute=fake.execute, recover=fake.recover, start=fake.start, stop=fake.stop, interval=0.01, **kw))
    await asyncio.sleep(0.01 * ticks + 0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_recovers_starts_the_runner_and_stops_it_when_cancelled():
    fake = Fake()

    await run_for(fake, 2)

    assert fake.calls[:2] == ["recover", "start"]
    assert fake.calls[-1] == "stop"


async def test_drains_every_pending_run_in_one_pass():
    fake = Fake(pending=3)

    await run_for(fake, 0)

    assert fake.calls[:6] == ["recover", "start", "execute", "execute", "execute", "execute"]


async def test_a_failing_pass_does_not_stop_the_worker():
    fake = Fake()

    async def boom():
        fake.calls.append("execute")
        raise RuntimeError("database busy")

    fake.execute = boom
    await run_for(fake, 3)

    assert fake.calls.count("execute") >= 2


def test_the_worker_and_hook_belong_to_credential_rotation():
    assert ansible_engine._run_worker in modules.WORKERS["credential_rotation"]
    assert ansible_engine._stop_when_disabled in modules.DISABLED_HOOKS["credential_rotation"]


async def test_the_disabled_hook_stops_the_runner(monkeypatch):
    calls = []
    monkeypatch.setattr(ansible_engine, "stop_container", lambda: calls.append("stop"))

    await ansible_engine._stop_when_disabled()

    assert calls == ["stop"]


def test_mask_replaces_every_secret_longest_first():
    assert ansible_engine.mask("a abc12 abc b", ["abc", "abc12", ""]) == "a ******** ******** b"
