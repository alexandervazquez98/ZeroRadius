"""Backups on a replica (#335): the job, the restore and the heartbeat report."""

from __future__ import annotations

import os
import re
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import Notification
from app.services import node_status
from app.services.notifications import BackupWatcher
from tests.unit.test_backup_job_157 import DAY, NOON, Node, _put_full, node  # noqa: F401
from tests.unit.test_backup_restore_157 import restore, rules
from tests.unit.test_ha_replica_deployment_154 import REPLICA_COMPOSE, _services
from tests.unit.test_node_heartbeat_radius_158 import (  # noqa: F401
    COMPOSE,
    Sender,
    _attr,
    _server_block,
    _site,
    sender,
)

# --- compose ------------------------------------------------------------------


def test_the_replica_runs_backups_only_with_the_profile():
    services = _services(REPLICA_COMPOSE)
    assert services["backup"]["profiles"] == ["replica-backup"]
    # Without the profile the node reports no backups.
    assert services["radius"]["environment"]["BACKUP_REPORT"] == "${COMPOSE_PROFILES:-}"


def test_an_update_recreates_the_backup_container():
    # Its script is a mounted file: without a configuration change the old one
    # keeps running after an update.
    env = _services(COMPOSE)["backup"]["environment"]
    assert env["BACKUP_SCRIPT_REVISION"] == "335.1"
    assert env["NODE_NAME"] == "${NODE_NAME:-node-1}"


def test_the_netdevops_profile_does_not_start_modules_on_a_replica():
    # Compose adds up the profiles of both files unless the override says so;
    # oxidized and ansible depend on the backend, which a replica does not run.
    text = REPLICA_COMPOSE.read_text()
    for name in ("oxidized", "ansible"):
        assert f'  {name}:\n    profiles: !override ["primary-only"]\n' in text


def test_radius_reads_the_backup_report_read_only():
    radius = _services(COMPOSE)["radius"]
    assert "backup_state:/var/lib/zr-backup:ro" in radius["volumes"]
    assert radius["environment"]["BACKUP_REPORT"] == "yes"


# --- report file --------------------------------------------------------------


def _fake_df(node: Node, free_bytes: int) -> None:
    path = node.bin / "df"
    path.write_text(
        "#!/bin/sh\n"
        "echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
        f"echo '/dev/x 1 1 {free_bytes // 1024} 1% /backups'\n"
    )
    path.chmod(0o755)


def _report(node: Node) -> str:
    return (node.state / "report").read_text()


def test_each_run_writes_the_report(node: Node):
    _fake_df(node, 4096 * 1000)
    assert node.run("full").returncode == 0
    size = (node.backups / "full" / node.fulls()[0]).stat().st_size
    assert _report(node) == f"1:1:{NOON}:{size}:0:0:4096000\n"

    assert node.run("binlogs", now=NOON + 300).returncode == 0
    assert _report(node) == f"1:1:{NOON}:{size}:1:{NOON + 300}:4096000\n"


def test_a_failed_full_backup_keeps_the_last_success_in_the_report(node: Node):
    _fake_df(node, 4096 * 1000)
    assert node.run("full").returncode == 0
    (node.fake / "backup_fail").write_text("")
    assert node.run("full", now=NOON + DAY).returncode == 1
    assert _report(node).startswith(f"1:0:{NOON}:")


def test_no_full_backup_when_it_would_fill_the_disk(node: Node):
    _put_full(node, "20261204T120000Z.mbstream.gz").write_bytes(b"x" * 5000)
    _fake_df(node, 4096)

    result = node.run("full")

    assert result.returncode == 1
    assert "not enough free space" in node.state_json("full")["error"]
    assert "mariadb-backup" not in node.calls()
    assert node.fulls() == ["20261204T120000Z.mbstream.gz"]


# --- new binlog sequence (reseed) ----------------------------------------------


def _aside(node: Node) -> list[str]:
    return sorted(p.name for p in node.backups.iterdir() if p.name.startswith("before-reseed-"))


