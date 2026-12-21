"""Replica update agent (#252): scripts/deploy/update-agent.sh and its installer.

Same approach as test_deploy_runner_250.py: bash against a throwaway git
repository (bare origin with tags v1.0.0 and v1.1.0, and a clone the agent
updates) and a fake `docker` first on PATH. The fake models one replica: it
answers the order/beacon query from a JSON config, `compose up` swaps the
running code to the checked-out release, `compose up --no-build` brings back
the retagged rollback images, and each gate probe answers from that state.
"""

from __future__ import annotations

import getpass
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "deploy" / "update-agent.sh"
INSTALLER = REPO_ROOT / "scripts" / "deploy" / "install-update-agent.sh"

USER = getpass.getuser()
PROGRESS_IMAGES = "zeroradius-radius zeroradius-syslog"
IMAGES = {"radius-server": "zeroradius-radius", "radius-syslog": "zeroradius-syslog"}

FAKE_DOCKER = r'''#!{python}
import json, re, sys
cfg_path, state_path, calls_path = {cfg!r}, {state!r}, {calls!r}
cfg = json.load(open(cfg_path))
try:
    st = json.load(open(state_path))
except (OSError, ValueError):
    st = {{"deployed": "old"}}
args = sys.argv[1:]
data = sys.stdin.read() if "-i" in args else ""
with open(calls_path, "a") as fh:
    fh.write(json.dumps({{"args": args, "stdin": data}}) + "\n")
text = " ".join(args) + "\n" + data
new = st["deployed"] == "new"
fail = set(cfg.get("fail_on_new", [])) if new else set()
version = cfg["new"] if new else cfg["old"]
out, code = "", 0

def save():
    json.dump(st, open(state_path, "w"))

if args[0] == "compose":
    if "build" in args and cfg.get("build_sleep"):
        import time
        time.sleep(cfg["build_sleep"])
    elif "build" in args and cfg.get("build_fails"):
        code = 1
    elif "up" in args:
        if "--no-build" in args:
            st["deployed"] = "old"
            if cfg.get("rollback_up_fails"):
                code = 1
        elif cfg.get("up_fails"):
            code = 1
        else:
            st["deployed"] = "new"
        save()
elif args[0] == "tag":
    if cfg.get("tag_fails"):
        code = 1
elif args[0] == "inspect":
    name = args[-1]
    if cfg.get("inspect_fails"):
        code = 1
    elif "Config.Image" in text:
        out = {{"radius-server": "zeroradius-radius", "radius-syslog": "zeroradius-syslog"}}[name] + "\n"
    elif "{{{{.Image}}}}" in text:
        out = "sha256:id-" + name + "\n"
    elif "containers" in fail:
        out = "running unhealthy\n"
    else:
        out = "running healthy\n" if name == "radius-db" else "running \n"
elif args[0] == "exec":
    if "/usr/local/lib/zr/VERSION" in text:
        out = version + "\n"
    elif "FROM update_orders" in text:
        order = cfg.get("order")
        m = re.search(r"node_name = '((?:[^']|'')*)'", text)
        if order and m and m.group(1) == order["node_name"] and order["state"] in ("pending", "running"):
            out = "\t".join(str(order[k]) for k in ("id", "state", "version", "tag", "commit_sha", "live")) + "\n"
    elif "SHOW REPLICA STATUS" in text:
        io = "No" if "repl_io" in fail else "Yes"
        lag = cfg.get("lag", 0) if "lag" not in fail else 999
        out = ("*************************** 1. row ***************************\n"
               "                Slave_IO_State: Waiting for master to send event\n"
               "           Slave_IO_Running: " + io + "\n"
               "          Slave_SQL_Running: Yes\n"
               "      Slave_SQL_Running_State: Slave has read all relay log\n"
               "      Seconds_Behind_Master: " + str(lag) + "\n")
        if re.search(r"mariadb\b[^']*\s-N\b", text):
            # --skip-column-names drops the labels of vertical (\\G) output.
            out = "\n".join(re.sub(r"^\s*\w+: ", "", line) for line in out.splitlines()) + "\n"
    elif "radclient" in text:
        out = ("failed" if "status_server" in fail else cfg.get("status_server", "ok")) + "\n"
    elif "node_heartbeats" in text:
        out = (cfg["old"] if "heartbeat" in fail else version) + "\n"
    else:
        sys.stderr.write("fake docker: no answer for: " + text[:300] + "\n")
        code = 97
else:
    sys.stderr.write("fake docker: unknown command " + args[0] + "\n")
    code = 97
sys.stdout.write(out)
sys.exit(code)
'''


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
        env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.net",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.net"},
    ).stdout.strip()


