"""Backup status for the panel (#157).

The backup job writes full.json and binlogs.json to the shared state volume;
get_backup_status() reads them and decides whether the panel shows an alert.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.backup_status import get_backup_status

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def _write(d: Path, kind: str, ok: bool = True, last_success="2026-12-05T02:30:40Z",
           last_attempt="2026-12-05T02:30:40Z", error=None, file=None) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{kind}.json").write_text(json.dumps({
        "kind": kind, "ok": ok, "last_attempt": last_attempt,
        "last_success": last_success, "file": file, "error": error,
    }))


@pytest.fixture
def state(tmp_path: Path) -> Path:
    d = tmp_path / "state"
    _write(d, "full", file="20261205T023000Z.mbstream.gz")
    _write(d, "binlogs", last_success="2026-12-05T11:55:00Z", last_attempt="2026-12-05T11:55:00Z")
    return d


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.delenv("BACKUP_MAX_AGE_HOURS", raising=False)
    monkeypatch.delenv("BACKUP_BINLOG_MAX_AGE_MINUTES", raising=False)


def test_recent_successful_runs_raise_no_alert(state: Path):
    status = get_backup_status(state, now=NOW)

    assert status.alert is False
    assert status.reasons == []
    assert status.full.file == "20261205T023000Z.mbstream.gz"
    assert status.full.last_success == "2026-12-05T02:30:40Z"
    assert status.binlogs.ok is True


def test_full_run_details_are_read_when_present(state: Path):
    data = json.loads((state / "full.json").read_text())
    data.update(started_at="2026-12-05T02:30:00Z", finished_at="2026-12-05T02:30:40Z",
                duration_seconds=40, size_bytes=123456)
    (state / "full.json").write_text(json.dumps(data))

    full = get_backup_status(state, now=NOW).full

    assert full.started_at == "2026-12-05T02:30:00Z"
    assert full.finished_at == "2026-12-05T02:30:40Z"
    assert full.duration_seconds == 40
    assert full.size_bytes == 123456


def test_state_written_before_197_has_no_run_details(state: Path):
    full = get_backup_status(state, now=NOW).full

    assert full.started_at is None and full.finished_at is None
    assert full.duration_seconds is None and full.size_bytes is None


def test_no_state_means_no_backup_was_ever_recorded(tmp_path: Path):
    status = get_backup_status(tmp_path / "missing", now=NOW)

    assert status.alert is True
    assert status.reasons == ["no backup recorded"]
    assert status.full is None and status.binlogs is None


def test_a_failed_full_backup_raises_an_alert_with_its_error(state: Path):
    _write(state, "full", ok=False, last_attempt="2026-12-05T02:30:00Z",
           last_success="2026-12-04T02:30:40Z", error="Access denied for user 'root'")

    status = get_backup_status(state, now=NOW)

    assert status.alert is True
    assert "last full backup failed: Access denied for user 'root'" in status.reasons
    assert status.full.last_success == "2026-12-04T02:30:40Z"


def test_a_full_backup_older_than_the_limit_raises_an_alert(state: Path):
    _write(state, "full", last_success="2026-12-04T09:00:00Z")  # 27 h ago

    status = get_backup_status(state, now=NOW)

    assert status.reasons == ["last successful full backup is older than 26 h"]


def test_backup_max_age_hours_sets_the_limit(state: Path, monkeypatch):
    monkeypatch.setenv("BACKUP_MAX_AGE_HOURS", "48")
    _write(state, "full", last_success="2026-12-04T09:00:00Z")

    assert get_backup_status(state, now=NOW).alert is False


def test_a_failed_binlog_copy_raises_an_alert(state: Path):
    _write(state, "binlogs", ok=False, last_success="2026-12-05T11:50:00Z",
           last_attempt="2026-12-05T11:55:00Z", error="cannot copy mysql-bin.000004 to /backups/binlogs")

    status = get_backup_status(state, now=NOW)

    assert status.reasons == ["binlog copy failed: cannot copy mysql-bin.000004 to /backups/binlogs"]


def test_binlogs_not_copied_for_longer_than_the_limit_raise_an_alert(state: Path, monkeypatch):
    _write(state, "binlogs", last_success="2026-12-05T11:20:00Z")  # 40 min ago

    assert get_backup_status(state, now=NOW).reasons == ["binlogs not copied for more than 30 min"]

    monkeypatch.setenv("BACKUP_BINLOG_MAX_AGE_MINUTES", "60")
    assert get_backup_status(state, now=NOW).alert is False


def test_an_unreadable_status_file_raises_an_alert(state: Path):
    (state / "full.json").write_text("{not json")

    status = get_backup_status(state, now=NOW)

    assert status.alert is True
    assert status.reasons == ["backup status unreadable (full.json)"]
