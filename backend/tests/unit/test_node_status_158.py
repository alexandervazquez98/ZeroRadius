"""Unit tests: node status rules for the Nodes page (#158)."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.services import node_status

NOW = datetime(2026, 12, 5, 12, 0, 0)  # naive UTC, as the database returns it


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("NODE_STALE_SECONDS", "NODE_LAG_WARN_SECONDS", "NODE_BACKLOG_WARN"):
        monkeypatch.delenv(name, raising=False)


def row(name="radius-a", role="primary", age=10, lag=None, backlog=0, ss="ok"):
    sent = NOW - timedelta(seconds=age)
    return SimpleNamespace(
        node_name=name,
        node_role=role,
        sent_at=sent,
        received_at=sent,
        first_seen_at=NOW - timedelta(days=3),
        replication_lag_seconds=lag,
        queue_backlog=backlog,
        status_server=ss,
    )


def one(r):
    (node,) = node_status.build_nodes([r], now=NOW)
    return node


def test_fresh_healthy_node_is_green():
    node = one(row())
    assert node["status"] == "green"
    assert node["reasons"] == []


def test_stale_node_is_red_with_reason():
    node = one(row(age=181))
    assert node["status"] == "red"
    assert node["reasons"] == ["unreachable: no heartbeat for more than 180 s"]


def test_exactly_at_the_stale_threshold_is_not_red():
    assert one(row(age=180))["status"] == "green"


def test_red_wins_over_yellow_conditions():
    node = one(row(age=500, lag=999, backlog=999, ss="failed"))
    assert node["status"] == "red"
    assert node["reasons"][0].startswith("unreachable")


def test_replication_lag_is_yellow():
    node = one(row(role="replica", lag=75))
    assert node["status"] == "yellow"
    assert node["reasons"] == ["replication lag 75 s"]


def test_lag_at_threshold_is_green():
    assert one(row(role="replica", lag=60))["status"] == "green"


def test_backlog_is_yellow():
    node = one(row(backlog=150))
    assert node["status"] == "yellow"
    assert node["reasons"] == ["queue backlog 150 records"]


def test_status_server_failed_is_yellow():
    node = one(row(ss="failed"))
    assert node["status"] == "yellow"
    assert node["reasons"] == ["Status-Server not answering"]


def test_status_server_disabled_is_green():
    assert one(row(ss="disabled"))["status"] == "green"


def test_several_yellow_reasons_are_all_listed():
    node = one(row(role="replica", lag=75, backlog=150, ss="failed"))
    assert node["status"] == "yellow"
    assert node["reasons"] == [
        "replication lag 75 s",
        "queue backlog 150 records",
        "Status-Server not answering",
    ]


def test_null_lag_and_backlog_are_not_a_problem():
    assert one(row(lag=None, backlog=None))["status"] == "green"


def test_env_overrides_thresholds(monkeypatch):
    monkeypatch.setenv("NODE_STALE_SECONDS", "30")
    monkeypatch.setenv("NODE_LAG_WARN_SECONDS", "5")
    monkeypatch.setenv("NODE_BACKLOG_WARN", "2")
    assert one(row(age=31))["reasons"] == [
        "unreachable: no heartbeat for more than 30 s"
    ]
    assert one(row(role="replica", lag=6))["reasons"] == ["replication lag 6 s"]
    assert one(row(backlog=3))["reasons"] == ["queue backlog 3 records"]
    assert node_status.get_thresholds() == {
        "stale_seconds": 30,
        "lag_warn_seconds": 5,
        "backlog_warn": 2,
    }


@pytest.mark.parametrize("bad", ["abc", "-5", "0", "1.5"])
def test_invalid_env_falls_back_to_default_with_warning(monkeypatch, caplog, bad):
    monkeypatch.setenv("NODE_STALE_SECONDS", bad)
    with caplog.at_level(logging.WARNING):
        thresholds = node_status.get_thresholds()
    assert thresholds["stale_seconds"] == 180
    assert "NODE_STALE_SECONDS" in caplog.text


def test_default_thresholds():
    assert node_status.get_thresholds() == {
        "stale_seconds": 180,
        "lag_warn_seconds": 60,
        "backlog_warn": 100,
    }


def test_primary_first_then_by_name():
    nodes = node_status.build_nodes(
        [
            row("zeta", "replica"),
            row("alpha", "replica"),
            row("radius-main", "primary"),
        ],
        now=NOW,
    )
    assert [n["node_name"] for n in nodes] == ["radius-main", "alpha", "zeta"]


def test_empty_table_gives_empty_list():
    assert node_status.build_nodes([], now=NOW) == []


def test_times_are_iso_utc_with_z():
    node = one(row(age=10))
    assert node["sent_at"] == "2026-12-05T11:59:50Z"
    assert node["first_seen_at"] == "2026-12-02T12:00:00Z"
    assert node["received_at"] == "2026-12-05T11:59:50Z"


def test_aware_datetimes_are_handled():
    r = row()
    r.sent_at = r.sent_at.replace(tzinfo=timezone.utc)
    assert one(r)["status"] == "green"


# ---------------------------------------------------------------------------
# Beacon loop gating (only the primary's backend writes ha_beacon)
# ---------------------------------------------------------------------------


async def _run_startup(monkeypatch, role):
    import app.main as main

    started = []

    def make(name):
        async def stub():
            started.append(name)
            await asyncio.sleep(3600)

        return stub

    monkeypatch.setattr(main, "_integrity_hash_loop", make("integrity"))
    monkeypatch.setattr(main, "_syslog_integrity_loop", make("syslog"))
    monkeypatch.setattr(main, "_syslog_partition_loop", make("partition"))
    monkeypatch.setattr(main, "_ha_beacon_loop", make("beacon"))
    monkeypatch.setattr(main, "_backup_watch_loop", make("backup_watch"))
    if role is None:
        monkeypatch.delenv("NODE_ROLE", raising=False)
    else:
        monkeypatch.setenv("NODE_ROLE", role)

    await main.start_background_jobs()
    await asyncio.sleep(0)
    beacon_task = main._ha_beacon_task
    await main.stop_background_jobs()
    return started, beacon_task


async def test_beacon_loop_starts_on_the_primary(monkeypatch):
    started, task = await _run_startup(monkeypatch, "primary")
    assert "beacon" in started
    assert task is not None and task.done()  # stopped cleanly by shutdown


async def test_beacon_loop_starts_by_default(monkeypatch):
    started, _ = await _run_startup(monkeypatch, None)
    assert "beacon" in started


async def test_beacon_loop_does_not_start_on_a_replica(monkeypatch):
    started, task = await _run_startup(monkeypatch, "replica")
    assert "beacon" not in started
    assert task is None
    assert "syslog" not in started  # existing behavior unchanged