class Node:
    def __init__(self, tmp: Path, order: dict | None = "default", role: str = "replica",
                 report: str | None = None, **cfg):
        self.tmp = tmp
        origin = tmp / "origin.git"
        seed = tmp / "seed"
        self.repo = tmp / "zeroradius"
        _git(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        _git(tmp, "init", "-q", "-b", "main", str(seed))
        (seed / "VERSION.txt").write_text("1.0.0\n")
        _git(seed, "add", "-A")
        _git(seed, "commit", "-q", "-m", "v1.0.0")
        _git(seed, "tag", "v1.0.0")
        (seed / "VERSION.txt").write_text("1.1.0\n")
        _git(seed, "add", "-A")
        _git(seed, "commit", "-q", "-m", "v1.1.0")
        _git(seed, "tag", "v1.1.0")
        _git(seed, "remote", "add", "origin", str(origin))
        _git(seed, "push", "-q", "origin", "main", "--tags")
        _git(tmp, "clone", "-q", str(origin), str(self.repo))
        _git(self.repo, "checkout", "-q", "--detach", "v1.0.0")
        (self.repo / ".env").write_text(f"NODE_ROLE={role}\nNODE_NAME=site-b\nHEARTBEAT_INTERVAL=1\n")
        self.old_commit = _git(self.repo, "rev-parse", "HEAD")
        self.new_commit = _git(self.repo, "rev-parse", "v1.1.0^{commit}")
        self.report_dir = self.repo / ".update-agent"
        self.report_dir.mkdir()
        if order == "default":
            order = {"id": 7, "node_name": "site-b", "state": "pending", "version": "1.1.0",
                     "tag": "v1.1.0", "commit_sha": self.new_commit, "live": 1}
        if report:
            (self.report_dir / "report").write_text(report + "\n")
        self.cfg = {"old": "1.0.0", "new": "1.1.0", "order": order, **cfg}
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.calls_path = tmp / "calls.jsonl"
        (tmp / "cfg.json").write_text(json.dumps(self.cfg))
        fake = self.bin / "docker"
        fake.write_text(FAKE_DOCKER.format(
            python=sys.executable, cfg=str(tmp / "cfg.json"),
            state=str(tmp / "state.json"), calls=str(self.calls_path),
        ))
        fake.chmod(0o755)

    @property
    def env(self) -> dict:
        return {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "UPDATE_AGENT_ROOT": str(self.repo),
            "UPDATE_AGENT_COMPOSE": "docker compose",
            "UPDATE_AGENT_HEALTH_TIMEOUT": "2",
            "UPDATE_AGENT_POLL_INTERVAL": "0",
            "UPDATE_AGENT_HEARTBEAT_MARGIN": "0",
        }

    def run(self, *args: str, **env) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(SCRIPT), *args], env={**self.env, **env}, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60,
        )

    def set_order(self, **fields) -> None:
        self.cfg["order"] = {**self.cfg["order"], **fields}
        (self.tmp / "cfg.json").write_text(json.dumps(self.cfg))

    @property
    def report(self) -> str | None:
        path = self.report_dir / "report"
        return path.read_text().strip() if path.exists() else None

    @property
    def calls(self) -> list[list[str]]:
        if not self.calls_path.exists():
            return []
        return [json.loads(line)["args"] for line in self.calls_path.read_text().splitlines()]

    @property
    def stdins(self) -> list[str]:
        if not self.calls_path.exists():
            return []
        return [json.loads(line)["stdin"] for line in self.calls_path.read_text().splitlines()]

    def calls_with(self, *words: str) -> list[list[str]]:
        return [c for c in self.calls if all(w in c for w in words)]

    def index(self, *words: str) -> int:
        for i, c in enumerate(self.calls):
            if all(w in c for w in words):
                return i
        raise AssertionError(f"no call with {words}: {self.calls}")

    @property
    def head(self) -> str:
        return _git(self.repo, "rev-parse", "HEAD")

    def assert_nothing_changed(self) -> None:
        assert not self.calls_with("tag")
        assert not self.calls_with("compose")
        assert self.head == self.old_commit


