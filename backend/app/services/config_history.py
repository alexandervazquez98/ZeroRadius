"""
Configuration history and notifications of the config backup module (#269).

The history lives in Oxidized's Git repository, inside the Oxidized
container. It is read there with ``git`` run as the ``oxidized`` user through
the Docker socket the backend already uses, so the repository needs no extra
mount and no Git library. The container runs while the module is enabled.

"Who changed what" comes from the configuration-change syslog messages of the
NAS (#267) received between two versions.
"""

from __future__ import annotations

import datetime
import difflib
import logging
import re
from dataclasses import dataclass
from typing import Optional, Sequence

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Nas, NasBackupStatus, NasManagement, Notification, SyslogEvent
from app.services.change_author import extract_user
from app.services.config_change import is_config_change

logger = logging.getLogger(__name__)

REPO_PATH = "/home/oxidized/.config/oxidized/repo/configs.git"
# Full commit ids only: no prefix or ref name can resolve to another object.
OID_RE = re.compile(r"[0-9a-f]{40}")
SOURCE = "config_backup"
STALE_AFTER_HOURS = 24
DIFF_CONTEXT = 3
# Changes before the oldest listed version are looked up this far back.
FIRST_VERSION_LOOKBACK = datetime.timedelta(days=1)
MAX_CHANGE_EVENTS = 1000


class OxidizedNotRunning(RuntimeError):
    pass


class VersionNotFound(LookupError):
    pass


