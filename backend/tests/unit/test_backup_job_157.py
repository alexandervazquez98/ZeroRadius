"""Backup job (#157): scripts/backup/zr-backup.sh with fake MariaDB tools.

The job runs inside the `backup` service. These tests run it on the host with
fake `mariadb` / `mariadb-backup` binaries first on PATH, temporary backup,
state and data directories, and a fixed clock (ZR_NOW, epoch seconds UTC).
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "backup" / "zr-backup.sh"

# 2026-12-05 12:00:00 UTC
NOON = 1796472000
DAY = 86400

FAKE_MARIADB = """#!/bin/sh
echo "mariadb $*" >> "$FAKE_DIR/calls"
if [ -f "$FAKE_DIR/db_down" ]; then
    echo "ERROR 2002 (HY000): Can't connect to server on 'db'" >&2
    exit 1
fi
case "$*" in
    *"SHOW MASTER STATUS"*) cat "$FAKE_DIR/master_status" ;;
    *"SHOW BINARY LOGS"*) cat "$FAKE_DIR/binary_logs" ;;
    *"FLUSH BINARY LOGS"*) ;;
    *) echo "fake mariadb: unexpected $*" >&2; exit 97 ;;
esac
"""

FAKE_BACKUP = """#!/bin/sh
echo "mariadb-backup $*" >> "$FAKE_DIR/calls"
if [ -f "$FAKE_DIR/backup_fail" ]; then
    echo "[00] mariadb-backup: Got error 1045: Access denied for user 'root'" >&2
    exit 1
