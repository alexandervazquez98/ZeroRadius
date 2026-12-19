"""
Backup status (#157): result of the last backup runs, for the panel alert.

The `backup` service (scripts/backup/zr-backup.sh) writes full.json and
binlogs.json to the shared `backup_state` volume after every run. This module
reads them and decides whether the panel shows an alert:

- no backup recorded, or a status file that cannot be read;
- the last full backup failed, or the last successful one is older than
  BACKUP_MAX_AGE_HOURS (default 26);
- the last binlog copy failed, or the last successful one is older than
  BACKUP_BINLOG_MAX_AGE_MINUTES (default 30).

While a full backup runs, the job also writes full.progress.json (#194); it is
returned as `running`, never as an alert.

It also returns the next scheduled full backup from BACKUP_TIME (#199).
"""

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_STATE_DIR = "/var/lib/zr-backup"
DEFAULT_MAX_AGE_HOURS = 26
DEFAULT_BINLOG_MAX_AGE_MINUTES = 30
# A progress file not updated for this long was left by a stopped service.
PROGRESS_STALE_AFTER = timedelta(minutes=10)
DEFAULT_BACKUP_TIME = "02:30"
_BACKUP_TIME = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")


@dataclass
class BackupRun:
    ok: bool
    last_attempt: Optional[str]
    last_success: Optional[str]
    file: Optional[str] = None
    error: Optional[str] = None
    # Full backups only (#197); absent in state written before it.
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    duration_seconds: Optional[int] = None
    size_bytes: Optional[int] = None


@dataclass
class BackupProgress:
    """A full backup in progress (#194). percent and eta_seconds are None while
    unknown; percent stops at 100 while the backup finishes."""

    started_at: Optional[str]
    percent: Optional[int]
    eta_seconds: Optional[int]


@dataclass
class BackupStatus:
    alert: bool
    reasons: list[str] = field(default_factory=list)
    full: Optional[BackupRun] = None
    binlogs: Optional[BackupRun] = None
    running: Optional[BackupProgress] = None
    # Next scheduled full backup (#199), None when BACKUP_TIME is invalid.
    next_full_at: Optional[str] = None


class _Unreadable(Exception):
    pass


def _positive_int(name: str, default: int) -> int:
    value = os.getenv(name, "").strip()
    if value.isdigit() and int(value) > 0:
        return int(value)
    if value:
        logger.warning("%s=%r is invalid; using %d", name, value, default)
    return default


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_time(value: Optional[str]) -> Optional[datetime]:
    """ISO timestamp of a state file, or None (public for the metrics endpoint)."""
    return _parse_time(value)


def _read(path: Path) -> Optional[BackupRun]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return BackupRun(
            ok=bool(data["ok"]),
            last_attempt=data.get("last_attempt"),
            last_success=data.get("last_success"),
            file=data.get("file"),
            error=data.get("error"),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            duration_seconds=data.get("duration_seconds"),
            size_bytes=data.get("size_bytes"),
        )
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.warning("Cannot read backup status %s: %s", path, e)
        raise _Unreadable(path.name) from e


def _int_or_none(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _read_progress(path: Path, now: datetime) -> Optional[BackupProgress]:
    """The running full backup, or None when there is none or the file is
    stale or unreadable (progress is informative: it never raises an alert)."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        updated = _parse_time(data.get("updated_at"))
    except (OSError, ValueError, AttributeError) as e:
        logger.warning("Cannot read backup progress %s: %s", path, e)
        return None
    if updated is None or now - updated > PROGRESS_STALE_AFTER:
        return None
    return BackupProgress(
        started_at=data.get("started_at"),
        percent=_int_or_none(data.get("percent")),
        eta_seconds=_int_or_none(data.get("eta_seconds")),
    )


def next_full_at(now: datetime) -> Optional[str]:
    """Next daily full backup at BACKUP_TIME (HH:MM UTC, as zr-backup.sh reads
    it), or None when the setting is invalid (the backup service refuses it)."""
    value = os.getenv("BACKUP_TIME", "").strip() or DEFAULT_BACKUP_TIME
    match = _BACKUP_TIME.match(value)
    if not match:
        return None
    run = now.astimezone(timezone.utc).replace(
        hour=int(match.group(1)), minute=int(match.group(2)), second=0, microsecond=0
    )
    if run <= now:
        run += timedelta(days=1)
    return run.strftime("%Y-%m-%dT%H:%M:%SZ")


def _too_old(run: BackupRun, limit: timedelta, now: datetime) -> bool:
    last = _parse_time(run.last_success)
    return last is None or now - last > limit


def get_backup_status(state_dir: Optional[Path] = None, now: Optional[datetime] = None) -> BackupStatus:
    """Current backup status read from the state directory."""
    directory = Path(state_dir or os.getenv("BACKUP_STATE_DIR", DEFAULT_STATE_DIR))
    now = now or datetime.now(timezone.utc)
    status = _evaluate(directory, now)
    status.running = _read_progress(directory / "full.progress.json", now)
    status.next_full_at = next_full_at(now)
    return status


def _evaluate(directory: Path, now: datetime) -> BackupStatus:
    max_age_hours = _positive_int("BACKUP_MAX_AGE_HOURS", DEFAULT_MAX_AGE_HOURS)
    binlog_max_minutes = _positive_int("BACKUP_BINLOG_MAX_AGE_MINUTES", DEFAULT_BINLOG_MAX_AGE_MINUTES)

    runs: dict[str, Optional[BackupRun]] = {}
    for kind in ("full", "binlogs"):
        try:
            runs[kind] = _read(directory / f"{kind}.json")
        except _Unreadable as e:
            return BackupStatus(alert=True, reasons=[f"backup status unreadable ({e})"])
    full, binlogs = runs["full"], runs["binlogs"]

    if full is None:
        return BackupStatus(alert=True, reasons=["no backup recorded"], binlogs=binlogs)

    reasons: list[str] = []
    if not full.ok:
        reasons.append(f"last full backup failed: {full.error or 'unknown error'}")
    if _too_old(full, timedelta(hours=max_age_hours), now):
        reasons.append(f"last successful full backup is older than {max_age_hours} h")
    if binlogs is None:
        reasons.append("no binlog copy recorded")
    else:
        if not binlogs.ok:
            reasons.append(f"binlog copy failed: {binlogs.error or 'unknown error'}")
        elif _too_old(binlogs, timedelta(minutes=binlog_max_minutes), now):
            reasons.append(f"binlogs not copied for more than {binlog_max_minutes} min")
    return BackupStatus(alert=bool(reasons), reasons=reasons, full=full, binlogs=binlogs)
