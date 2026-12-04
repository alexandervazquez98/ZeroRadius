"""HA #156: one writer for the syslog hash chain.

The chain is verified by id adjacency, which holds only while ids are
committed in increasing order. With replica sites forwarding their syslog to
the primary, several ingest requests can arrive at once, so the ingest
endpoint commits one batch at a time. The hashing loop, the only code that
appends to the chain, starts only on the primary.
"""

import asyncio
from datetime import datetime

import pytest

import app.main as main
from app.routers import syslog as syslog_router
from app.routers.syslog import SyslogEventIn


class _RecordingSession:
    """Stands in for AsyncSession: logs when each request inserts and commits."""

    def __init__(self, log, name):
        self._log = log
        self._name = name

    async def run_sync(self, fn):
        self._log.append(("insert", self._name))
        await asyncio.sleep(0.01)  # another request gets the event loop here

    async def commit(self):
        await asyncio.sleep(0)
        self._log.append(("commit", self._name))


def _events(device_ip):
    return [SyslogEventIn(received_at=datetime(2026, 12, 4, 12, 0), device_ip=device_ip, message="link up")]


async def test_concurrent_ingests_commit_one_batch_at_a_time(monkeypatch):
    monkeypatch.setattr(syslog_router, "SYSLOG_API_KEY", "")
    log = []

    await asyncio.gather(
        syslog_router.ingest_syslog_events(_events("10.0.0.1"), _RecordingSession(log, "a"), None),
        syslog_router.ingest_syslog_events(_events("10.0.0.2"), _RecordingSession(log, "b"), None),
    )

    assert len(log) == 4
    # Each batch is inserted and committed before the next one starts.
    assert log[0][1] == log[1][1] and log[2][1] == log[3][1]
    assert [step for step, _ in log] == ["insert", "commit", "insert", "commit"]


@pytest.fixture
def scheduled(monkeypatch):
    names = []

    def fake_create_task(coro):
        names.append(coro.__name__)
        coro.close()

    monkeypatch.setattr(main.asyncio, "create_task", fake_create_task)
    return names


@pytest.mark.parametrize("role", ["primary", None])
async def test_primary_runs_the_syslog_chain_writer(monkeypatch, scheduled, role):
    if role is None:
        monkeypatch.delenv("NODE_ROLE", raising=False)
    else:
        monkeypatch.setenv("NODE_ROLE", role)

    await main.start_background_jobs()

    assert "_syslog_integrity_loop" in scheduled


async def test_replica_never_appends_to_the_chain(monkeypatch, scheduled):
    monkeypatch.setenv("NODE_ROLE", "replica")

    await main.start_background_jobs()

    assert "_syslog_integrity_loop" not in scheduled
