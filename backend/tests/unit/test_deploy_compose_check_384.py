"""Compose files check and health check after a rollback in deploy.sh (#384).

Same harness as test_deploy_runner_250: the fake `docker` also answers the
compose files label of the running containers. The default command is the real
scripts/start.sh, copied into the throwaway checkout, with a fake `uname`.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess

import pytest

from tests.unit.test_deploy_runner_250 import REPO_ROOT, Node, _result

BASE = "docker-compose.yml"
LINUX = "docker-compose.linux.yml"
OVERRIDE = "docker-compose.override.yml"
RUNNING = ["radius-db", "radius-backend", "radius-frontend", "radius-server", "radius-syslog"]


def _node(tmp_path, files=(BASE, OVERRIDE), labels=None, **cfg) -> Node:
    """A primary whose running containers were started with `files`."""
    node = Node(tmp_path, **cfg)
    for name in (BASE, LINUX, OVERRIDE):
        (node.repo / name).write_text("services: {}\n")
    (node.repo / "scripts").mkdir()
    shutil.copy(REPO_ROOT / "scripts" / "start.sh", node.repo / "scripts" / "start.sh")
    uname = node.bin / "uname"
    uname.write_text("#!/bin/sh\necho Linux\n")
    uname.chmod(0o755)
    if labels is None:
        label = ",".join(str(node.repo / f) for f in files)
        labels = {name: label for name in RUNNING}
    node.cfg["labels"] = labels
    (tmp_path / "cfg.json").write_text(json.dumps(node.cfg))
    return node


def _assert_stopped(node: Node, proc: subprocess.CompletedProcess) -> None:
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "the compose files differ from those of the running stack" in proc.stderr
    assert "RESULT:" not in proc.stdout
    assert node.head == node.old_commit
    assert not node.calls_with("tag")
    assert not node.calls_with("compose", "build")
    assert not node.calls_with("compose", "up")
    assert not any("mariadb-dump" in " ".join(c) for c in node.calls)
    assert not node.backups.exists()
    assert not (node.repo / ".deploy.lock").exists()


def _suggested(proc: subprocess.CompletedProcess) -> str:
    """The DEPLOY_COMPOSE value of the error, as a shell reads the assignment."""
    (line,) = [x for x in proc.stderr.splitlines() if 'DEPLOY_COMPOSE="' in x]
    (word,) = [w for w in shlex.split(line) if w.startswith("DEPLOY_COMPOSE=")]
    return word.split("=", 1)[1]


@pytest.mark.parametrize(
    "compose",
    [
        f"docker compose -f {BASE} -f {OVERRIDE}",
        f"docker compose -f ./{BASE} --file={OVERRIDE}",
        "docker compose",  # no -f: compose's own file discovery
    ],
)
def test_the_same_files_continue(tmp_path, compose):
    node = _node(tmp_path)

    proc = node.run("--yes", "v1.1.0", DEPLOY_COMPOSE=compose)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    assert "WARNING" not in proc.stdout + proc.stderr
    assert node.head == node.new_commit


def test_the_default_command_on_a_stack_started_with_it_continues(tmp_path):
    node = _node(tmp_path, files=(BASE, LINUX))

    proc = node.run("--dry-run", "v1.1.0", DEPLOY_COMPOSE="")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "dry run: nothing was changed" in proc.stdout
    assert "WARNING" not in proc.stdout + proc.stderr


def test_compose_file_from_env_is_followed(tmp_path):
    node = _node(tmp_path, files=(BASE, LINUX))
    (node.repo / ".env").write_text(
        f"NODE_NAME=site-a\nHEARTBEAT_INTERVAL=1\nCOMPOSE_FILE={BASE}:{LINUX}\n"
    )

    proc = node.run("--dry-run", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("args", [["--yes", "v1.1.0"], ["--dry-run", "v1.1.0"]])
def test_different_files_stop_before_any_change(tmp_path, args):
    node = _node(tmp_path, migration=True)

    proc = node.run(*args, DEPLOY_COMPOSE="")

    _assert_stopped(node, proc)
    assert f"{BASE},{OVERRIDE}" in proc.stderr  # running
    assert f"{BASE},{LINUX}" in proc.stderr  # chosen
    assert "dry run: nothing was changed" not in proc.stdout
    assert "DEPLOY_ALLOW_COMPOSE_CHANGE=1" in proc.stderr


def test_the_suggested_command_works_when_copied(tmp_path):
    node = _node(tmp_path)
    suggested = _suggested(node.run("--yes", "v1.1.0", DEPLOY_COMPOSE=""))
    assert suggested == f"docker compose -f {BASE} -f {OVERRIDE}"

    proc = node.run("--yes", "v1.1.0", DEPLOY_COMPOSE=suggested)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert ["compose", "-f", BASE, "-f", OVERRIDE, "build"] in node.calls


def test_the_suggestion_keeps_the_other_options_of_the_command(tmp_path):
    node = _node(tmp_path)

    proc = node.run("--yes", "v1.1.0", DEPLOY_COMPOSE=f"docker compose -p zr -f {BASE}")

    _assert_stopped(node, proc)
    assert _suggested(proc) == f"docker compose -f {BASE} -f {OVERRIDE} -p zr"


def test_the_order_of_the_files_matters(tmp_path):
    node = _node(tmp_path)

    proc = node.run("--yes", "v1.1.0", DEPLOY_COMPOSE=f"docker compose -f {OVERRIDE} -f {BASE}")

    _assert_stopped(node, proc)


def _mixed_node(tmp_path) -> Node:
    """Compose recreates only what changed: the others keep their old label."""
    node = _node(tmp_path)
    node.cfg["labels"] = {**node.cfg["labels"], "radius-server": f"{node.repo / BASE},{node.repo / LINUX}"}
    (tmp_path / "cfg.json").write_text(json.dumps(node.cfg))
    return node


@pytest.mark.parametrize("command", ["", f"docker compose -f {BASE}"])
def test_a_mixed_stack_stops_a_default_or_unrelated_command(tmp_path, command):
    node = _mixed_node(tmp_path)

    proc = node.run("--yes", "v1.1.0", DEPLOY_COMPOSE=command)

    _assert_stopped(node, proc)
    assert f"radius-server: {BASE},{LINUX}" in proc.stderr
    assert f"radius-db radius-backend radius-frontend radius-syslog: {BASE},{OVERRIDE}" in proc.stderr


@pytest.mark.parametrize("other", [LINUX, OVERRIDE])
def test_a_mixed_stack_continues_with_an_explicit_command_it_uses(tmp_path, other):
    node = _mixed_node(tmp_path)
    command = f"docker compose -f {BASE} -f {other}"
    refused = node.run("--dry-run", "v1.1.0", DEPLOY_COMPOSE="")
    assert f'DEPLOY_COMPOSE="{command}"' in refused.stderr

    proc = node.run("--yes", "v1.1.0", DEPLOY_COMPOSE=command)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "WARNING: some running containers were started with other compose files" in proc.stderr
    assert f"radius-server: {BASE},{LINUX}" in proc.stderr
    assert node.head == node.new_commit


@pytest.mark.parametrize("args", [["--yes", "v1.1.0"], ["--dry-run", "v1.1.0"]])
def test_the_override_continues(tmp_path, args):
    node = _node(tmp_path)

    proc = node.run(*args, DEPLOY_COMPOSE="", DEPLOY_ALLOW_COMPOSE_CHANGE="1")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "DEPLOY_ALLOW_COMPOSE_CHANGE=1: continuing" in proc.stdout
    assert f"{BASE},{OVERRIDE}" in proc.stdout + proc.stderr
    assert node.head == (node.new_commit if args[0] == "--yes" else node.old_commit)


@pytest.mark.parametrize(
    "labels, message",
    [
        ({}, "no running container of this stack"),
        ({name: "" for name in RUNNING}, "no com.docker.compose.project.config_files label"),
    ],
)
def test_without_a_stack_or_a_label_it_warns_and_continues(tmp_path, labels, message):
    node = _node(tmp_path, labels=labels)

    proc = node.run("--yes", "v1.1.0", DEPLOY_COMPOSE="")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    assert "WARNING" in proc.stdout and message in proc.stdout
    assert node.head == node.new_commit


# ------------------------------------------------- health after a rollback ---


def test_a_healthy_rollback_is_checked_and_reported_as_before(tmp_path):
    node = Node(tmp_path, fail_on_new=["heartbeat"])

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert _result(proc).startswith("RESULT: rolled_back to v1.0.0: health check failed: heartbeat")
    # The gate ran again on the restored release.
    rolled = node.index("compose", "--no-build")
    assert any("radclient" in " ".join(c) for c in node.calls[rolled:])
    assert not node.deployment_inserts


@pytest.mark.parametrize(
    "cfg, still",
    [
        ({"down_after_rollback": ["radius-server"]}, "radius-server is exited"),
        ({"down_after_rollback": ["radius-server", "radius-syslog"]}, "radius-syslog is exited"),
        ({"fail_on_rollback": ["status_server"]}, "Status-Server not answering (radius-server)"),
    ],
)
def test_a_rollback_with_a_service_that_does_not_recover_says_so(tmp_path, cfg, still):
    node = Node(tmp_path, fail_on_new=["heartbeat"], **cfg)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = _result(proc)
    assert result.startswith(
        "RESULT: rolled_back_unhealthy to v1.0.0: health check failed: heartbeat"
    ), result
    assert "; still failing: " in result and still in result.split("; still failing: ")[1]
    assert proc.stdout.splitlines()[-1] == result
    assert node.head == node.old_commit
    assert not node.deployment_inserts
    assert not (node.repo / ".deploy.lock").exists()


def test_a_rollback_to_a_release_without_version_in_health_is_healthy(tmp_path):
    node = Node(tmp_path, fail_on_new=["heartbeat"], old_health_without_version=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert _result(proc).startswith("RESULT: rolled_back to v1.0.0: ")


def test_a_rollback_that_does_not_start_names_the_services_down(tmp_path):
    node = Node(tmp_path, fail_on_new=["heartbeat"], rollback_up_fails=True,
                down_after_rollback=["radius-server"])

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = _result(proc)
    assert result.startswith("RESULT: failed: "), result
    assert "the rollback images did not start; still failing: radius-server is exited" in result
