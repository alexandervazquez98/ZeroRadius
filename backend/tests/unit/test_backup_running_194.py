"""Backup status while a full backup runs (#194).

zr-backup.sh writes full.progress.json during a full backup; get_backup_status()
returns it as `running`, and None when no backup runs.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services.backup_status import BackupProgress, get_backup_status

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _progress(d: Path, updated: datetime = NOW, **kw) -> None:
    data = {
        "started_at": "2026-12-05T11:50:00Z", "updated_at": _iso(updated),
        "bytes_done": 400, "bytes_total": 1000, "percent": 40, "eta_seconds": 900,
    }
    data.update(kw)
    (d / "full.progress.json").write_text(json.dumps(data))


@pytest.fixture
def state(tmp_path: Path) -> Path:
    d = tmp_path / "state"
    d.mkdir()
    ok = {"ok": True, "last_attempt": "2026-12-05T02:30:40Z", "last_success": "2026-12-05T02:30:40Z"}
    (d / "full.json").write_text(json.dumps({"kind": "full", **ok}))
    (d / "binlogs.json").write_text(json.dumps({
        "kind": "binlogs", "ok": True, "last_attempt": "2026-12-05T11:55:00Z", "last_success": "2026-12-05T11:55:00Z",
    }))
    return d


def test_running_is_none_when_no_backup_runs(state: Path):
    status = get_backup_status(state, now=NOW)

    assert status.running is None
    assert status.alert is False


def test_running_reports_percent_and_eta(state: Path):
    _progress(state)

    status = get_backup_status(state, now=NOW)

    assert status.running == BackupProgress(started_at="2026-12-05T11:50:00Z", percent=40, eta_seconds=900)
    # The other fields keep their meaning.
    assert status.alert is False
    assert status.full is not None and status.full.ok is True


def test_running_is_reported_with_the_first_backup_still_missing(tmp_path: Path):
    d = tmp_path / "state"
    d.mkdir()
    _progress(d)

    status = get_backup_status(d, now=NOW)

    assert status.alert is True
    assert status.reasons == ["no backup recorded"]
    assert status.running is not None and status.running.percent == 40


def test_a_stale_progress_file_is_ignored(state: Path):
    # Left behind by a backup service stopped in the middle of a run.
    _progress(state, updated=NOW - timedelta(minutes=11))

    assert get_backup_status(state, now=NOW).running is None


def test_an_unreadable_progress_file_is_ignored_without_alert(state: Path):
    (state / "full.progress.json").write_text("{not json")

    status = get_backup_status(state, now=NOW)

    assert status.running is None
    assert status.alert is False


def test_unknown_percent_and_eta_stay_none(state: Path):
    _progress(state, percent=None, eta_seconds=None)

    running = get_backup_status(state, now=NOW).running

    assert running == BackupProgress(started_at="2026-12-05T11:50:00Z", percent=None, eta_seconds=None)
