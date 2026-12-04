"""HA #154: a replica node runs only `db` and `radius`.

`docker-compose.replica.yml` moves the panel services (backend, frontend,
syslog) behind a profile that is never enabled, and `scripts/start.sh` adds it
when NODE_ROLE=replica. The Linux override publishes MariaDB on
DB_BIND_ADDRESS so replicas can reach the primary (default: loopback only).
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
REPLICA_COMPOSE = REPO_ROOT / "docker-compose.replica.yml"
LINUX_COMPOSE = REPO_ROOT / "docker-compose.linux.yml"
START_SH = REPO_ROOT / "scripts" / "start.sh"


class _ComposeLoader(yaml.SafeLoader):
    """safe_load plus Compose's merge tags (!reset, !override): keeps the value."""


def _tagged(loader, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_scalar(node)


for _tag in ("!reset", "!override"):
    _ComposeLoader.add_constructor(_tag, _tagged)


def _services(path: Path) -> dict:
    with path.open() as fh:
        return yaml.load(fh, Loader=_ComposeLoader)["services"]


def test_replica_override_disables_the_panel_services():
    services = _services(REPLICA_COMPOSE)
    for name in ("backend", "frontend"):
        assert services[name]["profiles"] == ["primary-only"], name
    # Since #156 the syslog forwarder runs on replicas too (forwards to the primary).
    assert "profiles" not in services["syslog"]


def test_replica_override_keeps_db_and_radius_running():
    services = _services(REPLICA_COMPOSE)
    for name in ("db", "radius"):
        assert "profiles" not in services.get(name, {}), name


def test_linux_override_publishes_mariadb_on_db_bind_address():
    ports = _services(LINUX_COMPOSE)["db"]["ports"]
    assert ports == ["${DB_BIND_ADDRESS:-127.0.0.1}:3306:3306"]


def _start(tmp_path: Path, env: dict) -> list[str]:
    """Run start.sh with a fake `docker` that prints its arguments."""
    fake = tmp_path / "docker"
    fake.write_text('#!/bin/sh\necho "$@"\n')
    fake.chmod(0o755)
    result = subprocess.run(
        ["bash", str(START_SH), "up", "-d"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": str(tmp_path), **env},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().splitlines()[-1].split()


def test_start_adds_the_replica_override_on_a_replica(tmp_path):
    args = _start(tmp_path, {"NODE_ROLE": "replica"})
    assert args[0] == "compose"
    assert args[1:3] == ["-f", "docker-compose.yml"]
    assert "docker-compose.replica.yml" in args
    assert args[-2:] == ["up", "-d"]


def test_start_on_a_primary_keeps_the_previous_file_list(tmp_path):
    args = _start(tmp_path, {"NODE_ROLE": "primary"})
    assert "docker-compose.replica.yml" not in args
    assert args[1:3] == ["-f", "docker-compose.yml"]
    assert args[-2:] == ["up", "-d"]


def test_start_rejects_an_invalid_role(tmp_path):
    fake = tmp_path / "docker"
    fake.write_text('#!/bin/sh\necho "$@"\n')
    fake.chmod(0o755)
    result = subprocess.run(
        ["bash", str(START_SH), "up", "-d"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": str(tmp_path), "NODE_ROLE": "master"},
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "NODE_ROLE='master' is invalid" in result.stderr
    assert "compose" not in result.stdout
