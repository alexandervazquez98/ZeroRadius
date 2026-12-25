"""
Compliance module (#273): golden configuration per NAS category.

A worker on the primary compares the last stored configuration of each NAS
with the rules of its category. It works by state, not by event: a NAS is
checked again when its last commit or its rules differ from the ones of its
stored result, so a new backup, an edited rule and a NAS moved to another
category are all picked up on the next pass. Devices are never contacted.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Optional

from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import (
    ComplianceDaily,
    ComplianceException,
    ComplianceResult,
    ComplianceRule,
    ComplianceViolation,
    Nas,
    NasBackupStatus,
    NasCategory,
    NasManagement,
)
from app.services import config_history
from app.services.config_history import STALE_AFTER_HOURS, add_notification, nas_label
from app.services.oxidized import node_name
from app.services.update_orders import naive_utc

logger = logging.getLogger(__name__)

SOURCE = "compliance"
WORKER_INTERVAL_SECONDS = 60
MAX_LINE = 255
STATUSES = ("drift", "outdated", "no_data", "pending", "compliant")


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def matches(rule: ComplianceRule, line: str) -> bool:
    """Compare one line, without its indentation. In a pattern ``*`` is any
    text; plain searches keep it linear on any input."""
    if rule.match != "pattern":
        return line == rule.text
    first, *rest = rule.text.split("*")
    if not rest:
        return line == first
    last = rest.pop()
    if len(line) < len(first) + len(last) or not line.startswith(first) or not line.endswith(last):
        return False
    pos, end = len(first), len(line) - len(last)
    for part in rest:
        found = line.find(part, pos, end)
        if found < 0:
            return False
        pos = found + len(part)
    return True


def check(rules: Iterable[ComplianceRule], config: str) -> dict[int, Optional[str]]:
    """The rules ``config`` breaks: rule id to the forbidden line found, or
    None when a required line is missing."""
    lines = [line.strip() for line in config.splitlines()]
    broken: dict[int, Optional[str]] = {}
    for rule in rules:
        found = next((line for line in lines if matches(rule, line)), None)
        if rule.expect == "present" and found is None:
            broken[rule.id] = None
        elif rule.expect == "absent" and found is not None:
            broken[rule.id] = found[:MAX_LINE]
    return broken


def rules_hash(rules: Iterable[ComplianceRule]) -> str:
    data = sorted((r.id, r.expect, r.match, r.text) for r in rules)
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


class RuleSet:
    """The enabled rules, by the NAS they apply to."""

    def __init__(self, rules: Iterable[ComplianceRule]) -> None:
        self._by_category: dict[int, list[ComplianceRule]] = defaultdict(list)
        for rule in rules:
            self._by_category[rule.category_id].append(rule)
        self._cache: dict[tuple, tuple[list[ComplianceRule], str]] = {}

    @property
    def categories(self) -> list[int]:
        return list(self._by_category)

    def applying(self, category_id: Optional[int], model: Optional[str]) -> tuple[list[ComplianceRule], str]:
        key = (category_id, model)
        if key not in self._cache:
            rules = [r for r in self._by_category.get(category_id, ()) if r.model in (None, model)]
            self._cache[key] = (rules, rules_hash(rules))
        return self._cache[key]


async def load_rules(db: AsyncSession) -> RuleSet:
    rows = await db.execute(select(ComplianceRule).where(ComplianceRule.enabled.is_(True)))
    return RuleSet(rows.scalars().all())


# ---------------------------------------------------------------------------
# State of the devices
# ---------------------------------------------------------------------------


@dataclass
class Device:
    nas: Nas
    category_name: str
    model: Optional[str]
    rules: list[ComplianceRule]
    rules_hash: str
    # Commit of the last configuration; None without a usable backup.
    commit: Optional[str]
    last_success_at: Optional[datetime.datetime]
    result: Optional[ComplianceResult]
    outdated: bool = False
    violations: list[ComplianceViolation] = field(default_factory=list)
    # Accepted deviations that have not ended, by rule.
    exceptions: dict[int, ComplianceException] = field(default_factory=dict)
    # Rules whose exception ended and is not notified yet.
    ended: set[int] = field(default_factory=set)

    @property
    def open_violations(self) -> list[ComplianceViolation]:
        return [v for v in self.violations if v.rule_id not in self.exceptions]

    @property
    def current(self) -> bool:
        return (
            self.result is not None
            and self.result.commit == self.commit
            and self.result.rules_hash == self.rules_hash
        )

    @property
    def status(self) -> str:
        if self.commit is None:
            return "no_data"
        if not self.current:
            return "pending"
        if self.open_violations:
            return "drift"
        return "outdated" if self.outdated else "compliant"


async def load_devices(db: AsyncSession, now: datetime.datetime) -> list[Device]:
    """Every NAS with at least one enabled rule, by name."""
    rules = await load_rules(db)
    cutoff = now - datetime.timedelta(hours=STALE_AFTER_HOURS)
    rows = await db.execute(
        select(Nas, NasCategory.name, NasManagement, NasBackupStatus, ComplianceResult)
        .join(NasCategory, NasCategory.id == Nas.category_id)
        .outerjoin(NasManagement, NasManagement.nas_id == Nas.id)
        .outerjoin(NasBackupStatus, NasBackupStatus.nas_id == Nas.id)
        .outerjoin(ComplianceResult, ComplianceResult.nas_id == Nas.id)
        .where(Nas.category_id.in_(rules.categories))
        .order_by(Nas.nasname, Nas.id)
    )
    devices = {}
    for nas, category, mgmt, backup, result in rows:
        applying, digest = rules.applying(nas.category_id, mgmt.model if mgmt else None)
        if not applying:
            continue
        usable = mgmt is not None and mgmt.backup_enabled and backup is not None and backup.last_success_at
        devices[nas.id] = Device(
            nas=nas,
            category_name=category,
            model=mgmt.model if mgmt else None,
            rules=applying,
            rules_hash=digest,
            commit=backup.last_commit if usable else None,
            last_success_at=backup.last_success_at if backup else None,
            result=result,
            outdated=bool(usable) and backup.last_success_at < cutoff,
        )
    for violation in (await db.execute(select(ComplianceViolation))).scalars():
        device = devices.get(violation.nas_id)
        if device is not None and device.current:
            device.violations.append(violation)
    for exception in (await db.execute(select(ComplianceException))).scalars():
        device = devices.get(exception.nas_id)
        if device is None:
            continue
        if exception.expires_at > now:
            device.exceptions[exception.rule_id] = exception
        else:
            device.ended.add(exception.rule_id)
    return list(devices.values())


def count_statuses(devices: Iterable[Device]) -> dict[str, int]:
    counts = dict.fromkeys(STATUSES, 0)
    for device in devices:
        counts[device.status] += 1
    return counts


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


async def _store(maker, device: Device, broken: dict[int, Optional[str]], now: datetime.datetime) -> None:
    """Save the result of one NAS."""
    nas_id = device.nas.id
    async with maker() as db:
        before = {
            v.rule_id: v
            for v in (
                await db.execute(select(ComplianceViolation).where(ComplianceViolation.nas_id == nas_id))
            ).scalars()
        }
        for rule_id, row in before.items():
            if rule_id not in broken:
                await db.delete(row)
        for rule_id, line in broken.items():
            if rule_id in before:
                before[rule_id].line = line
            else:
                db.add(ComplianceViolation(nas_id=nas_id, rule_id=rule_id, line=line, since=now))
        result = await db.get(ComplianceResult, nas_id)
        if result is None:
            result = ComplianceResult(nas_id=nas_id, notified=False)
            db.add(result)
        result.commit = device.commit
        result.rules_hash = device.rules_hash
        result.checked_at = now
        await db.commit()


async def _notify(db: AsyncSession, devices: Iterable[Device], now: datetime.datetime) -> None:
    """One notification for each device that stops complying, breaks another
    rule, or whose exception ended. Never one for several devices.
    ``notified`` is cleared once it complies, and an exception that ended is
    deleted once it is handled here."""
    drifted = []
    for device in devices:
        if not device.current:
            continue
        broken = device.open_violations
        if broken and (
            not device.result.notified or any(v.since == now or v.rule_id in device.ended for v in broken)
        ):
            drifted.append((device, len(broken)))
        device.result.notified = bool(broken)
        if device.ended:
            # By date: an admin may have renewed it meanwhile.
            await db.execute(
                delete(ComplianceException).where(
                    ComplianceException.nas_id == device.nas.id, ComplianceException.expires_at <= now
                )
            )
    for device, count in drifted:
        await add_notification(
            db,
            level="warning",
            title=f"Device does not comply: {nas_label(device.nas)}",
            message=(
                f"{nas_label(device.nas)} ({device.nas.nasname}) breaks {count} "
                f"rule{'' if count == 1 else 's'} of {device.category_name}."
            ),
            dedup_key=f"{SOURCE}:drift:{device.nas.id}:{now.isoformat()}",
            source=SOURCE,
        )


async def _snapshot(db: AsyncSession, devices: Iterable[Device], now: datetime.datetime) -> None:
    """The counts of today, for the weekly report: its last pass stays."""
    counts = count_statuses(devices)
    values = {
        "compliant": counts["compliant"],
        "drift": counts["drift"],
        "unknown": counts["outdated"] + counts["no_data"] + counts["pending"],
    }
    row = await db.get(ComplianceDaily, now.date())
    if row is None:
        if not any(values.values()):
            return
        row = ComplianceDaily(day=now.date())
        db.add(row)
    for key, value in values.items():
        setattr(row, key, value)


async def evaluate(maker, now: Optional[datetime.datetime] = None) -> int:
    """One pass: check the NAS whose result is not current. Returns how many
    were checked."""
    now = now or naive_utc()
    async with maker() as db:
        devices = await load_devices(db, now)
        # Results of NAS that no rule applies to any more. Read first: a DELETE
        # on every pass would lock the tables that the API writes.
        known = {d.nas.id for d in devices}
        gone = [n for n in (await db.execute(select(ComplianceResult.nas_id))).scalars() if n not in known]
        if gone:
            for model in (ComplianceViolation, ComplianceResult):
                await db.execute(delete(model).where(model.nas_id.in_(gone)))
            await db.commit()
    checked = failed = 0
    for device in devices:
        if device.commit is None or device.current:
            continue
        try:
            broken = await asyncio.to_thread(
                lambda d=device: check(d.rules, config_history.repo.show(node_name(d.nas.id), d.commit))
            )
            await _store(maker, device, broken, now)
            checked += 1
        except config_history.OxidizedNotRunning:
            break  # starting or stopped: the rest stays pending until the next pass
        except (config_history.VersionNotFound, DBAPIError) as exc:
            # The configuration is gone, or the NAS or a rule was deleted or
            # locked meanwhile.
            failed += 1
            logger.debug("Compliance: NAS %s not checked: %s", device.nas.id, type(exc).__name__)
    if failed:
        logger.warning("Compliance: %d NAS could not be checked; retrying on the next pass.", failed)
    async with maker() as db:
        devices = await load_devices(db, now)
        await _notify(db, devices, now)
        await _snapshot(db, devices, now)
        await db.commit()
    return checked


async def weekly_report(db: AsyncSession, weeks: int, now: datetime.datetime) -> list[dict]:
    """The last counts of each week (Monday, UTC), current week first."""
    monday = (now - datetime.timedelta(days=now.weekday())).date()
    starts = [monday - datetime.timedelta(weeks=n) for n in range(weeks)]
    last: dict[datetime.date, ComplianceDaily] = {}
    for row in (
        await db.execute(
            select(ComplianceDaily).where(ComplianceDaily.day >= starts[-1]).order_by(ComplianceDaily.day)
        )
    ).scalars():
        last[row.day - datetime.timedelta(days=row.day.weekday())] = row
    report = []
    for start in starts:
        row = last.get(start)
        total = row.compliant + row.drift + row.unknown if row else 0
        report.append(
            {
                "week_start": start,
                "compliant": row.compliant if row else 0,
                "drift": row.drift if row else 0,
                "unknown": row.unknown if row else 0,
                "percent": round(100 * row.compliant / total, 1) if row and total else None,
            }
        )
    return report


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


async def _run_worker() -> None:
    from app.db.session import SessionLocal  # type: ignore[attr-defined]

    while True:
        try:
            await evaluate(SessionLocal)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Compliance: pass failed: %s", type(exc).__name__)
        await asyncio.sleep(WORKER_INTERVAL_SECONDS)


def _register() -> None:
    from app.services.modules import register_worker

    register_worker("compliance", _run_worker)


_register()
