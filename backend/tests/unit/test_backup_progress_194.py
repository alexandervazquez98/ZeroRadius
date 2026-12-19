"""Full backup progress (#194): scripts/backup/zr-backup.sh writes
full.progress.json while a full backup runs and logs a line every 10 %.

The fake mariadb-backup streams CHUNKS blocks of CHUNK bytes. After each block
it waits until the script has recorded it, then keeps a copy of the progress
file (snap.<n>) so the tests can look at the state in the middle of the run.
"""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

import pytest

from tests.unit.test_backup_job_157 import Node

CHUNK = 1000

STREAMING_BACKUP = """#!/bin/sh
echo "mariadb-backup $*" >> "$FAKE_DIR/calls"
i=1
while [ "$i" -le "$CHUNKS" ]; do
    head -c "$CHUNK" /dev/zero
    want=$((i * CHUNK))
    n=0
    while [ "$n" -lt 200 ]; do
        got=$(sed -n 's/.*"bytes_done": *\\([0-9]*\\).*/\\1/p' "$ZR_STATE_DIR/full.progress.json" 2>/dev/null)
        [ "${got:-0}" -ge "$want" ] && break
        sleep 0.05
        n=$((n + 1))
    done
    cp "$ZR_STATE_DIR/full.progress.json" "$FAKE_DIR/snap.$i" 2>/dev/null
    [ -n "$PAUSE" ] && sleep "$PAUSE"
    i=$((i + 1))
done
if [ -f "$FAKE_DIR/backup_fail" ]; then
    echo "[00] mariadb-backup: Got error 1045: Access denied" >&2
    exit 1
fi
exit 0
"""


@pytest.fixture
def node(tmp_path: Path) -> Node:
    n = Node(tmp_path)
    fake = n.bin / "mariadb-backup"
    fake.write_text(STREAMING_BACKUP)
    fake.chmod(0o755)
    return n


def run_full(node: Node, chunks: int, datadir_bytes: int, **env: str):
    # The data to copy. The binlog the Node fixture puts in the data dir, the
    # redo log and the temporary tablespace are not copied whole and must not
    # count.
    (node.data / "ibdata1").write_bytes(b"\0" * datadir_bytes)
    (node.data / "ib_logfile0").write_bytes(b"\0" * 5 * CHUNK)
    (node.data / "ibtmp1").write_bytes(b"\0" * 5 * CHUNK)
    return node.run(
        "full", CHUNKS=str(chunks), CHUNK=str(CHUNK),
        ZR_PROGRESS_CHUNK=str(CHUNK), ZR_PROGRESS_INTERVAL="0", **env,
    )


def snap(node: Node, i: int) -> dict:
    return json.loads((node.fake / f"snap.{i}").read_text())


def test_progress_file_grows_during_the_run_and_is_removed_after(node: Node):
    result = run_full(node, chunks=4, datadir_bytes=4 * CHUNK)

    assert result.returncode == 0, result.stderr
    first, second, last = snap(node, 1), snap(node, 2), snap(node, 4)
    assert first["started_at"] == "2026-12-05T12:00:00Z"
    assert first["bytes_total"] == 4 * CHUNK
    assert [first["bytes_done"], second["bytes_done"], last["bytes_done"]] == [CHUNK, 2 * CHUNK, 4 * CHUNK]
    assert [first["percent"], second["percent"], last["percent"]] == [25, 50, 100]
    assert not (node.state / "full.progress.json").exists()
    # The stream still reaches the backup file whole.
    data = gzip.decompress((node.backups / "full" / "20261205T120000Z.mbstream.gz").read_bytes())
    assert data == b"\0" * 4 * CHUNK
    assert node.state_json("full")["ok"] is True


def test_progress_file_is_removed_after_a_failed_run(node: Node):
    (node.fake / "backup_fail").touch()

    result = run_full(node, chunks=2, datadir_bytes=2 * CHUNK)

    assert result.returncode == 1
    assert snap(node, 1)["percent"] == 50
    assert not (node.state / "full.progress.json").exists()
    assert node.state_json("full")["ok"] is False


def test_log_shows_a_progress_line_every_10_percent(node: Node):
    result = run_full(node, chunks=10, datadir_bytes=10 * CHUNK)

    assert result.returncode == 0, result.stderr
    percents = re.findall(r"^Full backup (\d+) %", result.stdout, re.M)
    assert percents == [str(p) for p in range(10, 101, 10)]


def test_percent_never_goes_above_100_when_the_stream_is_larger(node: Node):
    result = run_full(node, chunks=4, datadir_bytes=2 * CHUNK)

    assert result.returncode == 0, result.stderr
    assert [snap(node, i)["percent"] for i in range(1, 5)] == [50, 100, 100, 100]
    assert snap(node, 4)["eta_seconds"] is None
    assert "finishing" in result.stdout


def test_eta_comes_from_the_average_rate(node: Node):
    # Real clock (ZR_NOW empty) and a pause after each block.
    result = run_full(node, chunks=4, datadir_bytes=4 * CHUNK, ZR_NOW="", PAUSE="1")

    assert result.returncode == 0, result.stderr
    # Half done after at least one second: about as long again to go.
    eta = snap(node, 2)["eta_seconds"]
    assert isinstance(eta, int) and 1 <= eta <= 5
    assert "ETA" in result.stdout
    # Less than a minute left still reads as one minute, never "0 min".
    assert "ETA 0 min" not in result.stdout
    assert "(ETA 1 min)" in result.stdout


def test_binlog_copies_write_no_progress(node: Node):
    result = node.run("binlogs")

    assert result.returncode == 0, result.stderr
    assert not (node.state / "full.progress.json").exists()
