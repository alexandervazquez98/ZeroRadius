"""HA #154: MariaDB configuration per node role.

`database/node-role.sh` is the `db` container entrypoint. It validates
NODE_ROLE, derives a unique server_id from NODE_NAME, writes the role's
MariaDB options and then hands over to the image entrypoint. Both roles keep
a binlog with GTID (so a replica can be promoted); replicas are read-only.
"""

import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "database" / "node-role.sh"
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"


def _run(env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", str(SCRIPT), "--print-config"],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
    )


def _options(output: str) -> dict:
    opts = {}
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "[")):
            continue
        key, _, value = line.partition("=")
        opts[key.strip()] = value.strip()
    return opts


def test_primary_gets_binlog_and_gtid_without_read_only():
    result = _run({"NODE_ROLE": "primary", "NODE_NAME": "site-a"})
    assert result.returncode == 0, result.stderr
    assert "[mariadb]" in result.stdout
    opts = _options(result.stdout)
    assert opts["log_bin"] == "mysql-bin"
    assert opts["binlog_format"] == "ROW"
    assert opts["log_slave_updates"] == "ON"
    assert opts["gtid_strict_mode"] == "ON"
    assert int(opts["server_id"]) >= 1
    assert "read_only" not in opts


def test_replica_is_read_only_and_keeps_binlog_for_promotion():
    result = _run({"NODE_ROLE": "replica", "NODE_NAME": "site-b"})
    assert result.returncode == 0, result.stderr
    opts = _options(result.stdout)
    assert opts["read_only"] == "ON"
    assert opts["log_bin"] == "mysql-bin"
    assert opts["log_slave_updates"] == "ON"
    assert opts["gtid_strict_mode"] == "ON"


def test_defaults_are_a_single_primary_node():
    result = _run({})
    assert result.returncode == 0, result.stderr
    opts = _options(result.stdout)
    assert "read_only" not in opts
    assert opts["server_id"] == _options(_run({"NODE_NAME": "node-1"}).stdout)["server_id"]


def test_server_id_is_stable_per_name_and_differs_between_nodes():
    a1 = _options(_run({"NODE_NAME": "site-a"}).stdout)["server_id"]
    a2 = _options(_run({"NODE_NAME": "site-a"}).stdout)["server_id"]
    b = _options(_run({"NODE_NAME": "site-b"}).stdout)["server_id"]
    assert a1 == a2
    assert a1 != b
    assert 1 <= int(a1) <= 4294967295


def test_binlog_retention_is_configurable():
    opts = _options(_run({"DB_BINLOG_EXPIRE_DAYS": "3"}).stdout)
    assert opts["expire_logs_days"] == "3"
    assert _options(_run({}).stdout)["expire_logs_days"] == "7"


@pytest.mark.parametrize(
    "env, message",
    [
        ({"NODE_ROLE": "master"}, "NODE_ROLE='master' is invalid"),
        ({"NODE_NAME": "bad name"}, "NODE_NAME='bad name' is invalid"),
        ({"DB_BINLOG_EXPIRE_DAYS": "x"}, "DB_BINLOG_EXPIRE_DAYS='x' is invalid"),
    ],
)
def test_invalid_settings_fail_fast(env, message):
    result = _run(env)
    assert result.returncode != 0
    assert message in result.stderr
    assert result.stdout == ""


def _db_service() -> dict:
    with COMPOSE_PATH.open() as fh:
        return yaml.safe_load(fh)["services"]["db"]


def test_compose_db_runs_the_role_wrapper_with_node_settings():
    db = _db_service()
    assert db["entrypoint"] == ["sh", "/usr/local/bin/zr-node-role.sh"]
    assert "./database/node-role.sh:/usr/local/bin/zr-node-role.sh:ro" in db["volumes"]
    env = db["environment"]
    assert env["NODE_ROLE"] == "${NODE_ROLE:-primary}"
    assert env["NODE_NAME"] == "${NODE_NAME:-node-1}"


def test_compose_db_keeps_previous_options_and_init_script():
    db = _db_service()
    assert db["command"] == "--innodb-buffer-pool-size=${MARIADB_INNODB_BUFFER_POOL_SIZE:-128M}"
    assert "./database/init.sql:/docker-entrypoint-initdb.d/init.sql" in db["volumes"]


def _start(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    """Run the wrapper for real with a fake image entrypoint."""
    fake = tmp_path / "docker-entrypoint.sh"
    fake.write_text('#!/bin/sh\necho "entrypoint: $*"\n')
    fake.chmod(0o755)
    cnf = tmp_path / "zz-node-role.cnf"
    result = subprocess.run(
        ["sh", str(SCRIPT), *args],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "ZR_NODE_ROLE_CNF": str(cnf),
             "NODE_ROLE": "replica", "NODE_NAME": "site-b"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "read_only = ON" in cnf.read_text()
    return result


def test_wrapper_passes_the_command_to_the_image_entrypoint(tmp_path):
    result = _start(tmp_path, "--innodb-buffer-pool-size=128M")
    assert "entrypoint: --innodb-buffer-pool-size=128M" in result.stdout


def test_wrapper_without_arguments_runs_mariadbd_like_the_image(tmp_path):
    result = _start(tmp_path)
    assert "entrypoint: mariadbd" in result.stdout
