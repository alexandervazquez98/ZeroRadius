"""Next scheduled full backup (#199): computed from BACKUP_TIME (HH:MM UTC),
the same setting the backup service uses, for the Nodes page card."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.backup_status import get_backup_status

NOON = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def state(tmp_path: Path) -> Path:
    d = tmp_path / "state"
    d.mkdir()
    return d


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("BACKUP_TIME", raising=False)


def test_default_time_is_02_30_utc_tomorrow_after_it_passed(state: Path):
    assert get_backup_status(state, now=NOON).next_full_at == "2026-12-06T02:30:00Z"


def test_later_today_when_the_time_has_not_come(state: Path, monkeypatch):
    monkeypatch.setenv("BACKUP_TIME", "23:15")

    assert get_backup_status(state, now=NOON).next_full_at == "2026-12-05T23:15:00Z"


def test_exactly_at_the_time_the_next_one_is_tomorrow(state: Path, monkeypatch):
    monkeypatch.setenv("BACKUP_TIME", "12:00")

    assert get_backup_status(state, now=NOON).next_full_at == "2026-12-06T12:00:00Z"


def test_an_invalid_time_gives_no_schedule(state: Path, monkeypatch):
    # The backup service refuses it and does not run.
    monkeypatch.setenv("BACKUP_TIME", "2:30pm")

    assert get_backup_status(state, now=NOON).next_full_at is None


def test_schedule_is_returned_with_an_unreadable_status_file(state: Path):
    (state / "full.json").write_text("{broken")

    status = get_backup_status(state, now=NOON)

    assert status.alert is True
    assert status.next_full_at == "2026-12-06T02:30:00Z"
