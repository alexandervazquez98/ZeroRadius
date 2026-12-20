"""Soak clock (#251): refresh_primary_health keeps one row (id 1) with the time
the primary has been green on its version."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select

from app.models.models import NodeHeartbeat, PrimaryHealth
from app.services.update_orders import refresh_primary_health

NOW = datetime(2026, 12, 19, 12, 0, 0)


def hb(name, role, version, age=5, lag=None):
    sent = NOW - timedelta(seconds=age)
    return NodeHeartbeat(
        node_name=name,
        node_role=role,
        sent_at=sent,
        received_at=sent,
        first_seen_at=sent - timedelta(days=1),
        replication_lag_seconds=lag,
        queue_backlog=0,
        status_server="ok",
        app_version=version,
    )


@pytest.fixture(autouse=True)
async def clean(test_db):
    await test_db.execute(delete(PrimaryHealth))
    await test_db.execute(delete(NodeHeartbeat))
    await test_db.commit()


async def seed(db, *rows):
    await db.execute(delete(NodeHeartbeat))
    for r in rows:
        db.add(r)
    await db.commit()


async def row(db):
    await db.rollback()
    return (await db.execute(select(PrimaryHealth))).scalar_one_or_none()


async def test_a_green_primary_starts_the_clock(test_db):
    await seed(test_db, hb("a", "primary", "1.13.0"))

    await refresh_primary_health(test_db, now=NOW.replace(tzinfo=timezone.utc))

    r = await row(test_db)
    assert (r.id, r.version, r.healthy_since) == (1, "1.13.0", NOW)


async def test_green_on_the_same_version_keeps_the_clock(test_db):
    await seed(test_db, hb("a", "primary", "1.13.0"))
    started = NOW - timedelta(hours=2)
    test_db.add(PrimaryHealth(id=1, version="1.13.0", healthy_since=started, updated_at=started))
    await test_db.commit()

    await refresh_primary_health(test_db, now=NOW.replace(tzinfo=timezone.utc))

    r = await row(test_db)
    assert r.healthy_since == started and r.updated_at == NOW


async def test_a_new_version_restarts_the_clock(test_db):
    await seed(test_db, hb("a", "primary", "1.13.0"))
    started = NOW - timedelta(hours=2)
    test_db.add(PrimaryHealth(id=1, version="1.12.0", healthy_since=started, updated_at=started))
    await test_db.commit()

    await refresh_primary_health(test_db, now=NOW.replace(tzinfo=timezone.utc))

    r = await row(test_db)
    assert (r.version, r.healthy_since) == ("1.13.0", NOW)


async def test_a_non_green_primary_clears_the_clock_and_green_again_restarts_it(test_db):
    started = NOW - timedelta(hours=2)
    test_db.add(PrimaryHealth(id=1, version="1.13.0", healthy_since=started, updated_at=started))
    await seed(test_db, hb("a", "primary", "1.13.0", age=600))  # red: stale
    await refresh_primary_health(test_db, now=NOW.replace(tzinfo=timezone.utc))
    assert (await row(test_db)).healthy_since is None

    await seed(test_db, hb("a", "primary", "1.13.0"))
    later = NOW + timedelta(seconds=10)
    await refresh_primary_health(test_db, now=later.replace(tzinfo=timezone.utc))
    assert (await row(test_db)).healthy_since == later


async def test_a_yellow_primary_clears_the_clock(test_db):
    started = NOW - timedelta(hours=2)
    test_db.add(PrimaryHealth(id=1, version="1.13.0", healthy_since=started, updated_at=started))
    await test_db.commit()
    await seed(test_db, hb("a", "primary", "1.13.0", lag=500))  # lag above the warning

    await refresh_primary_health(test_db, now=NOW.replace(tzinfo=timezone.utc))

    assert (await row(test_db)).healthy_since is None


async def test_no_primary_clears_the_clock(test_db):
    started = NOW - timedelta(hours=2)
    test_db.add(PrimaryHealth(id=1, version="1.13.0", healthy_since=started, updated_at=started))
    await test_db.commit()
    await seed(test_db, hb("b", "replica", "1.13.0"))

    await refresh_primary_health(test_db, now=NOW.replace(tzinfo=timezone.utc))

    assert (await row(test_db)).healthy_since is None


async def test_a_primary_without_a_version_is_not_healthy_for_updates(test_db):
    await seed(test_db, hb("a", "primary", None))

    await refresh_primary_health(test_db, now=NOW.replace(tzinfo=timezone.utc))

    r = await row(test_db)
    assert r.healthy_since is None and r.version is None


async def test_the_beacon_loop_also_refreshes_the_soak_clock(monkeypatch):
    import asyncio

    import app.db.session as session_module
    from app import main
    from app.services import node_status, update_orders

    calls = []

    class FakeSession:
        async def __aenter__(self):
            return "db"

        async def __aexit__(self, *exc):
            return False

    async def fake_beacon(db):
        calls.append(("beacon", db))

    async def fake_refresh(db, now=None):
        calls.append(("health", db))

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(session_module, "SessionLocal", lambda: FakeSession(), raising=False)
    monkeypatch.setattr(node_status, "write_beacon", fake_beacon)
    monkeypatch.setattr(update_orders, "refresh_primary_health", fake_refresh)
    monkeypatch.setattr(main.asyncio, "sleep", stop)

    with pytest.raises(asyncio.CancelledError):
        await main._ha_beacon_loop()

    assert calls == [("beacon", "db"), ("health", "db")]


async def test_a_failing_soak_refresh_does_not_stop_the_beacon(monkeypatch):
    import asyncio

    import app.db.session as session_module
    from app import main
    from app.services import node_status, update_orders

    beats = []

    class FakeSession:
        async def __aenter__(self):
            return "db"

        async def __aexit__(self, *exc):
            return False

    async def fake_beacon(db):
        beats.append(db)

    async def broken_refresh(db, now=None):
        raise RuntimeError("boom")

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(session_module, "SessionLocal", lambda: FakeSession(), raising=False)
    monkeypatch.setattr(node_status, "write_beacon", fake_beacon)
    monkeypatch.setattr(update_orders, "refresh_primary_health", broken_refresh)
    monkeypatch.setattr(main.asyncio, "sleep", stop)

    with pytest.raises(asyncio.CancelledError):
        await main._ha_beacon_loop()

    assert beats == ["db"]