def _archived_timeline(node: Node) -> None:
    node.set_binlogs(["mysql-bin.000001", "mysql-bin.000002", "mysql-bin.000003"], position=400)
    assert node.run("full").returncode == 0
    for name in ("mysql-bin.000001", "mysql-bin.000002"):
        os.utime(node.data / name, (NOON + 10, NOON + 10))
    assert node.run("binlogs", now=NOON + 300).returncode == 0
    assert (node.backups / "binlogs" / "mysql-bin.000002").exists()


def _reset_master(node: Node, header: bytes = b"\xfebin2222") -> None:
    for f in node.data.glob("mysql-bin.*"):
        f.unlink()
    (node.data / "mysql-bin.000001").write_bytes(header + b" new sequence")
    node.set_binlogs(["mysql-bin.000001"], position=300)


def test_a_reseed_moves_the_old_backups_aside_and_takes_a_new_full(node: Node):
    _archived_timeline(node)
    _reset_master(node)

    result = node.run("binlogs", now=NOON + 600)

    assert result.returncode == 0, result.stderr
    (old,) = _aside(node)
    assert old == "before-reseed-20261205T121000Z"
    assert (node.backups / old / "full" / "20261205T120000Z.mbstream.gz").exists()
    assert (node.backups / old / "binlogs" / "mysql-bin.000002").exists()
    assert node.fulls() == ["20261205T121000Z.mbstream.gz"]
    assert not (node.backups / "binlogs" / "mysql-bin.000002").exists()


def test_a_full_run_after_a_reseed_is_not_mixed_with_the_old_backups(node: Node):
    _archived_timeline(node)
    _reset_master(node)

    assert node.run("full", now=NOON + 600).returncode == 0
    assert node.fulls() == ["20261205T121000Z.mbstream.gz"]
    assert len(_aside(node)) == 1
    # The next run sees one sequence and moves nothing.
    assert node.run("binlogs", now=NOON + 900).returncode == 0
    assert len(_aside(node)) == 1


def test_a_sequence_that_restarted_without_a_shared_name_is_detected(node: Node):
    _archived_timeline(node)
    (node.backups / "binlogs" / "mysql-bin.000001").unlink()
    _reset_master(node)

    assert node.run("binlogs", now=NOON + 600).returncode == 0
    assert len(_aside(node)) == 1


def test_the_same_sequence_is_never_moved(node: Node):
    _archived_timeline(node)
    names = [f"mysql-bin.00000{n}" for n in (1, 2, 3, 4)]
    node.set_binlogs(names, position=500)
    assert node.run("binlogs", now=NOON + 600).returncode == 0
    # The server expired its oldest binlogs.
    (node.data / "mysql-bin.000001").unlink()
    node.set_binlogs(names[1:], position=600)
    assert node.run("binlogs", now=NOON + 900).returncode == 0
    # Relay logs of a replica are not binlogs.
    (node.data / "relay-bin.000009").write_bytes(b"relay")
    assert node.run("binlogs", now=NOON + 1200).returncode == 0
    assert _aside(node) == []


def test_the_sequence_check_does_not_read_every_archived_binlog(node: Node):
    # An archive holds thousands: comparing them all took minutes per run.
    names = [f"mysql-bin.0000{n:02d}" for n in range(1, 21)]
    node.set_binlogs(names, position=400)
    assert node.run("binlogs").returncode == 0
    od = node.bin / "od"
    od.write_text('#!/bin/sh\necho x >> "$FAKE_DIR/od_calls"\nexec /usr/bin/od "$@"\n')
    od.chmod(0o755)
    assert node.run("binlogs", now=NOON + 300).returncode == 0
    assert len((node.fake / "od_calls").read_text().splitlines()) <= 4


def test_a_damaged_archived_binlog_is_copied_again_not_taken_for_a_reseed(node: Node):
    _archived_timeline(node)
    (node.backups / "binlogs" / "mysql-bin.000001").write_bytes(b"")
    assert node.run("binlogs", now=NOON + 600).returncode == 0
    assert _aside(node) == []
    assert (node.backups / "binlogs" / "mysql-bin.000001").stat().st_size > 13


