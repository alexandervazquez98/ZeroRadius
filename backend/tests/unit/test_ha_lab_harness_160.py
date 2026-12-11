"""HA failure-test lab harness (#160): tests/ha-lab/.

The lab itself needs a Linux Docker host; these tests pin what can be checked
without Docker: the scripts parse, the lab never publishes host ports, and the
result analysis (failover gap, data loss) is right on synthetic data.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
LAB = ROOT / "tests" / "ha-lab"


def _analyze():
    spec = importlib.util.spec_from_file_location("ha_lab_analyze", LAB / "analyze.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up here
    spec.loader.exec_module(module)
    return module


A = _analyze()


@pytest.mark.parametrize("name", ["lab.sh", "nas-sim.sh"])
def test_scripts_are_executable_and_parse(name):
    path = LAB / name
    assert os.access(path, os.X_OK), f"{name} is not executable"
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode == 0


def test_usage_lists_every_scenario_command():
    out = subprocess.run(["bash", str(LAB / "lab.sh"), "help"], capture_output=True, text=True).stdout
    for cmd in ("setup", "teardown", "status", "radius-stop", "radius-start", "node-stop",
                "node-start", "cut", "restore", "promote", "repoint", "mark", "report"):
        assert re.search(rf"^\s+{re.escape(cmd)}\b", out, re.M), cmd


def test_lab_never_publishes_host_ports():
    text = (LAB / "lab.sh").read_text()
    overrides = re.findall(r"^\s+(\w+): \{container_name: [^}]*\}", text, re.M)
    assert {"backend", "syslog", "radius", "frontend"} <= set(overrides)
    for service in ("backend", "syslog", "radius", "frontend"):
        line = re.search(rf"^\s+{service}: \{{.*\}}$", text, re.M).group(0)
        assert "ports: !reset []" in line, service
    # The simulators are created without published ports either.
    for line in re.findall(r"docker (?:run|create)[^\n]*", text):
        assert not re.search(r"\s(-p|--publish)\s", line), line


def rows(*items):
    return [A.Row(ts, kind, id_, server, result) for ts, kind, id_, server, result in items]


def test_longest_gap_measures_failover_to_the_secondary():
    r = rows(
        (1000, "auth", "labb-1-1", "b", "ok"),
        (2000, "auth", "labb-1-2", "b", "ok"),
        (3000, "auth", "labb-1-3", "b", "timeout"),
        (6500, "auth", "labb-1-3", "a", "ok"),
        (7500, "auth", "labb-1-4", "a", "ok"),
    )

    gap = A.longest_auth_gap(r)

    assert gap.seconds == 4.5
    assert (gap.server_before, gap.server_after) == ("b", "a")
    summary = A.auth_summary(r)
    assert summary["timeout"] == 1
    assert summary["iterations_without_success"] == 0
    assert summary["ok_by_server"] == {"b": 2, "a": 2}


def test_window_marks_slice_the_rows():
    r = rows(
        (1000, "auth", "labb-1-1", "b", "ok"),
        (1500, "mark", "cut", "", ""),
        (2000, "auth", "labb-1-2", "b", "timeout"),
        (9000, "mark", "restored", "", ""),
        (9500, "auth", "labb-1-3", "b", "ok"),
    )

    start, end = A.window_bounds(r, "cut", "restored")
    sel = A.select(r, start, end)

    assert [x.id for x in sel] == ["labb-1-2"]
    assert A.longest_auth_gap(sel, start, end).seconds == 7.5


def test_loss_counts_missing_duplicates_and_unacked():
    r = rows(
        (1, "acct-start", "labb-1-1", "b", "ok"),
        (2, "acct-start", "labb-1-2", "b", "ok"),
        (3, "acct-start", "labb-1-3", "b", "timeout"),
        (4, "auth", "labb-1-1", "b", "ok"),
        (5, "syslog", "labb-1-1", "b", "sent"),
    )
    stored = A.load_stored([
        "acct-start\tlabb-1-1",
        "acct-start\tlabb-1-1",
        "acct-start\tlabb-1-3",
        "postauth\tlabb-1-1",
        "syslog\tlabsim: labb-1-1",
    ])

    loss = A.loss_summary(r, stored)

    assert loss["acct-start"]["missing"] == 1
    assert loss["acct-start"]["missing_sample"] == ["labb-1-2"]
    assert loss["acct-start"]["duplicates"] == 1
    assert loss["acct-start"]["stored_unacked"] == 1
    assert loss["postauth"]["missing"] == 0
    assert loss["syslog"]["missing"] == 0


def test_cli_prints_a_report(tmp_path):
    csv = tmp_path / "sim-b.csv"
    csv.write_text("1000,auth,labb-1-1,b,ok\n2000,auth,labb-1-2,b,ok\n")
    stored = tmp_path / "stored.txt"
    stored.write_text("postauth\tlabb-1-1\npostauth\tlabb-1-2\n")

    out = subprocess.run(
        ["python3", str(LAB / "analyze.py"), "--csv", str(csv), "--stored", str(stored)],
        capture_output=True, text=True,
    )

    assert out.returncode == 0, out.stderr
    assert "[sim-b] auth attempts=2 ok=2" in out.stdout
    assert re.search(r"^postauth\s+2\s+2\s+2\s+0", out.stdout, re.M)
