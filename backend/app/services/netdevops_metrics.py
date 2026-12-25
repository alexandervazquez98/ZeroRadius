"""
Series of the NetDevOps modules for ``GET /metrics`` (#281).

Only the primary exports them: a replica holds a copy of the same rows, and
exporting them there would raise every alert twice. A module that is off
exports nothing. Each section is read on its own, so a failing query loses
only that section and is reported by ``zr_netdevops_metrics_up``.

Every query reads small tables (one row per NAS, per run or per change).
Labels never carry an error text, a user name or a secret.
"""

from __future__ import annotations

import datetime
import logging
from typing import Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import (
    AutomationRun,
    ChangeRecord,
    ConfigCommit,
    Nas,
    NasBackupStatus,
    NasLocalAccount,
    NasManagement,
    NasSecretRotation,
    NasSshHostKey,
)
from app.services import compliance
from app.services.ansible_engine import PLAYBOOKS
from app.services.modules import enabled_keys, should_run_module_workers
from app.services.update_orders import naive_utc

logger = logging.getLogger(__name__)

# The same limit as the backup status page (#269).
BACKUP_STALE_AFTER = datetime.timedelta(hours=24)
# A rotation that has not moved for this long was interrupted.
ROTATION_STUCK_AFTER = datetime.timedelta(hours=1)

RUN_STATES = frozenset({"pending", "running", "successful", "failed", "timeout", "error"})
CHANGE_TYPES = frozenset({"standard", "normal", "emergency"})

Sample = tuple[dict[str, str], float]
# (name, help text, samples)
Family = tuple[str, str, list[Sample]]
Section = Callable[[AsyncSession], Awaitable[list[Family]]]


def _now() -> datetime.datetime:
    return naive_utc(datetime.datetime.now(datetime.timezone.utc))


def _epoch(value: datetime.datetime) -> int:
    return int(value.replace(tzinfo=datetime.timezone.utc).timestamp())


def _device(nas_id: int, shortname: str | None, nasname: str) -> dict[str, str]:
    return {"nas_id": str(nas_id), "nas": shortname or nasname}


def _bounded(value: str, known: frozenset[str]) -> str:
    return value if value in known else "other"


async def _config_backup(db: AsyncSession) -> list[Family]:
    rows = await db.execute(
        select(
            Nas.id,
            Nas.shortname,
            Nas.nasname,
            NasBackupStatus.last_success_at,
            NasBackupStatus.failing_since,
        )
        .join(NasManagement, NasManagement.nas_id == Nas.id)
        .outerjoin(NasBackupStatus, NasBackupStatus.nas_id == Nas.id)
        .where(NasManagement.backup_enabled.is_(True))
        .order_by(Nas.id)
    )
    cutoff = _now() - BACKUP_STALE_AFTER
    stale: list[Sample] = []
    failing: list[Sample] = []
    success: list[Sample] = []
    for nas_id, shortname, nasname, last_success, failing_since in rows.all():
        labels = _device(nas_id, shortname, nasname)
        stale.append((labels, int(last_success is None or last_success < cutoff)))
        failing.append((labels, int(failing_since is not None)))
        if last_success is not None:
            success.append((labels, _epoch(last_success)))
    return [
        (
            "zr_device_backup_stale",
            "1 when a NAS with backups on has no successful backup in the last 24 h, or never had one.",
            stale,
        ),
        ("zr_device_backup_failing", "1 while the backups of the NAS are failing.", failing),
        (
            "zr_device_backup_last_success_timestamp_seconds",
            "Unix time of the last successful configuration backup of the NAS.",
            success,
        ),
    ]


def _rotation_failed(target: str, state: str, has_error: bool, stuck: bool) -> bool:
    if state in ("rotating", "verifying"):
        return stuck
    if target == "local_account":
        # A rejected rotation goes back to "active" or "none" and keeps the reason.
        return state in ("failed", "cleanup_pending") or has_error
    # "done" may keep a warning; "reverted" without a reason was closed by hand.
    return state in ("failed", "manual") or (state == "reverted" and has_error)