def test_old_backups_moved_aside_expire_with_the_retention(node: Node):
    old = node.backups / "before-reseed-20261101T000000Z"
    recent = node.backups / "before-reseed-20261204T000000Z"
    restored = node.backups / "before-restore-20261101T000000Z"
    for d in (old, recent, restored):
        (d / "full").mkdir(parents=True)

    assert node.run("full").returncode == 0

    assert not old.exists()
    assert recent.exists() and restored.exists()


# --- restore -------------------------------------------------------------------


ROLE = r"^inspect -f \{\{range \.Config\.Env\}\}"


def _role_rules(role: str, promoted: str = ""):
    return [[ROLE, f"TZ=UTC\nNODE_ROLE={role}\n", 0], [r"ZR_STEP=promoted", promoted, 0], *rules()]


def test_restore_refuses_on_a_replica_that_was_not_promoted(tmp_path):
    run = restore(tmp_path, "--yes", rule_list=_role_rules("replica"))

    assert run.returncode == 1
    assert "promote.sh" in run.stderr
    assert not any(c["args"][0] in ("stop", "start") for c in run.calls)


def test_restore_on_a_promoted_replica_keeps_it_writable(tmp_path):
    run = restore(tmp_path, "--yes", rule_list=_role_rules("replica", "promoted\n"))

    assert run.returncode == 0, run.stderr
    copy = next(c for c in run.calls if "ZR_STEP=copy-back" in " ".join(c["args"]))
    assert "ZR_PROMOTED=1" in copy["args"]
    assert "touch /var/lib/mysql/zr-promoted-primary" in " ".join(copy["args"])


def test_restore_on_a_primary_is_unchanged(tmp_path):
    run = restore(tmp_path, "--yes", rule_list=_role_rules("primary"))

    assert run.returncode == 0, run.stderr
    copy = next(c for c in run.calls if "ZR_STEP=copy-back" in " ".join(c["args"]))
    assert "ZR_PROMOTED=" in copy["args"]


# --- heartbeat -----------------------------------------------------------------

GOOD = "1:1:1796437860:5242880:1:1796471700:80000000000"


def _send(sender: Sender, content: str | None, enabled: str = "yes") -> str:
    path = sender.fake / "report"
    if content is not None:
        path.write_text(content)
    result = sender.run(BACKUP_REPORT=enabled, HEARTBEAT_BACKUP_FILE=str(path))
    assert result.returncode == 0, result.stderr
    return sender.calls("acct")[0]


@pytest.mark.parametrize("enabled", ["yes", "replica-backup", "metrics,replica-backup"])
def test_packet_carries_the_backup_report(sender: Sender, enabled: str):
    assert _attr(_send(sender, GOOD + "\n", enabled), "Calling-Station-Id") == f'"{GOOD}"'


@pytest.mark.parametrize("enabled", ["", "metrics", "no-replica-backup"])
def test_packet_has_no_report_when_the_node_takes_no_backups(sender: Sender, enabled: str):
    assert "Calling-Station-Id" not in _send(sender, GOOD, enabled)


@pytest.mark.parametrize("content", [None, "", "1:1:x:1:1:1:1", "1:1", GOOD + ":9", '1"; x'])
def test_an_enabled_node_without_a_valid_report_says_so(sender: Sender, content):
    assert _attr(_send(sender, content), "Calling-Station-Id") == '"1:0:0:0:0:0:0"'


def test_the_report_is_stored_apart_from_the_heartbeat():
    block = _server_block(_site(), "buffered-heartbeat")
    assert re.search(r"&Calling-Station-Id =~ /\^\(1\(:\[0-9\]\{1,15\}\)\{6\}\)\$/", block)
    upsert = block.index("INSERT INTO node_heartbeats")
    update = block.index("UPDATE node_heartbeats SET backup_report")
    # After the upsert, and not part of the result that keeps a record queued:
    # a primary without the column still stores the heartbeat.
    assert upsert < update
    query = re.search(r"Tmp-String-9 := \"%\{sql_primary:(UPDATE node_heartbeats.*?)\}\"", block, re.S).group(1)
    assert "NULLIF('%{control:Tmp-String-8}', '')" in query
    assert "node_name = '$ENV{NODE_NAME}'" in query and "sent_at = " in query
    assert "Calling-Station-Id" not in query
    assert "&control:Tmp-String-9 =~" not in block


