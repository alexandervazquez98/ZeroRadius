"""
Backups of each node (#335), from the report in its heartbeat.

`backup_report` holds the line scripts/backup/zr-backup.sh writes after every run:

    1:<full ok>:<last full>:<size>:<binlogs ok>:<last binlog copy>:<free bytes>

Times are UTC epochs and 0 means none. The limits are those of the primary's own
backups (BACKUP_MAX_AGE_HOURS, BACKUP_BINLOG_MAX_AGE_MINUTES), compared with now:
a node that stopped reporting ends in alert too. A replica far behind the primary
is in alert because its backups hold old data.
"""

import re
from datetime import datetime, timezone
from typing import Any, Optional

from app.services.backup_status import (
    DEFAULT_BINLOG_MAX_AGE_MINUTES,
    DEFAULT_MAX_AGE_HOURS,
    _positive_int,
)

_REPORT = re.compile(r"^1((?::[0-9]{1,15}){6})$")


def _iso(epoch: int) -> Optional[str]:
    if not epoch:
        return None
    try:
        return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, ValueError, OSError):
        return None


def _space_reasons(size: int, free: int) -> list[str]:
    # 0 is unknown; the report says 1 for a full disk.
    if size and free and free < 2 * size:
        return ["low disk space for backups: less than twice the last full backup"]
    return []


def _parse(row: Any) -> Optional[list[int]]:
    # Rows from before #335 (or test doubles) may lack the column.
    match = _REPORT.match(getattr(row, "backup_report", None) or "")
    return [int(v) for v in match.group(1)[1:].split(":")] if match else None


def backup_info(row: Any, now: datetime) -> Optional[dict]:
    """State of the backups of one node, or None when it reports none."""
    values = _parse(row)
    if values is None:
        return None
    full_ok, full_at, size, binlogs_ok, binlog_at, free = values
    epoch = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).timestamp()
    max_hours = _positive_int("BACKUP_MAX_AGE_HOURS", DEFAULT_MAX_AGE_HOURS)
    max_minutes = _positive_int("BACKUP_BINLOG_MAX_AGE_MINUTES", DEFAULT_BINLOG_MAX_AGE_MINUTES)

    reasons: list[str] = []
    if not full_at:
        reasons.append("no full backup yet")
    else:
        if not full_ok:
            reasons.append("the last full backup failed")
        if epoch - full_at > max_hours * 3600:
            reasons.append(f"last full backup is older than {max_hours} h")
        if not binlogs_ok:
            reasons.append("the last binlog copy failed")
        elif epoch - binlog_at > max_minutes * 60:
            reasons.append(f"binlogs not copied for more than {max_minutes} min")
    if row.node_role != "primary":
        lag = row.replication_lag_seconds
        if lag is None:
            reasons.append("replication state unknown: the backups may hold old data")
        elif lag > max_minutes * 60:
            reasons.append(f"replication is {lag // 60} min behind: the backups hold old data")
    reasons += _space_reasons(size, free)
    return {
        "alert": bool(reasons),
        "reasons": reasons,
        "last_full_at": _iso(full_at),
        "last_full_size_bytes": size or None,
        "last_binlog_at": _iso(binlog_at),
        "free_bytes": free or None,
    }


def notify_reasons(row: Any, now: datetime) -> list[str]:
    """Reasons worth a notification. The other alerts of the primary already come
    from its own backup status (BackupWatcher.check)."""
    if row.node_role == "primary":
        values = _parse(row)
        return _space_reasons(values[2], values[5]) if values else []
    info = backup_info(row, now)
    return info["reasons"] if info else []