async def _credential_rotation(db: AsyncSession) -> list[Family]:
    ages: list[Sample] = []
    results: list[Sample] = []
    stuck_before = _now() - ROTATION_STUCK_AFTER
    for target, model in (("local_account", NasLocalAccount), ("radius_secret", NasSecretRotation)):
        rows = await db.execute(
            select(
                Nas.id,
                Nas.shortname,
                Nas.nasname,
                model.state,
                model.last_error.is_not(None),
                model.updated_at,
                model.last_rotated_at,
            )
            .join(model, model.nas_id == Nas.id)
            .order_by(Nas.id)
        )
        for nas_id, shortname, nasname, state, has_error, updated_at, rotated_at in rows.all():
            labels = {**_device(nas_id, shortname, nasname), "target": target}
            failed = _rotation_failed(target, state, bool(has_error), updated_at < stuck_before)
            results.append(({**labels, "state": state}, int(failed)))
            # No recorded rotation: the age is unknown, so there is no series.
            if rotated_at is not None:
                ages.append((labels, _epoch(rotated_at)))
    automation = await db.execute(
        select(AutomationRun.playbook, AutomationRun.state, func.count())
        .group_by(AutomationRun.playbook, AutomationRun.state)
    )
    runs: dict[tuple[str, str], int] = {}
    for playbook, state, count in automation.all():
        key = (_bounded(playbook, PLAYBOOKS), _bounded(state, RUN_STATES))
        runs[key] = runs.get(key, 0) + count
    return [
        (
            "zr_device_credential_last_rotation_timestamp_seconds",
            "Unix time of the last rotation ZeroRadius recorded for this credential of the NAS.",
            ages,
        ),
        (
            "zr_device_credential_rotation_failed",
            "1 when the credential rotation of the NAS failed, is incomplete or is stuck.",
            results,
        ),
        (
            "zr_automation_runs",
            "Recorded automation runs, by playbook and state.",
            [({"playbook": p, "state": s}, n) for (p, s), n in sorted(runs.items())],
        ),
    ]


async def _device_access(db: AsyncSession) -> list[Family]:
    pending = await db.scalar(
        select(func.count())
        .select_from(NasSshHostKey)
        .where(NasSshHostKey.pending_public_key.is_not(None))
    )
    return [
        (
            "zr_ssh_host_keys_pending",
            "SSH host keys waiting for an administrator to accept them.",
            [({}, pending or 0)],
        )
    ]


async def _change_control(db: AsyncSession) -> list[Family]:
    cancelled = ChangeRecord.cancelled_at.is_not(None)
    records = await db.execute(
        select(ChangeRecord.type, cancelled, func.count()).group_by(ChangeRecord.type, cancelled)
    )
    counts: dict[tuple[str, str], int] = {}
    for type_, is_cancelled, count in records.all():
        key = (_bounded(type_, CHANGE_TYPES), "cancelled" if is_cancelled else "active")
        counts[key] = counts.get(key, 0) + count
    total, registered = (
        await db.execute(select(func.count(), func.count(ConfigCommit.change_id)))
    ).one()
    return [
        (
            "zr_change_records",
            "Change records, by type and status.",
            [({"type": t, "status": s}, n) for (t, s), n in sorted(counts.items())],
        ),
        (
            "zr_config_changes",
            "Stored configuration changes, by whether a change record covers them.",
            [
                ({"result": "registered"}, registered),
                ({"result": "unregistered"}, total - registered),
            ],
        ),
    ]


async def _compliance(db: AsyncSession) -> list[Family]:
    devices = await compliance.load_devices(db, _now())
    return [
        (
            "zr_device_compliance_drift",
            "1 when the last backup of the NAS breaks a rule without an exception; absent while unknown.",
            [
                (_device(d.nas.id, d.nas.shortname, d.nas.nasname), int(d.status == "drift"))
                for d in devices
                if d.status not in ("no_data", "pending")
            ],
        ),
        (
            "zr_compliance_devices",
            "NAS with compliance rules, by status.",
            [({"status": s}, n) for s, n in compliance.count_statuses(devices).items()],
        ),
    ]


# Section name -> (module that must be on, query).
SECTIONS: dict[str, tuple[str, Section]] = {
    "device_access": ("device_access", _device_access),
    "config_backup": ("config_backup", _config_backup),
    "credential_rotation": ("credential_rotation", _credential_rotation),
    "change_control": ("change_control", _change_control),
    "compliance": ("compliance", _compliance),
}


async def _rollback(db: AsyncSession) -> None:
    try:
        await db.rollback()
    except Exception as exc:
        logger.warning("Metrics: rollback failed: %s", type(exc).__name__)


async def collect(db: AsyncSession) -> list[Family]:
    """Families of the enabled modules; never raises."""
    if not should_run_module_workers():
        return []
    families: list[Family] = []
    up: list[Sample] = []
    try:
        enabled = await enabled_keys(db)
    except Exception as exc:
        logger.warning("Metrics: module state not read: %s", type(exc).__name__)
        await _rollback(db)
        enabled = set()
        up.append(({"section": "modules"}, 0))
    for name, (module, query) in SECTIONS.items():
        if module not in enabled:
            continue
        try:
            families += await query(db)
            up.append(({"section": name}, 1))
        except Exception as exc:
            logger.warning("Metrics: %s section not read: %s", name, type(exc).__name__)
            await _rollback(db)
            up.append(({"section": name}, 0))
    if up:
        families.append(
            (
                "zr_netdevops_metrics_up",
                "1 when this NetDevOps section was read, 0 when its query failed.",
                up,
            )
        )
    return families