# --- evaluation ----------------------------------------------------------------

NOW = datetime(2026, 12, 5, 12, 0, 0)
EPOCH = NOON


def hb(report=GOOD, role="replica", lag=2, name="radius-b"):
    return SimpleNamespace(
        node_name=name, node_role=role, sent_at=NOW, received_at=NOW, first_seen_at=NOW,
        replication_lag_seconds=lag, queue_backlog=0, status_server="ok", app_version="1.20.0",
        backup_report=report,
    )


def report(full_ok=1, full_at=EPOCH - 3600, size=1000, bin_ok=1, bin_at=EPOCH - 60, free=10**9):
    return f"1:{full_ok}:{full_at}:{size}:{bin_ok}:{bin_at}:{free}"


def backup(**kw):
    (n,) = node_status.build_nodes([hb(**kw)], now=NOW)
    return n["backup"]


def test_a_healthy_backup():
    assert backup(report=report()) == {
        "alert": False, "reasons": [],
        "last_full_at": "2026-12-05T11:00:00Z", "last_full_size_bytes": 1000,
        "last_binlog_at": "2026-12-05T11:59:00Z", "free_bytes": 10**9,
    }


@pytest.mark.parametrize("value", [None, "", "2:1:1", "garbage"])
def test_a_node_without_a_report_has_no_backup(value):
    assert backup(report=value) is None


@pytest.mark.parametrize(
    "kw, reason",
    [
        (dict(report=report(full_ok=0, full_at=0, size=0, bin_ok=0, bin_at=0)), "no full backup yet"),
        (dict(report=report(full_ok=0)), "the last full backup failed"),
        (dict(report=report(full_at=EPOCH - 27 * 3600)), "last full backup is older than 26 h"),
        (dict(report=report(bin_ok=0)), "the last binlog copy failed"),
        (dict(report=report(bin_at=EPOCH - 31 * 60)), "binlogs not copied for more than 30 min"),
        (dict(report=report(size=1000, free=1999)), "low disk space"),
        (dict(report=report(), lag=31 * 60), "replication is 31 min behind"),
        (dict(report=report(), lag=None), "replication state unknown"),
    ],
)
def test_backup_alerts(kw, reason):
    result = backup(**kw)
    assert result["alert"] is True
    assert any(reason in r for r in result["reasons"]), result["reasons"]


def test_the_backup_state_does_not_change_the_health_of_the_node():
    # Update orders depend on it.
    (n,) = node_status.build_nodes([hb(report=report(full_ok=0))], now=NOW)
    assert n["status"] == "green" and n["reasons"] == []


def test_the_primary_has_no_replication_reason():
    assert backup(report=report(), role="primary", lag=None)["alert"] is False


# --- notifications ---------------------------------------------------------------


@pytest.fixture
async def sessions(test_engine):
    maker = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        await db.execute(delete(Notification))
        await db.commit()
    return maker


async def _rows(sessions):
    async with sessions() as db:
        return list((await db.execute(select(Notification).order_by(Notification.id))).scalars())


async def test_one_notification_per_alert_of_a_node(sessions):
    watcher = BackupWatcher(sessions)
    bad, good = hb(report=report(full_ok=0)), hb(report=report())
    other = hb(report=report(full_ok=0), name="radius-c")

    await watcher.check_nodes([bad, other], now=NOW)
    await BackupWatcher(sessions).check_nodes([bad, other], now=NOW)
    notes = await _rows(sessions)
    assert [n.title for n in notes] == ["Backup alert on radius-b", "Backup alert on radius-c"]
    assert notes[0].level == "warning" and "the last full backup failed" in notes[0].message

    await watcher.check_nodes([good, other], now=NOW)
    await watcher.check_nodes([bad, other], now=NOW)
    assert [n.title for n in await _rows(sessions)] == [
        "Backup alert on radius-b", "Backup alert on radius-c", "Backup alert on radius-b",
    ]