def _utc_naive(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is not None:
        value = value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return value


class DockerGitRepo:
    """Read-only Git commands in the Oxidized container."""

    def _git(self, *args: str) -> tuple[int, str]:
        import docker

        from app.services.oxidized import CONTAINER_NAME, DOCKER_TIMEOUT

        try:
            container = docker.from_env(timeout=DOCKER_TIMEOUT).containers.get(CONTAINER_NAME)
        except Exception as exc:
            raise OxidizedNotRunning() from exc
        if container.status != "running":
            raise OxidizedNotRunning()
        code, out = container.exec_run(["git", "-C", REPO_PATH, *args], user="oxidized")
        return code, (out or b"").decode("utf-8", "replace")

    def log(self, node: str, limit: int) -> list[tuple[str, datetime.datetime]]:
        code, out = self._git("log", f"-n{limit}", "--format=%H%x09%cI", "--", node)
        if code != 0:
            # No repository yet (first backup still running) or no commit for the node.
            return []
        versions = []
        for line in out.splitlines():
            oid, _, when = line.partition("\t")
            if OID_RE.fullmatch(oid) and when:
                versions.append((oid, _utc_naive(datetime.datetime.fromisoformat(when))))
        return versions

    def show(self, node: str, oid: str) -> str:
        code, out = self._git("show", f"{oid}:{node}")
        if code != 0:
            raise VersionNotFound(oid)
        return out


repo = DockerGitRepo()


# ---------------------------------------------------------------------------
# Who changed what
# ---------------------------------------------------------------------------


def device_ips(nas: Nas, mgmt: Optional[NasManagement]) -> set[str]:
    ips = {nas.nasname}
    if mgmt is not None and mgmt.mgmt_ip:
        ips.add(mgmt.mgmt_ip)
    return ips


async def changes_by_version(
    db: AsyncSession,
    ips: set[str],
    versions: Sequence[tuple[str, datetime.datetime]],
    boundary: Optional[datetime.datetime],
) -> dict[str, list[dict]]:
    """Config-change syslog messages received after the previous version and up
    to each version. ``versions`` is newest first; ``boundary`` is the date of
    the version before the oldest one listed, if any. ``user`` is the user the
    message names, or None."""
    result: dict[str, list[dict]] = {oid: [] for oid, _ in versions}
    if not versions:
        return result
    oldest = versions[-1][1]
    start = boundary or oldest - FIRST_VERSION_LOOKBACK
    rows = (
        await db.execute(
            select(SyslogEvent.received_at, SyslogEvent.program, SyslogEvent.message)
            .where(SyslogEvent.device_ip.in_(ips))
            .where(SyslogEvent.received_at > start, SyslogEvent.received_at <= versions[0][1])
            .where(
                or_(
                    SyslogEvent.program.like("%CONFIG_I%"),
                    SyslogEvent.message.like("%CONFIG_I%"),
                    SyslogEvent.message.like("% by %"),
                    SyslogEvent.message.like("%Configuration change activated%"),
                )
            )
            .order_by(SyslogEvent.received_at)
            .limit(MAX_CHANGE_EVENTS)
        )
    ).all()
    # Ascending version dates with the lower bound of each window.
    ascending = list(reversed(versions))
    for received_at, program, message in rows:
        if not is_config_change(program, message):
            continue
        lower = start
        for oid, when in ascending:
            if lower < received_at <= when:
                user = extract_user(program, message)
                result[oid].append({"received_at": received_at, "message": message, "user": user})
                break
            lower = when
    return result


# ---------------------------------------------------------------------------
# Side-by-side diff
# ---------------------------------------------------------------------------


def diff_rows(old: str, new: str, context: Optional[int] = DIFF_CONTEXT) -> tuple[list[dict], int, int]:
    """Aligned rows for a side-by-side view, with ``context`` equal lines around
    each change; longer equal runs become one ``skip`` row. ``context=None``
    keeps every line."""
    a = old.splitlines()
    b = new.splitlines()
    rows: list[dict] = []
    added = removed = 0

    def row(kind, left_no, left, right_no, right, count=None):
        rows.append({"type": kind, "left_no": left_no, "left": left,
                     "right_no": right_no, "right": right, "count": count})

    opcodes = difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes()
    for index, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            length = i2 - i1
            head = (context or 0) if index > 0 else 0
            tail = (context or 0) if index < len(opcodes) - 1 else 0
            if context is None or length <= head + tail:
                for k in range(length):
                    row("equal", i1 + k + 1, a[i1 + k], j1 + k + 1, b[j1 + k])
                continue
            for k in range(head):
                row("equal", i1 + k + 1, a[i1 + k], j1 + k + 1, b[j1 + k])
            hidden = length - head - tail
            row("skip", i1 + head + 1, None, j1 + head + 1, None, hidden)
            for k in range(length - tail, length):
                row("equal", i1 + k + 1, a[i1 + k], j1 + k + 1, b[j1 + k])
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1
            for k in range(max(i2 - i1, j2 - j1)):
                left_i = i1 + k if i1 + k < i2 else None
                right_j = j1 + k if j1 + k < j2 else None
                if left_i is not None and right_j is not None:
                    row("replace", left_i + 1, a[left_i], right_j + 1, b[right_j])
                elif left_i is not None:
                    row("delete", left_i + 1, a[left_i], None, None)
                else:
                    row("insert", None, None, right_j + 1, b[right_j])
        elif tag == "delete":
            removed += i2 - i1
            for k in range(i1, i2):
                row("delete", k + 1, a[k], None, None)
        else:  # insert
            added += j2 - j1
            for k in range(j1, j2):
                row("insert", None, None, k + 1, b[k])
    return rows, added, removed


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


async def add_notification(
    db: AsyncSession, *, level: str, title: str, message: str, dedup_key: str, source: str = SOURCE
) -> bool:
    """Add one notification unless its dedup_key exists; the caller commits."""
    exists = await db.scalar(select(Notification.id).where(Notification.dedup_key == dedup_key))
    if exists is not None:
        return False
    try:
        async with db.begin_nested():
            db.add(Notification(source=source, level=level, title=title[:255],
                                message=message, dedup_key=dedup_key[:191]))
    except IntegrityError:
        return False  # another request added it first
    logger.info("Notification: %s: %s", level, title)
    return True


def nas_label(nas: Nas) -> str:
    return nas.shortname or nas.nasname


async def notify_changed(db: AsyncSession, nas: Nas, commit: str) -> None:
    await add_notification(
        db,
        level="info",
        title=f"Configuration changed: {nas_label(nas)}",
        message=f"{nas_label(nas)} ({nas.nasname}): a new configuration was stored, commit {commit[:8]}.",
        dedup_key=f"{SOURCE}:changed:{nas.id}:{commit}",
    )


async def notify_failed(db: AsyncSession, nas: Nas, status: NasBackupStatus) -> None:
    await add_notification(
        db,
        level="error",
        title=f"Config backup failed: {nas_label(nas)}",
        message=(
            f"{nas_label(nas)} ({nas.nasname}): {status.last_error or 'Backup failed'}. "
            "Further failures are not notified until a backup succeeds."
        ),
        dedup_key=f"{SOURCE}:failed:{nas.id}:{status.failing_since.isoformat()}",
    )


async def notify_stale(db: AsyncSession) -> None:
    """One warning per NAS and last success older than 24 h. A NAS that never
    succeeded is reported by the failed notification instead."""
    cutoff = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(
        hours=STALE_AFTER_HOURS
    )
    rows = (
        await db.execute(
            select(Nas, NasBackupStatus)
            .join(NasManagement, NasManagement.nas_id == Nas.id)
            .join(NasBackupStatus, NasBackupStatus.nas_id == Nas.id)
            .where(NasManagement.backup_enabled.is_(True))
            .where(NasBackupStatus.last_success_at.is_not(None))
            .where(NasBackupStatus.last_success_at < cutoff)
        )
    ).all()
    for nas, status in rows:
        await add_notification(
            db,
            level="warning",
            title=f"Config backup older than {STALE_AFTER_HOURS} h: {nas_label(nas)}",
            message=(
                f"{nas_label(nas)} ({nas.nasname}): last successful backup "
                f"{status.last_success_at:%Y-%m-%d %H:%M:%S} UTC."
            ),
            dedup_key=f"{SOURCE}:stale:{nas.id}:{status.last_success_at.isoformat()}",
        )
    await db.commit()
