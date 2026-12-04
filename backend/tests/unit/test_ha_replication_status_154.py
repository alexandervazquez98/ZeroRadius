"""HA #154: `scripts/ha/replication-status.sh` shows replication and its lag.

It runs one `docker exec` into the MariaDB container and reports the node
role, the replication threads and the lag. Exit codes are meant for
monitoring: 0 healthy (or primary), 1 replica not replicating, 2 database
unreachable.
"""

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "ha" / "replication-status.sh"

REPLICA_OK = """NODE_ROLE=replica
NODE_NAME=site-b
*************************** 1. row ***************************
@@read_only: 1
@@gtid_current_pos: 0-1-42
*************************** 1. row ***************************
               Master_Host: db-primary.example.net
          Slave_IO_Running: Yes
         Slave_SQL_Running: Yes
                Last_Error:
             Last_IO_Error:
            Last_SQL_Error:
     Seconds_Behind_Master: 3
               Gtid_IO_Pos: 0-1-42
"""

REPLICA_BROKEN = REPLICA_OK.replace(
    "Slave_IO_Running: Yes", "Slave_IO_Running: Connecting"
).replace(
    "Last_IO_Error:", "Last_IO_Error: error reconnecting to master"
).replace("Seconds_Behind_Master: 3", "Seconds_Behind_Master: NULL")

PRIMARY = """NODE_ROLE=primary
NODE_NAME=site-a
*************************** 1. row ***************************
@@read_only: 0
@@gtid_current_pos: 0-1-42
"""

REPLICA_NOT_CONFIGURED = """NODE_ROLE=replica
NODE_NAME=site-b
*************************** 1. row ***************************
@@read_only: 1
@@gtid_current_pos:
"""


def _run(tmp_path: Path, output: str, exit_code: int = 0, *args: str):
    canned = tmp_path / "canned.txt"
    canned.write_text(output)
    calls = tmp_path / "calls.txt"
    fake = tmp_path / "docker"
    fake.write_text(
        f'#!/bin/sh\necho "$@" >> "{calls}"\ncat "{canned}"\nexit {exit_code}\n'
    )
    fake.chmod(0o755)
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    return result, calls.read_text() if calls.exists() else ""


def test_healthy_replica_shows_threads_and_lag(tmp_path):
    result, calls = _run(tmp_path, REPLICA_OK)
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "Role: replica (node site-b)" in out
    assert "Primary: db-primary.example.net" in out
    assert "IO thread: Yes" in out
    assert "SQL thread: Yes" in out
    assert "Lag: 3 s" in out
    assert "GTID position: 0-1-42" in out
    assert "Status: OK" in out
    assert calls.startswith("exec radius-db sh -c ")


def test_broken_replica_shows_the_error_and_exits_1(tmp_path):
    result, _ = _run(tmp_path, REPLICA_BROKEN)
    assert result.returncode == 1
    assert "IO thread: Connecting" in result.stdout
    assert "Lag: unknown" in result.stdout
    assert "IO error: error reconnecting to master" in result.stdout
    assert "Status: NOT REPLICATING" in result.stdout


def test_replica_without_replication_configured_exits_1(tmp_path):
    result, _ = _run(tmp_path, REPLICA_NOT_CONFIGURED)
    assert result.returncode == 1
    assert "Replication: not configured" in result.stdout
    assert "Status: NOT REPLICATING" in result.stdout


def test_primary_reports_its_position(tmp_path):
    result, _ = _run(tmp_path, PRIMARY)
    assert result.returncode == 0, result.stderr
    assert "Role: primary (node site-a)" in result.stdout
    assert "GTID position: 0-1-42" in result.stdout
    assert "Status: OK" in result.stdout
    assert "Lag:" not in result.stdout


def test_unreachable_database_exits_2(tmp_path):
    result, _ = _run(tmp_path, "", 1)
    assert result.returncode == 2
    assert "cannot query MariaDB in container 'radius-db'" in result.stderr


def test_container_name_can_be_given(tmp_path):
    result, calls = _run(tmp_path, PRIMARY, 0, "other-db")
    assert result.returncode == 0, result.stderr
    assert calls.startswith("exec other-db sh -c ")


def test_password_is_read_inside_the_container(tmp_path):
    _, calls = _run(tmp_path, PRIMARY)
    assert 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD"' in calls
    assert "-p" not in calls.split("mariadb", 1)[1].split()[0:3]