def _result(proc: subprocess.CompletedProcess) -> str:
    lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT:")]
    assert len(lines) == 1, proc.stdout + proc.stderr
    return lines[0]


def _running(node: Node) -> Node:
    node.set_order(state="running")
    (node.report_dir / "report").write_text("7:claim\n")
    return node


# --------------------------------------------------------------- refused ---


def test_refuses_on_a_primary(tmp_path):
    node = Node(tmp_path, role="primary")
    proc = node.run()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "not a replica" in proc.stderr
    assert not node.calls
    assert node.report is None


def test_role_from_the_environment_wins_like_start_sh(tmp_path):
    node = Node(tmp_path)
    proc = node.run(NODE_ROLE="primary")
    assert proc.returncode == 2
    assert not node.calls


def test_order_for_another_node_is_neither_read_nor_acted_on(tmp_path):
    node = Node(tmp_path, order={"id": 9, "node_name": "site-c", "state": "pending", "version": "1.1.0",
                                 "tag": "v1.1.0", "commit_sha": "x", "live": 1})
    proc = node.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert node.report is None
    node.assert_nothing_changed()
    # The query is addressed to this node only.
    (query,) = [s for s in node.stdins if "update_orders" in s]
    assert "node_name = 'site-b'" in query
    assert "state IN ('pending', 'running')" in query
    assert "ha_beacon" in query and "ORDER BY o.id DESC LIMIT 1" in query


def test_node_name_is_quoted_in_the_query(tmp_path):
    node = Node(tmp_path)
    (node.repo / ".env").write_text("NODE_ROLE=replica\nNODE_NAME=o'brien\nHEARTBEAT_INTERVAL=1\n")
    node.run()
    (query,) = [s for s in node.stdins if "update_orders" in s]
    assert "node_name = 'o''brien'" in query


@pytest.mark.parametrize(
    "fields, reason",
    [
        ({"tag": "v1.1"}, "not a release tag"),
        ({"tag": "1.1.0", "version": "1.1.0"}, "not a release tag"),
        ({"tag": "v1.1.0; rm -rf /"}, "not a release tag"),
        ({"tag": "v9.9.9", "version": "9.9.9"}, "not found in origin"),
        ({"commit_sha": "0" * 40}, "the order recorded"),
        ({"version": "1.2.0"}, "version '1.2.0' is not the tag v1.1.0 without v"),
    ],
)
def test_a_refused_order_is_reported_failed_and_changes_nothing(tmp_path, fields, reason):
    node = Node(tmp_path)
    node.set_order(**fields)

    proc = node.run()

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert reason in proc.stdout
    assert _result(proc).startswith("RESULT: refused order 7: ")
    assert node.report == "7:failed"
    node.assert_nothing_changed()


