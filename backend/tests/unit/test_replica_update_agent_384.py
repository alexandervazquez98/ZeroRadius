"""Compose files check of the replica update agent (#384).

Same harness as test_update_agent_252, with a `docker` in front of its fake
that answers the compose files label of the running replica containers.
"""

from __future__ import annotations

import sys

import pytest

from tests.unit.test_update_agent_252 import Node, _result

RUNNING = ["radius-db", "radius-server", "radius-syslog"]
FILES = ["docker-compose.yml", "docker-compose.replica.yml"]

LABELS = r'''#!{python}
import os, sys
args = sys.argv[1:]
if args[0] == "inspect" and "Config.Labels" in " ".join(args):
    if args[-1] in {running!r}:
        print("running|" + {label!r})
        sys.exit(0)
    sys.exit(1)
os.execv({real!r}, [{real!r}, *args])
'''


def _with_label(node: Node, files: list[str]) -> Node:
    real = node.bin / "docker.real"
    (node.bin / "docker").rename(real)
    fake = node.bin / "docker"
    fake.write_text(LABELS.format(
        python=sys.executable, running=RUNNING, real=str(real),
        label=",".join(str(node.repo / f) for f in files),
    ))
    fake.chmod(0o755)
    return node


@pytest.mark.parametrize("state, report", [("pending", None), ("running", "7:claim")])
def test_different_files_refuse_the_order_and_change_nothing(tmp_path, state, report):
    node = Node(tmp_path, report=report)
    node.set_order(state=state)
    _with_label(node, FILES)

    proc = node.run(UPDATE_AGENT_COMPOSE="docker compose")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert _result(proc).startswith("RESULT: refused order 7: the compose files differ")
    assert 'UPDATE_AGENT_COMPOSE="docker compose -f ' in proc.stderr
    assert node.report == "7:failed"
    node.assert_nothing_changed()


def test_a_dry_run_refuses_too_and_reports_nothing(tmp_path):
    node = _with_label(Node(tmp_path), FILES)

    proc = node.run("--dry-run", UPDATE_AGENT_COMPOSE="docker compose")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert node.report is None
    node.assert_nothing_changed()


@pytest.mark.parametrize(
    "env",
    [
        {"UPDATE_AGENT_COMPOSE": "docker compose -f " + " -f ".join(FILES)},
        {"UPDATE_AGENT_COMPOSE": "docker compose", "DEPLOY_ALLOW_COMPOSE_CHANGE": "1"},
    ],
)
def test_the_same_files_or_the_override_claim_the_order(tmp_path, env):
    node = _with_label(Node(tmp_path), FILES)

    proc = node.run(**env)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: claimed order 7 (v1.1.0)"
    assert node.report == "7:claim"
