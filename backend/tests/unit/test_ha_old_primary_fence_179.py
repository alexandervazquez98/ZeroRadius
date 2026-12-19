"""HA #179: a demoted primary must not come back as a writable primary.

When HA_PRIMARY_NAME (the stable DNS name of the primary) is set, the `db`
entrypoint of a node with NODE_ROLE=primary asks that name, on every start,
which server answers. If another server answers and accepts writes, this node
starts with read_only = ON. The Nodes page and the alert rules flag two
primaries that report at the same time.
"""

import os
import stat
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from app.services import node_status

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "database" / "node-role.sh"
RULES = REPO_ROOT / "monitoring" / "prometheus" / "rules" / "zeroradius.yml"

FAKE_CLIENT = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
printf 'MYSQL_PWD=%s\\n' "$MYSQL_PWD" >> "$FAKE_LOG"
[ -n "$FAKE_OUT" ] && printf '%s\\n' "$FAKE_OUT"
exit "${FAKE_RC:-0}"
"""


def _server_id(name: str) -> int:
    out = subprocess.run(
        ["sh", str(SCRIPT), "--print-config"],
        env={"PATH": "/usr/bin:/bin", "NODE_NAME": name},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for line in out.splitlines():
        if line.startswith("server_id"):
            return int(line.split("=")[1])
    raise AssertionError(out)


@pytest.fixture
def run(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    client = bindir / "mariadb"
    client.write_text(FAKE_CLIENT)
    client.chmod(client.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "client.log"

    def _run(env: dict, out: str = "", rc: int = 0):
        result = subprocess.run(
            ["sh", str(SCRIPT), "--print-config"],
            env={
                "PATH": f"{bindir}:/usr/bin:/bin",
                "FAKE_LOG": str(log),
                "FAKE_OUT": out,
                "FAKE_RC": str(rc),
                "ZR_FENCE_RETRY_DELAY": "0",
                **env,
            },
            capture_output=True,
            text=True,
        )
        calls = log.read_text() if log.exists() else ""
        return result, calls

    return _run


PRIMARY = {
    "NODE_ROLE": "primary",
    "NODE_NAME": "site-a",
    "HA_PRIMARY_NAME": "db-primary.example.net",
    "DB_REPLICATION_PASSWORD": "repl-secret",
}


def _read_only(stdout: str) -> bool:
    return any(line.replace(" ", "") == "read_only=ON" for line in stdout.splitlines())


def test_primary_is_fenced_when_another_writable_primary_answers(run):
    other = _server_id("site-b")
    result, calls = run(PRIMARY, out=f"{other}\t0")
    assert result.returncode == 0, result.stderr
    assert _read_only(result.stdout)
    assert "another primary" in result.stderr
    assert "db-primary.example.net" in result.stderr


def test_primary_stays_writable_when_the_name_points_to_itself(run):
    result, _ = run(PRIMARY, out=f"{_server_id('site-a')}\t0")
    assert result.returncode == 0, result.stderr
    assert not _read_only(result.stdout)


def test_primary_stays_writable_when_the_answering_server_is_read_only(run):
    result, _ = run(PRIMARY, out=f"{_server_id('site-b')}\t1")
    assert result.returncode == 0, result.stderr
    assert not _read_only(result.stdout)


def test_primary_stays_writable_with_a_warning_when_the_name_does_not_answer(run):
    result, calls = run(PRIMARY, rc=1)
    assert result.returncode == 0, result.stderr
    assert not _read_only(result.stdout)
    assert "WARNING" in result.stderr
    assert calls.count("MYSQL_PWD=") == 3  # retried before giving up


def test_query_uses_replication_account_port_and_timeout(run):
    env = {**PRIMARY, "HA_PRIMARY_NAME": "db-primary.example.net:3307"}
    _, calls = run(env, out=f"{_server_id('site-b')}\t0")
    first = calls.splitlines()[0]
    assert "-h db-primary.example.net" in first
    assert "-P 3307" in first
    assert "-u zr_repl" in first
    assert "--connect-timeout=" in first
    assert "SELECT @@server_id, @@read_only" in first
    assert "MYSQL_PWD=repl-secret" in calls
    assert "repl-secret" not in first  # never on the command line


def test_default_port_and_custom_replication_user(run):
    env = {**PRIMARY, "DB_REPLICATION_USER": "repl2"}
    _, calls = run(env, out=f"{_server_id('site-a')}\t0")
    first = calls.splitlines()[0]
    assert "-P 3306" in first
    assert "-u repl2" in first


def test_without_ha_primary_name_nothing_is_queried(run):
    env = {k: v for k, v in PRIMARY.items() if k != "HA_PRIMARY_NAME"}
    result, calls = run(env, out=f"{_server_id('site-b')}\t0")
    assert result.returncode == 0, result.stderr
    assert calls == ""
    assert not _read_only(result.stdout)


def test_replica_never_queries_and_stays_read_only(run):
    result, calls = run({**PRIMARY, "NODE_ROLE": "replica"}, out=f"{_server_id('site-b')}\t0")
    assert result.returncode == 0, result.stderr
    assert calls == ""
    assert _read_only(result.stdout)


@pytest.mark.parametrize("bad", ["db primary", "db-primary:port", "db-primary:0", "-h"])
def test_invalid_ha_primary_name_fails_fast(run, bad):
    result, calls = run({**PRIMARY, "HA_PRIMARY_NAME": bad})
    assert result.returncode != 0
    assert "HA_PRIMARY_NAME" in result.stderr
    assert calls == ""


# --- Nodes page ---------------------------------------------------------------

NOW = datetime(2026, 12, 6, 12, 0, 0)


def row(name, role="primary", age=10):
    sent = NOW - timedelta(seconds=age)
    return SimpleNamespace(
        node_name=name,
        node_role=role,
        sent_at=sent,
        received_at=sent,
        first_seen_at=NOW - timedelta(days=1),
        replication_lag_seconds=None if role == "primary" else 0,
        queue_backlog=0,
        status_server="ok",
        app_version=None,
    )


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("NODE_STALE_SECONDS", "NODE_LAG_WARN_SECONDS", "NODE_BACKLOG_WARN"):
        monkeypatch.delenv(name, raising=False)


def test_two_reporting_primaries_are_both_red():
    nodes = node_status.build_nodes(
        [row("site-a"), row("site-b"), row("site-c", role="replica")], now=NOW
    )
    by = {n["node_name"]: n for n in nodes}
    assert by["site-a"]["status"] == "red"
    assert by["site-b"]["status"] == "red"
    assert any("site-b" in r and "primary" in r for r in by["site-a"]["reasons"])
    assert any("site-a" in r and "primary" in r for r in by["site-b"]["reasons"])
    assert by["site-c"]["status"] == "green"


def test_a_stale_old_primary_does_not_flag_the_new_one():
    nodes = node_status.build_nodes([row("site-a", age=600), row("site-b")], now=NOW)
    by = {n["node_name"]: n for n in nodes}
    assert by["site-b"]["status"] == "green"
    assert by["site-a"]["status"] == "red"
    assert all("primary" not in r for r in by["site-a"]["reasons"])


def test_single_primary_stays_green():
    (node,) = node_status.build_nodes([row("site-a")], now=NOW)
    assert node["status"] == "green"
    assert node["reasons"] == []


# --- Alert rule ---------------------------------------------------------------


def test_multiple_primaries_alert():
    rules = [r for g in yaml.safe_load(RULES.read_text())["groups"] for r in g["rules"]]
    by = {r["alert"]: r for r in rules}
    rule = by["MultiplePrimaries"]
    expr = " ".join(rule["expr"].split())
    assert 'zr_node_heartbeat_age_seconds{role="primary"} <= 180' in expr
    assert "> 1" in expr
    assert rule["labels"]["severity"] == "critical"