def test_a_transient_fetch_failure_is_retried_not_reported(tmp_path):
    node = Node(tmp_path)
    _git(node.repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    proc = node.run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "cannot fetch tags" in _result(proc)
    assert node.report is None
    node.assert_nothing_changed()
    # The same for an order that is already claimed.
    _running(node)
    proc = node.run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert node.report == "7:claim"
    assert not (node.report_dir / "progress").exists()


def test_a_dirty_worktree_refuses_the_order(tmp_path):
    node = Node(tmp_path)
    (node.repo / "VERSION.txt").write_text("edited\n")
    proc = node.run()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "uncommitted changes" in proc.stdout
    assert node.report == "7:failed"
    assert not node.calls_with("compose")


# ---------------------------------------------------------------- claim ---


def test_expired_pending_order_is_ignored(tmp_path):
    node = Node(tmp_path)
    node.set_order(live=0)
    proc = node.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert node.report is None
    node.assert_nothing_changed()
    assert len(proc.stdout.strip().splitlines()) <= 1


def test_expiry_is_judged_by_the_beacon_query_not_the_local_clock(tmp_path):
    node = Node(tmp_path)
    node.run()
    (query,) = [s for s in node.stdins if "update_orders" in s]
    assert "o.expires_at > b.beat_at" in query
    assert "NOW()" not in query.upper() and "UTC_TIMESTAMP" not in query.upper()


def test_valid_pending_order_is_claimed_without_building(tmp_path):
    node = Node(tmp_path)

    proc = node.run()

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: claimed order 7 (v1.1.0)"
    assert node.report == "7:claim"
    node.assert_nothing_changed()
    assert not (node.report_dir / "progress").exists()
    assert not list(node.report_dir.glob("report.tmp.*"))


def test_pending_order_with_the_claim_already_reported_waits(tmp_path):
    node = Node(tmp_path, report="7:claim")
    proc = node.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert node.report == "7:claim"
    node.assert_nothing_changed()
    assert len(proc.stdout.strip().splitlines()) <= 1


def test_no_order_is_quiet(tmp_path):
    node = Node(tmp_path, order=None)
    proc = node.run()
    assert proc.returncode == 0
    assert proc.stdout == "" and proc.stderr == ""
    node.assert_nothing_changed()


def test_dry_run_of_a_valid_pending_order_reports_nothing(tmp_path):
    node = Node(tmp_path)
    proc = node.run("--dry-run")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "would report 7:claim" in proc.stdout
    assert node.report is None


# --------------------------------------------------------------- running ---


def test_running_order_with_a_final_report_waits_for_the_primary(tmp_path):
    node = Node(tmp_path)
    node.set_order(state="running")
    (node.report_dir / "report").write_text("7:succeeded\n")
    proc = node.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    node.assert_nothing_changed()
    assert node.report == "7:succeeded"


def test_running_order_without_a_claim_is_reported_failed(tmp_path):
    node = Node(tmp_path)
    node.set_order(state="running")
    proc = node.run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: failed: the agent has no claim for order 7"
    assert node.report == "7:failed"
    node.assert_nothing_changed()


def test_running_order_with_the_claim_updates_the_replica(tmp_path):
    node = _running(Node(tmp_path))

    proc = node.run()

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: updated to v1.1.0 (was v1.0.0)"
    assert node.report == "7:succeeded"
    assert not (node.report_dir / "progress").exists()
    assert node.head == node.new_commit
    for name, image in IMAGES.items():
        # The image the container runs (its ID), not whatever :latest is now.
        assert ["tag", f"sha256:id-{name}", f"{image}:rollback-v1.0.0"] in node.calls
    assert node.index("tag") < node.index("compose", "build") < node.index("compose", "up")
    assert not node.calls_with("compose", "--no-build")
    # A replica never migrates or downgrades: its schema arrives by replication.
    assert not any("alembic" in " ".join(c) for c in node.calls)
    assert any("SHOW REPLICA STATUS" in s for s in node.stdins)
    assert proc.stdout.strip().splitlines()[-1] == _result(proc)


def test_progress_is_written_before_anything_changes(tmp_path):
    node = _running(Node(tmp_path, build_sleep=20))
    proc = subprocess.Popen(
        ["bash", str(SCRIPT)], env=node.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.time() + 20
    while not node.calls_with("compose", "build"):
        assert time.time() < deadline, "build never started"
        time.sleep(0.1)
    progress = (node.report_dir / "progress").read_text().split()
    proc.kill()
    proc.communicate()
    assert progress[:2] == ["7", "1.0.0"]
    assert progress[3:] == ["zeroradius-radius", "zeroradius-syslog"]
    # Written only after every rollback tag succeeded.
    assert len(node.calls_with("tag")) == 2


def test_dry_run_of_a_running_order_prints_the_plan_and_changes_nothing(tmp_path):
    node = _running(Node(tmp_path))
    proc = node.run("--dry-run")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "v1.0.0 -> v1.1.0" in proc.stdout
    assert "dry run: nothing was changed" in proc.stdout
    node.assert_nothing_changed()
    assert node.report == "7:claim"
    assert not (node.report_dir / "progress").exists()


def test_already_running_target_reports_succeeded_after_the_gate(tmp_path):
    node = _running(Node(tmp_path, old="1.1.0"))
    (node.tmp / "state.json").write_text(json.dumps({"deployed": "old"}))
    proc = node.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "nothing to change" in _result(proc)
    assert node.report == "7:succeeded"
    assert not node.calls_with("tag")
    assert not node.calls_with("compose")


def test_running_order_is_revalidated_before_the_update(tmp_path):
    node = _running(Node(tmp_path))
    node.set_order(commit_sha="0" * 40)
    proc = node.run()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert node.report == "7:failed"
    node.assert_nothing_changed()


# ----------------------------------------------------------- rolled back ---


@pytest.mark.parametrize(
    "check, reason",
    [
        ("containers", "containers"),
        ("repl_io", "replication: IO No"),
        ("lag", "replication: lag 999 s"),
        ("status_server", "Status-Server"),
        ("heartbeat", "heartbeat"),
    ],
)
def test_failed_health_gate_rolls_back(tmp_path, check, reason):
    node = _running(Node(tmp_path, fail_on_new=[check]))

    proc = node.run()

    assert proc.returncode == 3, proc.stdout + proc.stderr
    result = _result(proc)
    assert result.startswith("RESULT: rolled_back to v1.0.0: health check failed: "), result
    assert reason in result
    assert node.report == "7:rolled_back"
    assert not (node.report_dir / "progress").exists()
    assert node.head == node.old_commit
    assert ["tag", "zeroradius-radius:rollback-v1.0.0", "zeroradius-radius:latest"] in node.calls
    assert node.index("tag", "zeroradius-radius:latest") < node.index("compose", "--no-build")


def test_disabled_status_server_does_not_block(tmp_path):
    node = _running(Node(tmp_path, status_server="disabled"))
    proc = node.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_lag_limit_is_configurable(tmp_path):
    node = _running(Node(tmp_path, lag=30))
    proc = node.run(UPDATE_AGENT_MAX_LAG="10")
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "lag 30 s (limit 10 s)" in _result(proc)


def test_failed_start_rolls_back(tmp_path):
    node = _running(Node(tmp_path, up_fails=True))
    proc = node.run()
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "start failed" in _result(proc)
    assert node.report == "7:rolled_back"
    assert node.head == node.old_commit


def test_failed_rollback_start_is_reported_failed_and_keeps_progress(tmp_path):
    node = _running(Node(tmp_path, fail_on_new=["heartbeat"], rollback_up_fails=True))
    proc = node.run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _result(proc).startswith("RESULT: failed: ")
    assert "did not start" in _result(proc)
    assert node.report == "7:failed"
    assert (node.report_dir / "progress").exists()


def test_failed_build_leaves_the_running_version(tmp_path):
    node = _running(Node(tmp_path, build_fails=True))

    proc = node.run()

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: failed: build failed; v1.0.0 is still running"
    assert node.report == "7:failed"
    assert node.head == node.old_commit
    assert not (node.report_dir / "progress").exists()
    assert not node.calls_with("compose", "up")
    assert ["tag", "zeroradius-radius:rollback-v1.0.0", "zeroradius-radius:latest"] in node.calls


def test_failed_image_tag_changes_nothing_and_reports_failed(tmp_path):
    node = _running(Node(tmp_path, tag_fails=True))
    proc = node.run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert node.report == "7:failed"
    assert node.head == node.old_commit
    assert not node.calls_with("compose")
    assert not (node.report_dir / "progress").exists()


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_interrupt_during_the_build_rolls_back(tmp_path, sig):
    node = _running(Node(tmp_path, build_sleep=20))
    proc = subprocess.Popen(
        ["bash", str(SCRIPT)], env=node.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.time() + 20
    while not node.calls_with("compose", "build"):
        assert time.time() < deadline, "build never started"
        time.sleep(0.1)
    started = time.time()
    proc.send_signal(getattr(signal, sig))
    out, err = proc.communicate(timeout=30)

    assert time.time() - started < 15, "the agent waited for the build to finish"
    assert proc.returncode == 3, out + err
    assert _result(subprocess.CompletedProcess([], 3, out, err)) == (
        f"RESULT: rolled_back to v1.0.0: interrupted ({sig})"
    )
    assert node.report == "7:rolled_back"
    assert node.head == node.old_commit
    assert ["tag", "zeroradius-radius:rollback-v1.0.0", "zeroradius-radius:latest"] in node.calls
    assert not (node.repo / ".update-agent.lock").exists()


# ------------------------------------------------------------- recovery ---


def test_progress_file_at_start_rolls_back_first(tmp_path):
    node = _running(Node(tmp_path))
    # A previous run died after checking out v1.1.0 and starting it.
    _git(node.repo, "checkout", "-q", "--detach", "v1.1.0")
    (tmp_path / "state.json").write_text(json.dumps({"deployed": "new"}))
    (node.report_dir / "progress").write_text(f"7 1.0.0 {node.old_commit} {PROGRESS_IMAGES}\n")

    proc = node.run()

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: rolled_back to v1.0.0: an earlier run of order 7 was interrupted"
    assert node.report == "7:rolled_back"
    assert not (node.report_dir / "progress").exists()
    assert node.head == node.old_commit
    assert ["tag", "zeroradius-radius:rollback-v1.0.0", "zeroradius-radius:latest"] in node.calls
    # Nothing new was started: the order is not read again before the rollback.
    assert not node.calls_with("compose", "build")
    assert not any("update_orders" in s for s in node.stdins)


def test_progress_of_an_order_already_reported_succeeded_is_just_removed(tmp_path):
    node = Node(tmp_path, order=None, report="7:succeeded")
    (node.report_dir / "progress").write_text(f"7 1.0.0 {node.old_commit} {PROGRESS_IMAGES}\n")
    proc = node.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (node.report_dir / "progress").exists()
    assert node.report == "7:succeeded"
    assert not node.calls_with("tag")
    assert not node.calls_with("compose")


def test_unreadable_progress_with_a_readable_order_is_reported_failed_and_moved_aside(tmp_path):
    node = _running(Node(tmp_path))
    (node.report_dir / "progress").write_text("7 garbage\n")
    proc = node.run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "progress is unreadable" in _result(proc)
    assert node.report == "7:failed"
    assert not (node.report_dir / "progress").exists()
    assert (node.report_dir / "progress.bad").read_text() == "7 garbage\n"
    assert not node.calls_with("compose")
    # The next run is not stuck on it.
    assert node.run().returncode == 0


def test_unreadable_progress_without_an_order_id_is_moved_aside(tmp_path):
    node = Node(tmp_path)
    (node.report_dir / "progress").write_text("garbage\n")
    proc = node.run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert node.report is None
    assert (node.report_dir / "progress.bad").exists()
    assert not (node.report_dir / "progress").exists()


def test_recovery_without_the_rollback_tags_reports_failed_and_clears_progress(tmp_path):
    # A crash after the progress file but before the tags existed (B2 probe 1).
    node = _running(Node(tmp_path, tag_fails=True))
    _git(node.repo, "checkout", "-q", "--detach", "v1.1.0")
    (node.report_dir / "progress").write_text(f"7 1.0.0 {node.old_commit} {PROGRESS_IMAGES}\n")

    proc = node.run()

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "rollback-v1.0.0" in _result(proc)
    assert node.report == "7:failed"
    assert not (node.report_dir / "progress").exists()
    assert node.head == node.old_commit
    assert not node.calls_with("compose", "up")


def test_recovery_does_not_depend_on_the_running_containers(tmp_path):
    # `up -d` killed mid-recreate: radius-server is gone (B2 probe 2).
    node = _running(Node(tmp_path, inspect_fails=True))
    _git(node.repo, "checkout", "-q", "--detach", "v1.1.0")
    (tmp_path / "state.json").write_text(json.dumps({"deployed": "new"}))
    (node.report_dir / "progress").write_text(f"7 1.0.0 {node.old_commit} {PROGRESS_IMAGES}\n")

    proc = node.run()

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert node.report == "7:rolled_back"
    assert not (node.report_dir / "progress").exists()
    assert node.head == node.old_commit
    assert ["tag", "zeroradius-radius:rollback-v1.0.0", "zeroradius-radius:latest"] in node.calls
    assert ["tag", "zeroradius-syslog:rollback-v1.0.0", "zeroradius-syslog:latest"] in node.calls


def test_a_stale_lock_does_not_block_crash_recovery(tmp_path):
    # A run killed with SIGKILL leaves its lock behind (B1 probe).
    for n, owner in enumerate([None, "999999", "garbage"]):
        node = _running(Node(tmp_path / f"n{n}") if (tmp_path / f"n{n}").mkdir() is None else None)
        _git(node.repo, "checkout", "-q", "--detach", "v1.1.0")
        (node.tmp / "state.json").write_text(json.dumps({"deployed": "new"}))
        (node.report_dir / "progress").write_text(f"7 1.0.0 {node.old_commit} {PROGRESS_IMAGES}\n")
        lock = node.repo / ".update-agent.lock"
        lock.mkdir()
        if owner:
            (lock / "pid").write_text(owner + "\n")

        proc = node.run()

        assert proc.returncode == 3, proc.stdout + proc.stderr
        assert node.report == "7:rolled_back"
        assert not (node.report_dir / "progress").exists()
        assert node.head == node.old_commit
        assert not lock.exists()


def test_the_lock_records_the_owner_pid(tmp_path):
    node = _running(Node(tmp_path, build_sleep=20))
    proc = subprocess.Popen(
        ["bash", str(SCRIPT)], env=node.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.time() + 20
    while not node.calls_with("compose", "build"):
        assert time.time() < deadline, "build never started"
        time.sleep(0.1)
    assert (node.repo / ".update-agent.lock" / "pid").read_text().strip() == str(proc.pid)
    proc.kill()
    proc.communicate()


# ---------------------------------------------------------- locks, setup ---


def test_refuses_while_another_agent_run_is_active(tmp_path):
    node = Node(tmp_path)
    (node.repo / ".update-agent.lock").mkdir()
    (node.repo / ".update-agent.lock" / "pid").write_text(f"{os.getpid()}\n")
    proc = node.run()
    assert proc.returncode == 2
    assert "another update agent run is active" in proc.stderr
    assert (node.repo / ".update-agent.lock").exists()
    assert not node.calls


def test_refuses_while_a_deploy_runs(tmp_path):
    node = Node(tmp_path)
    (node.repo / ".deploy.lock").mkdir()
    proc = node.run()
    assert proc.returncode == 2
    assert "a deploy is running" in proc.stderr
    assert (node.repo / ".deploy.lock").exists()
    assert not (node.repo / ".update-agent.lock").exists()
    assert not node.calls


def test_lock_is_released_after_a_run(tmp_path):
    node = Node(tmp_path)
    node.run()
    assert not (node.repo / ".update-agent.lock").exists()


def test_missing_report_directory_points_to_the_installer(tmp_path):
    node = Node(tmp_path)
    (node.report_dir).rmdir()
    proc = node.run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "install-update-agent.sh" in proc.stderr
    assert not node.calls


def test_refuses_a_gate_shorter_than_the_heartbeat_interval(tmp_path):
    node = Node(tmp_path)
    (node.repo / ".env").write_text("NODE_ROLE=replica\nNODE_NAME=site-b\nHEARTBEAT_INTERVAL=600\n")
    proc = node.run(UPDATE_AGENT_HEARTBEAT_MARGIN="60", UPDATE_AGENT_HEALTH_TIMEOUT="300")
    assert proc.returncode == 2
    assert "UPDATE_AGENT_HEALTH_TIMEOUT (300 s) must be at least HEARTBEAT_INTERVAL + 60 s (660 s)" in proc.stderr
    assert not node.calls


def test_scripts_are_executable_and_pass_bash_syntax_check():
    for path in (SCRIPT, INSTALLER, SCRIPT.parent / "lib.sh", SCRIPT.parent / "deploy.sh"):
        assert subprocess.run(["bash", "-n", str(path)]).returncode == 0
    assert os.access(SCRIPT, os.X_OK) and os.access(INSTALLER, os.X_OK)


# ------------------------------------------------------------- installer ---


class Install:
    def __init__(self, tmp: Path, role: str = "replica", groups: str | None = None):
        self.tmp = tmp
        self.root = tmp / "zeroradius"
        self.root.mkdir()
        (self.root / ".env").write_text(f"NODE_ROLE={role}\n")
        self.units = tmp / "units"
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.log = tmp / "systemctl.log"
        systemctl = self.bin / "systemctl"
        systemctl.write_text(f'#!/bin/sh\necho "$@" >> {self.log}\n')
        systemctl.chmod(0o755)
        fake_id = self.bin / "id"
        fake_id.write_text(f'#!/bin/sh\necho "{groups or USER + " docker"}"\n')
        fake_id.chmod(0o755)

    def run(self, *args: str, sudo_user: str | None = USER) -> subprocess.CompletedProcess:
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self.tmp),
            "UPDATE_AGENT_ROOT": str(self.root), "UPDATE_AGENT_SYSTEMD_DIR": str(self.units),
            "SYSTEMCTL": str(self.bin / "systemctl"),
        }
        if sudo_user:
            env["SUDO_USER"] = sudo_user
        return subprocess.run(["bash", str(INSTALLER), *args], env=env, capture_output=True,
                              text=True, timeout=60)

    @property
    def systemctl_calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


def test_installer_renders_the_units_and_enables_the_timer(tmp_path):
    inst = Install(tmp_path)

    proc = inst.run()

    assert proc.returncode == 0, proc.stdout + proc.stderr
    service = (inst.units / "zr-update-agent.service").read_text()
    assert f"User={USER}" in service
    assert f"WorkingDirectory={inst.root}" in service
    assert f"ExecStart=/usr/bin/env bash {inst.root}/scripts/deploy/update-agent.sh" in service
    assert "Type=oneshot" in service and "TimeoutStartSec=3600" in service
    assert "TimeoutStopSec=600" in service
    assert "KillSignal=SIGTERM" in service
    assert "@USER@" not in service and "@ROOT@" not in service
    timer = (inst.units / "zr-update-agent.timer").read_text()
    assert "OnBootSec=60" in timer and "OnUnitActiveSec=30s" in timer and "AccuracySec=5s" in timer
    assert inst.systemctl_calls == ["daemon-reload", "enable --now zr-update-agent.timer"]
    report_dir = inst.root / ".update-agent"
    assert report_dir.is_dir() and report_dir.stat().st_mode & 0o777 == 0o755
    # The radius container must be recreated to mount .update-agent.
    assert f"cd {inst.root} && bash scripts/start.sh up -d" in proc.stdout


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"role": "primary"}, "not a replica"),
        ({"groups": "nobody wheel"}, "not in the docker group"),
    ],
)
def test_installer_refuses_a_primary_or_a_user_without_docker(tmp_path, kwargs, message):
    inst = Install(tmp_path, **kwargs)
    proc = inst.run()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert message in proc.stderr
    assert not inst.units.exists()
    assert inst.systemctl_calls == []
    assert not (inst.root / ".update-agent").exists()


@pytest.mark.parametrize("sudo_user", [None, "root"])
def test_installer_refuses_root_without_a_sudo_user(tmp_path, sudo_user):
    inst = Install(tmp_path)
    proc = inst.run(sudo_user=sudo_user)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "not as root" in proc.stderr
    assert inst.systemctl_calls == []


@pytest.mark.parametrize("name", ["a&b", "a|b", "with space"])
def test_installer_refuses_a_root_path_it_cannot_render(tmp_path, name):
    inst = Install(tmp_path / name if (tmp_path / name).mkdir() is None else None)
    proc = inst.run()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "characters" in proc.stderr
    assert not inst.units.exists()
    assert inst.systemctl_calls == []


def test_installer_uninstall_disables_and_removes_the_units(tmp_path):
    inst = Install(tmp_path)
    assert inst.run().returncode == 0
    inst.log.unlink()

    proc = inst.run("--uninstall")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (inst.units / "zr-update-agent.service").exists()
    assert not (inst.units / "zr-update-agent.timer").exists()
    assert inst.systemctl_calls == ["disable --now zr-update-agent.timer", "daemon-reload"]
    assert (inst.root / ".update-agent").is_dir()
