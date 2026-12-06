"""Restore (#157): scripts/backup/restore.sh with a fake docker CLI.

The script restores this node's database from BACKUP_DIR: a full backup, then
the archived binlogs up to `--to` (UTC). It extracts and checks the backup
before it stops anything, refuses to replace the database without `--yes`,
stops the services that write while it restores, moves the binlog archive
aside (the restored server starts a new binlog sequence) and takes a new full
backup.
"""

from __future__ import annotations

import gzip
import os
from pathlib import Path

import pytest

from tests.unit.ha_fake_docker import REPO_ROOT, run_script

BACKUP_SCRIPTS = REPO_ROOT / "scripts" / "backup"

# 2026-12-05 02:31:00 UTC and 2026-12-04 02:31:00 UTC
DEC5_0231 = 1796437860
DEC4_0231 = DEC5_0231 - 86400

INFO = "mysql-bin.000002\t345\t0-11-90\n"


def _backups(tmp: Path) -> Path:
    d = tmp / "backups"
    (d / "full").mkdir(parents=True)
    (d / "binlogs").mkdir()
    for name, finished in (
        ("20261204T023000Z.mbstream.gz", DEC4_0231),
        ("20261205T023000Z.mbstream.gz", DEC5_0231),
    ):
        f = d / "full" / name
        f.write_bytes(gzip.compress(b"x"))
        os.utime(f, (finished, finished))
    for n in (1, 2, 3, 4):
        (d / "binlogs" / f"mysql-bin.00000{n}").write_bytes(b"b")
    return d


def rules(info: str = INFO, health: str = "healthy\n"):
    return [
        [r"^inspect -f \{\{\.Config\.Image\}\}", "mariadb:10.11\n", 0],
        [r"^inspect -f \{\{range \.Mounts\}\}", "zeroradius_db_data\n", 0],
        [r"^inspect -f \{\{\.State\.Health\.Status\}\}", health, 0],
        [r"^inspect -f \{\{index \.Config\.Labels", "zeroradius\n", 0],
        [r"^ps -a .*service=backup", "radius-backup\n", 0],
        [r"^ps -a .*service=backend", "radius-backend\n", 0],
        [r"^ps -a .*service=radius", "radius-server\n", 0],
        [r"^ps -a .*service=syslog", "radius-syslog\n", 0],
        [r"ZR_STEP=extract", info, 0],
        [r"ZR_STEP=", "", 0],
        [r"mariadb-binlog", "REPLAYED-SQL\n", 0],
        [r"^exec -i radius-db", "", 0],
        [r"^(stop|start|volume|exec) ", "", 0],
    ]


def restore(tmp: Path, *args: str, rule_list=None):
    backups = _backups(tmp) if not (tmp / "backups").exists() else tmp / "backups"
    return run_script(
        tmp,
        "restore.sh",
        rule_list or rules(),
        "--backup-dir",
        str(backups),
        *args,
        script_dir=BACKUP_SCRIPTS,
        extra_env={"ZR_NOW": "1796480000"},
    )


def _cmds(run) -> list[str]:
    return [" ".join(c["args"]) for c in run.calls]


def _index(cmds: list[str], needle: str) -> int:
    return next(i for i, c in enumerate(cmds) if needle in c)


def test_without_yes_it_prints_the_plan_and_changes_nothing(tmp_path: Path):
    run = restore(tmp_path, "--to", "2026-12-05 14:30")

    assert run.returncode == 1
    assert "20261205T023000Z.mbstream.gz" in run.stdout
    assert "2026-12-05 14:30:00 UTC" in run.stdout
    assert "--yes" in run.stderr
    assert not any(c.startswith(("stop", "start", "run")) for c in _cmds(run))


def test_to_picks_the_newest_full_finished_before_that_time(tmp_path: Path):
    # 02:30:30 on Dec 5: that night's backup had not finished yet.
    run = restore(tmp_path, "--to", "2026-12-05 02:30:30")

    assert "20261204T023000Z.mbstream.gz" in run.stdout


def test_to_before_every_full_backup_is_refused(tmp_path: Path):
    run = restore(tmp_path, "--to", "2026-12-01 00:00", "--yes")

    assert run.returncode == 1
    assert "no full backup finished before 2026-12-01 00:00:00 UTC" in run.stderr
    assert not any(c.startswith(("stop", "run")) for c in _cmds(run))


def test_invalid_to_is_refused(tmp_path: Path):
    run = restore(tmp_path, "--to", "yesterday", "--yes")

    assert run.returncode == 1
    assert "--to 'yesterday' is invalid" in run.stderr