async def test_the_primary_only_adds_the_space_alert(sessions):
    # Its other alerts already come from the Backup indicator (#197).
    watcher = BackupWatcher(sessions)
    await watcher.check_nodes([hb(report=report(full_ok=0), role="primary", name="radius-a")], now=NOW)
    assert await _rows(sessions) == []
    await watcher.check_nodes([hb(report=report(size=1000, free=1), role="primary", name="radius-a")], now=NOW)
    (n,) = await _rows(sessions)
    assert "low disk space" in n.message


# --- defects found by the independent verification -------------------------------


def test_expired_backups_are_removed_when_space_is_short(node: Node):
    # The space check must not stop the retention that frees the space.
    for day in (1, 2, 3):
        _put_full(node, f"2026120{day}T120000Z.mbstream.gz").write_bytes(b"x" * 5000)
    df = node.bin / "df"
    df.write_text(
        "#!/bin/sh\necho header\n"
        f'n=$(ls "{node.backups}/full" | grep -c mbstream)\n'
        'if [ "$n" -gt 1 ]; then echo "/dev/x 1 1 1 1% /b"; else echo "/dev/x 1 1 9999 1% /b"; fi\n'
    )
    df.chmod(0o755)

    result = node.run("full", BACKUP_RETENTION_DAYS="1")

    assert result.returncode == 0, result.stderr
    assert "20261205T120000Z.mbstream.gz" in node.fulls()
    assert "20261201T120000Z.mbstream.gz" not in node.fulls()


def test_a_directory_shared_by_two_nodes_is_refused_not_moved(node: Node, tmp_path):
    _archived_timeline(node)
    other = tmp_path / "other"
    other.mkdir()
    b = Node(other)
    (b.data / "mysql-bin.000001").write_bytes(b"\xfebin9999 other server")
    before = sorted(p.name for p in (node.backups / "full").iterdir())

    for command in ("full", "binlogs"):
        result = b.run(command, now=NOON + 600, ZR_BACKUP_DIR=str(node.backups), NODE_NAME="site-b")
        assert result.returncode == 1
        assert "another node" in b.state_json("full" if command == "full" else "binlogs")["error"]

    assert _aside(node) == []
    assert sorted(p.name for p in (node.backups / "full").iterdir()) == before
    assert node.run("binlogs", now=NOON + 900).returncode == 0


def test_a_reseed_before_the_first_binlog_copy_is_detected(node: Node):
    assert node.run("full").returncode == 0
    _reset_master(node)
    assert node.run("binlogs", now=NOON + 600).returncode == 0
    (old,) = _aside(node)
    assert (node.backups / old / "full" / "20261205T120000Z.mbstream.gz").exists()


def test_after_a_restore_there_is_nothing_to_move_aside(node: Node):
    _archived_timeline(node)
    # What restore.sh does: both directories to before-restore-<time>.
    old = node.backups / "before-restore-20261205T120800Z"
    old.mkdir()
    for name in ("full", "binlogs"):
        (node.backups / name).rename(old / name)
    _reset_master(node)
    assert node.run("full", now=NOON + 600).returncode == 0
    assert _aside(node) == []


def test_unknown_free_space_is_not_a_full_disk(node: Node):
    df = node.bin / "df"
    df.write_text("#!/bin/sh\nexit 1\n")
    df.chmod(0o755)
    assert node.run("full").returncode == 0
    assert _report(node).endswith(":0\n")
    assert backup(report=report(free=0))["alert"] is False
    # A full disk is reported as 1 byte.
    _fake_df(node, 0)
    assert node.run("binlogs").returncode == 0
    assert _report(node).endswith(":1\n")
    assert backup(report=report(free=1))["alert"] is True


def test_a_failed_copy_keeps_the_promotion_marker(tmp_path):
    # Else "run the restore again" is refused: the node looks like a replica.
    run = restore(tmp_path, "--yes", rule_list=_role_rules("replica", "promoted\n"))
    script = next(c for c in run.calls if "ZR_STEP=copy-back" in " ".join(c["args"]))["args"][-1]
    assert script.index("trap ") < script.index("-delete")
    assert "touch /var/lib/mysql/zr-promoted-primary" in script[script.index("trap "):].split("EXIT")[0]