fi
printf 'MBSTREAM-DATA'
"""


class Node:
    def __init__(self, tmp: Path):
        self.root = tmp
        self.fake = tmp / "fake"
        self.bin = tmp / "bin"
        self.backups = tmp / "backups"
        self.state = tmp / "state"
        self.data = tmp / "data"
        for d in (self.fake, self.bin, self.backups, self.state, self.data):
            d.mkdir()
        for name, body in (("mariadb", FAKE_MARIADB), ("mariadb-backup", FAKE_BACKUP)):
            path = self.bin / name
            path.write_text(body)
            path.chmod(0o755)
        self.set_binlogs(["mysql-bin.000001"], position=400)

    def set_binlogs(self, names: list[str], position: int) -> None:
        """Server binlogs: every name exists in the data dir; the last is active."""
        for name in names:
            f = self.data / name
            if not f.exists():
                f.write_bytes(b"BINLOG " + name.encode())
        (self.fake / "binary_logs").write_text("".join(f"{n}\t100\n" for n in names))
        (self.fake / "master_status").write_text(f"{names[-1]}\t{position}\t\t\n")

    def run(self, *args: str, now: int = NOON, **env: str) -> subprocess.CompletedProcess:
        full_env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "FAKE_DIR": str(self.fake),
            "ZR_BACKUP_DIR": str(self.backups),
            "ZR_STATE_DIR": str(self.state),
            "ZR_DATADIR": str(self.data),
            "ZR_NOW": str(now),
            "MYSQL_ROOT_PASSWORD": "s3cret'pw",
            **env,
        }
        return subprocess.run(
            ["bash", str(SCRIPT), *args], env=full_env, capture_output=True, text=True, timeout=30
        )

    def calls(self) -> str:
        path = self.fake / "calls"
        return path.read_text() if path.exists() else ""

    def state_json(self, kind: str) -> dict:
        return json.loads((self.state / f"{kind}.json").read_text())

    def fulls(self) -> list[str]:
        d = self.backups / "full"
        return sorted(p.name for p in d.iterdir()) if d.exists() else []


@pytest.fixture
def node(tmp_path: Path) -> Node:
    return Node(tmp_path)


def _put_full(node: Node, name: str) -> Path:
    d = node.backups / "full"
    d.mkdir(exist_ok=True)
    path = d / name
    path.write_bytes(gzip.compress(b"OLD"))
    return path


# --- full backup (S1) --------------------------------------------------------


def test_full_writes_a_compressed_stream_named_by_utc_time(node: Node):
    result = node.run("full")

    assert result.returncode == 0, result.stderr
    assert node.fulls() == ["20261205T120000Z.mbstream.gz"]
    data = gzip.decompress((node.backups / "full" / "20261205T120000Z.mbstream.gz").read_bytes())
    assert data == b"MBSTREAM-DATA"
    state = node.state_json("full")
    assert state["ok"] is True
    assert state["last_success"] == "2026-12-05T12:00:00Z"
    assert state["file"] == "20261205T120000Z.mbstream.gz"
    assert state["error"] is None
    # The password reaches the tools through a defaults file, never argv.
    assert "s3cret" not in node.calls()
    assert "--stream=mbstream" in node.calls()


def test_failed_full_keeps_no_file_and_records_the_error(node: Node):
    assert node.run("full", now=NOON - DAY).returncode == 0
    (node.fake / "backup_fail").touch()

    result = node.run("full")

    assert result.returncode == 1
    assert node.fulls() == ["20261204T120000Z.mbstream.gz"]  # no partial left
    state = node.state_json("full")
    assert state["ok"] is False
    assert "Access denied" in state["error"]
    assert state["last_attempt"] == "2026-12-05T12:00:00Z"
    assert state["last_success"] == "2026-12-04T12:00:00Z"


def test_retention_drops_old_fulls_and_binlogs_but_keeps_the_newest(node: Node):
    old = _put_full(node, "20261125T023000Z.mbstream.gz")  # 10 days old
    _put_full(node, "20261201T023000Z.mbstream.gz")  # within 7 days
    binlogs = node.backups / "binlogs"
    binlogs.mkdir()
    before = binlogs / "mysql-bin.000001"
    after = binlogs / "mysql-bin.000002"
    for f in (before, after):
        f.write_bytes(b"x")
    os.utime(before, (NOON - 5 * DAY, NOON - 5 * DAY))  # before 2026-12-01 02:30
    os.utime(after, (NOON - 4 * DAY, NOON - 4 * DAY))
    # The server is already past them (#335: else it is a new sequence).
    node.set_binlogs(["mysql-bin.000003"], position=400)

    assert node.run("full").returncode == 0

    assert not old.exists()
    assert node.fulls() == ["20261201T023000Z.mbstream.gz", "20261205T120000Z.mbstream.gz"]
    assert not before.exists()
    assert after.exists()


def test_retention_never_deletes_the_newest_successful_full(node: Node):
    _put_full(node, "20261101T023000Z.mbstream.gz")  # far older than retention
    (node.fake / "backup_fail").touch()

    node.run("full")

    assert node.fulls() == ["20261101T023000Z.mbstream.gz"]


# --- binlog archive (S2) -----------------------------------------------------


def test_binlogs_flushes_and_copies_every_closed_binlog(node: Node):
    node.set_binlogs(["mysql-bin.000001", "mysql-bin.000002"], position=900)

    result = node.run("binlogs")

    assert result.returncode == 0, result.stderr
    assert "FLUSH BINARY LOGS" in node.calls()
    archived = sorted(p.name for p in (node.backups / "binlogs").iterdir())
    # 000002 is still the active binlog in the fake (FLUSH does not rotate it).
    assert archived == ["mysql-bin.000001"]
    assert (node.backups / "binlogs" / "mysql-bin.000001").read_bytes() == b"BINLOG mysql-bin.000001"
    state = node.state_json("binlogs")
    assert state["ok"] is True
    assert state["last_success"] == "2026-12-05T12:00:00Z"


def test_binlogs_does_not_flush_when_nothing_was_written(node: Node):
    node.run("binlogs")
    first = node.calls().count("FLUSH BINARY LOGS")

    node.run("binlogs", now=NOON + 300)

    assert node.calls().count("FLUSH BINARY LOGS") == first


def test_binlogs_skips_binlogs_older_than_the_oldest_full(node: Node):
    _put_full(node, "20261205T023000Z.mbstream.gz")
    node.set_binlogs(["mysql-bin.000001", "mysql-bin.000002", "mysql-bin.000003"], position=10)
    old = node.data / "mysql-bin.000001"
    os.utime(old, (NOON - DAY, NOON - DAY))  # last written before the full backup

    assert node.run("binlogs").returncode == 0

    archived = sorted(p.name for p in (node.backups / "binlogs").iterdir())
    assert archived == ["mysql-bin.000002"]


def test_binlogs_failure_is_recorded(node: Node):
    (node.fake / "db_down").touch()

    result = node.run("binlogs")

    assert result.returncode == 1
    state = node.state_json("binlogs")
    assert state["ok"] is False
    assert "Can't connect" in state["error"]


# --- run details (#197) ------------------------------------------------------


def test_full_records_start_end_duration_and_size(node: Node):
    assert node.run("full").returncode == 0

    state = node.state_json("full")
    size = (node.backups / "full" / "20261205T120000Z.mbstream.gz").stat().st_size
    assert state["started_at"] == "2026-12-05T12:00:00Z"
    assert state["finished_at"] == "2026-12-05T12:00:00Z"
    assert state["duration_seconds"] == 0  # fixed clock (ZR_NOW)
    assert state["size_bytes"] == size > 0
    # Existing fields are unchanged.
    assert state["kind"] == "full"
    assert state["ok"] is True
    assert state["last_attempt"] == "2026-12-05T12:00:00Z"
    assert state["file"] == "20261205T120000Z.mbstream.gz"


def test_failed_full_records_start_and_end_but_no_size(node: Node):
    (node.fake / "backup_fail").touch()

    assert node.run("full").returncode == 1

    state = node.state_json("full")
    assert state["started_at"] == "2026-12-05T12:00:00Z"
    assert state["finished_at"] == "2026-12-05T12:00:00Z"
    assert state["duration_seconds"] == 0
    assert state["size_bytes"] is None
    assert "Access denied" in state["error"]


def test_binlog_state_keeps_its_fields(node: Node):
    assert node.run("binlogs").returncode == 0

    assert set(node.state_json("binlogs")) == {
        "kind", "ok", "last_attempt", "last_success", "file", "error",
    }


# --- schedule (S1) -----------------------------------------------------------


def test_loop_takes_a_first_full_when_none_exists(node: Node):
    result = node.run("loop", ZR_LOOP_ONCE="1", BACKUP_TIME="02:30")

    assert result.returncode == 0, result.stderr
    assert node.fulls() == ["20261205T120000Z.mbstream.gz"]
    assert node.state_json("binlogs")["ok"] is True


def test_loop_runs_the_nightly_full_after_backup_time(node: Node):
    _put_full(node, "20261204T023000Z.mbstream.gz")

    node.run("loop", ZR_LOOP_ONCE="1", BACKUP_TIME="02:30")

    assert "20261205T120000Z.mbstream.gz" in node.fulls()


def test_loop_waits_for_backup_time(node: Node):
    _put_full(node, "20261204T023000Z.mbstream.gz")

    node.run("loop", ZR_LOOP_ONCE="1", BACKUP_TIME="13:00")

    assert node.fulls() == ["20261204T023000Z.mbstream.gz"]


def test_loop_does_not_retry_a_failed_full_within_the_hour(node: Node):
    _put_full(node, "20261204T023000Z.mbstream.gz")
    (node.fake / "backup_fail").touch()
    node.run("loop", ZR_LOOP_ONCE="1", BACKUP_TIME="02:30")
    attempts = node.calls().count("mariadb-backup")

    node.run("loop", ZR_LOOP_ONCE="1", BACKUP_TIME="02:30", now=NOON + 600)
    assert node.calls().count("mariadb-backup") == attempts

    node.run("loop", ZR_LOOP_ONCE="1", BACKUP_TIME="02:30", now=NOON + 3600)
    assert node.calls().count("mariadb-backup") == attempts + 1


def test_invalid_backup_time_is_refused(node: Node):
    result = node.run("loop", ZR_LOOP_ONCE="1", BACKUP_TIME="25:00")

    assert result.returncode == 1
    assert "BACKUP_TIME='25:00' is invalid" in result.stderr


# --- compose wiring (S1, S4) -------------------------------------------------


def _compose(name: str) -> dict:
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def tagged(loader, n):
        if isinstance(n, yaml.MappingNode):
            return loader.construct_mapping(n)
        if isinstance(n, yaml.SequenceNode):
            return loader.construct_sequence(n)
        return loader.construct_scalar(n)

    for tag in ("!reset", "!override"):
        Loader.add_constructor(tag, tagged)
    return yaml.load((REPO_ROOT / name).read_text(), Loader=Loader)


def test_backup_service_runs_the_job_on_the_primary():
    compose = _compose("docker-compose.yml")
    backup = compose["services"]["backup"]
    db = compose["services"]["db"]

    assert backup["image"] == db["image"]  # mariadb-backup must match the server
    assert backup["entrypoint"] == ["bash", "/usr/local/bin/zr-backup.sh", "loop"]
    assert "db_data:/var/lib/mysql:ro" in backup["volumes"]
    assert "${BACKUP_DIR:-./backups}:/backups" in backup["volumes"]
    assert "backup_state:/var/lib/zr-backup" in backup["volumes"]
    assert "backup_state:/var/lib/zr-backup:ro" in compose["services"]["backend"]["volumes"]
    assert "backup_state" in compose["volumes"]


def test_replicas_do_not_run_the_backup_service():
    services = _compose("docker-compose.replica.yml")["services"]

    # Since #335 only when COMPOSE_PROFILES enables it.
    assert services["backup"]["profiles"] == ["replica-backup"]