def test_restore_to_a_minute_replays_binlogs_up_to_that_time(tmp_path: Path):
    run = restore(tmp_path, "--to", "2026-12-05 14:30", "--yes")

    assert run.returncode == 0, run.stderr
    cmds = _cmds(run)
    extract = _index(cmds, "ZR_STEP=extract")
    stop_db = _index(cmds, "stop radius-db")
    copy_back = _index(cmds, "ZR_STEP=copy-back")
    start_db = _index(cmds, "start radius-db")
    replay = _index(cmds, "mariadb-binlog")
    # Checked before anything stops; writers stopped before the copy-back.
    assert extract < stop_db < copy_back < start_db < replay
    for writer in ("radius-backup", "radius-backend", "radius-server", "radius-syslog"):
        assert _index(cmds, f"stop {writer}") < copy_back
        assert _index(cmds, f"start {writer}") > replay
    assert "ZR_FULL=20261205T023000Z.mbstream.gz" in cmds[extract]
    binlog = cmds[replay]
    assert "--start-position=345" in binlog
    assert "--stop-datetime=2026-12-05 14:30:00" in binlog
    assert "TZ=UTC" in binlog
    # From the backup's binlog on, in order; the older one is not replayed.
    assert "mysql-bin.000001" not in binlog
    assert binlog.index("mysql-bin.000002") < binlog.index("mysql-bin.000003") < binlog.index("mysql-bin.000004")
    replay_call = next(c for c in run.calls if c["args"][:2] == ["exec", "-i"])
    assert replay_call["stdin"] == "REPLAYED-SQL\n"
    archive = _index(cmds, "ZR_STEP=archive")
    assert archive > replay
    assert _index(cmds, "start radius-backup") > archive
    assert cmds[-1].startswith("volume rm")  # scratch volume removed
    assert "join-replica.sh --reseed" in run.stdout


def test_without_to_it_replays_every_archived_binlog(tmp_path: Path):
    run = restore(tmp_path, "--yes")

    assert run.returncode == 0, run.stderr
    binlog = next(c for c in _cmds(run) if "mariadb-binlog" in c)
    assert "--stop-datetime" not in binlog
    assert "mysql-bin.000004" in binlog
    assert "ZR_FULL=20261205T023000Z.mbstream.gz" in " ".join(_cmds(run))


def test_a_gap_in_the_binlog_archive_stops_before_touching_the_database(tmp_path: Path):
    backups = _backups(tmp_path)
    (backups / "binlogs" / "mysql-bin.000002").unlink()

    run = restore(tmp_path, "--to", "2026-12-05 14:30", "--yes")

    assert run.returncode == 1
    assert "mysql-bin.000002" in run.stderr
    assert not any(c.startswith("stop") for c in _cmds(run))


def test_a_database_that_does_not_come_back_is_reported(tmp_path: Path):
    run = restore(tmp_path, "--yes", rule_list=rules(health="unhealthy\n"))

    assert run.returncode == 1
    assert "did not become healthy" in run.stderr
    assert not any("mariadb-binlog" in c for c in _cmds(run))


@pytest.mark.parametrize("args", [["--help"], ["-h"]])
def test_help_describes_the_options(tmp_path: Path, args):
    run = restore(tmp_path, *args)

    assert run.returncode == 0
    assert "--to" in run.stdout and "--yes" in run.stdout


# --- verifier probes (B1, B2, A2-A4) -----------------------------------------


def test_a_gap_in_the_middle_of_the_archive_stops_before_touching_the_database(tmp_path: Path):
    backups = _backups(tmp_path)
    (backups / "binlogs" / "mysql-bin.000003").unlink()  # 000002 and 000004 remain

    run = restore(tmp_path, "--to", "2026-12-05 14:30", "--yes")

    assert run.returncode == 1
    assert "mysql-bin.000003" in run.stderr
    assert not any(c.startswith("stop") for c in _cmds(run))


def test_restore_moves_the_old_timeline_aside_and_the_service_takes_a_new_full(tmp_path: Path):
    run = restore(tmp_path, "--yes")

    assert run.returncode == 0, run.stderr
    archive = next(c for c in _cmds(run) if "ZR_STEP=archive" in c)
    # Fulls and binlogs of the old timeline move together, restorable with --backup-dir.
    assert "/backups/before-restore-20261205T141320Z" in archive
    assert "/backups/full" in archive and "/backups/binlogs" in archive
    assert "--backup-dir" in run.stdout and "before-restore-20261205T141320Z" in run.stdout
    assert not any("zr-backup.sh full" in c for c in _cmds(run))
    assert "new full backup" in run.stdout


def test_the_plan_warns_when_the_archive_ends_before_the_target(tmp_path: Path):
    backups = _backups(tmp_path)
    for f in (backups / "binlogs").iterdir():
        os.utime(f, (DEC5_0231 + 3600, DEC5_0231 + 3600))  # last written 03:31

    run = restore(tmp_path, "--to", "2026-12-05 14:30")

    assert "archive ends at 2026-12-05 03:31:00 UTC" in run.stdout


def test_writers_are_restarted_when_the_database_cannot_be_stopped(tmp_path: Path):
    rule_list = [[r"^stop radius-db", "", 1]] + rules()

    run = restore(tmp_path, "--yes", rule_list=rule_list)

    assert run.returncode == 2
    cmds = _cmds(run)
    assert _index(cmds, "start radius-backend") > _index(cmds, "stop radius-db")
    assert not any("ZR_STEP=copy-back" in c for c in cmds)


def test_a_writer_that_does_not_stop_aborts_the_restore(tmp_path: Path):
    rule_list = [[r"^stop radius-server", "", 1]] + rules()

    run = restore(tmp_path, "--yes", rule_list=rule_list)

    assert run.returncode == 1
    assert "radius-server" in run.stderr
    cmds = _cmds(run)
    assert not any(c.startswith("stop radius-db") for c in cmds)
    assert any(c.startswith("start radius-backup") for c in cmds)
