"""
Compliance router (#273): rules per NAS category and the devices that break them.

Module ``compliance``: every route answers 404 while it is disabled. Admins
write; auditors only read.
"""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import AdminUser, ComplianceException, ComplianceRule, ComplianceViolation, Nas, NasCategory
from app.routers.device_access import ADMINS
from app.schemas.schemas import (
    ComplianceDeviceList,
    ComplianceDeviceOut,
    ComplianceExceptionIn,
    ComplianceExceptionOut,
    ComplianceReport,
    ComplianceRuleIn,
    ComplianceRuleOut,
    ComplianceViolationOut,
)
from app.services import compliance
from app.services.audit import log_audit
from app.services.config_history import nas_label
from app.services.modules import require_module
from app.services.update_orders import naive_utc

READERS = (*ADMINS, Role.AUDITOR)

router = APIRouter(
    prefix="/compliance",
    tags=["compliance"],
    dependencies=[require_module("compliance")],
)


def _rule_out(rule: ComplianceRule, category_name: str) -> ComplianceRuleOut:
    values = {name: getattr(rule, name) for name in ComplianceRuleOut.model_fields if name != "category_name"}
    return ComplianceRuleOut(**values, category_name=category_name)


async def _category_name(db: AsyncSession, category_id: int) -> str:
    name = await db.scalar(select(NasCategory.name).where(NasCategory.id == category_id))
    if name is None:
        raise HTTPException(status_code=422, detail="Unknown NAS category")
    return name


async def _audit(db: AsyncSession, user: AdminUser, action: str, rule: ComplianceRule, old=None, new=None) -> None:
    await log_audit(
        db,
        admin_user=user.username,
        action=action,
        table_affected="compliance_rules",
        target_user=rule.name,
        old_value=old,
        new_value=new,
        commit=False,
    )


@router.get("/rules", response_model=list[ComplianceRuleOut])
async def list_rules(
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Every rule, by category and name."""
    rows = await db.execute(
        select(ComplianceRule, NasCategory.name)
        .join(NasCategory, NasCategory.id == ComplianceRule.category_id)
        .order_by(NasCategory.name, ComplianceRule.name, ComplianceRule.id)
    )
    return [_rule_out(rule, name) for rule, name in rows]


@router.post("/rules", response_model=ComplianceRuleOut, status_code=201)
async def create_rule(
    body: ComplianceRuleIn,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Add a rule. Its devices are checked within a minute."""
    category = await _category_name(db, body.category_id)
    rule = ComplianceRule(**body.model_dump(), updated_by=current_user.username, updated_at=naive_utc())
    db.add(rule)
    await _audit(db, current_user, "compliance_rule_create", rule, new=body.model_dump())
    await db.commit()
    await db.refresh(rule)
    return _rule_out(rule, category)


@router.put("/rules/{rule_id}", response_model=ComplianceRuleOut)
async def update_rule(
    rule_id: int,
    body: ComplianceRuleIn,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Replace a rule. Its devices are checked again within a minute. When what
    it asks for changes, its exceptions end: they accepted something else."""
    rule = await db.get(ComplianceRule, rule_id, with_for_update=True)
    if rule is None:
        raise HTTPException(status_code=404, detail="Rule not found")
    category = await _category_name(db, body.category_id)
    new = body.model_dump()
    old = {key: getattr(rule, key) for key in new}
    for key, value in new.items():
        setattr(rule, key, value)
    rule.updated_by, rule.updated_at = current_user.username, naive_utc()
    if any(old[key] != new[key] for key in ("category_id", "model", "expect", "match", "text")):
        await db.execute(delete(ComplianceException).where(ComplianceException.rule_id == rule_id))
    await _audit(db, current_user, "compliance_rule_update", rule, old=old, new=new)
    await db.commit()
    await db.refresh(rule)
    return _rule_out(rule, category)


@router.delete("/rules/{rule_id}", status_code=204)
async def delete_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Delete a rule and what was found with it."""
    rule = await db.get(ComplianceRule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Rule not found")
    old = {key: getattr(rule, key) for key in ComplianceRuleIn.model_fields}
    await _audit(db, current_user, "compliance_rule_delete", rule, old=old)
    await db.delete(rule)
    await db.commit()


@router.get("/devices", response_model=ComplianceDeviceList)
async def list_devices(
    q: Optional[str] = Query(None, max_length=128),
    status: Optional[Literal["drift", "outdated", "no_data", "pending", "compliant"]] = None,
    category_id: Optional[int] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """The NAS with rules and the ones they break, the drifted first. ``q``
    searches the NAS, category, model and broken rules; ``counts`` follows
    ``q`` and ``category_id``, not ``status``."""
    items = []
    text = (q or "").strip().lower()
    for device in await compliance.load_devices(db, naive_utc()):
        if category_id is not None and device.nas.category_id != category_id:
            continue
        rules = {rule.id: rule for rule in device.rules}
        broken = [(rules[v.rule_id], v) for v in device.violations if v.rule_id in rules]
        shown = (device.nas.nasname, device.nas.shortname, device.category_name, device.model)
        if text and not any(text in (value or "").lower() for value in (*shown, *(r.name for r, _ in broken))):
            continue
        items.append(
            ComplianceDeviceOut(
                nas_id=device.nas.id,
                nasname=device.nas.nasname,
                shortname=device.nas.shortname,
                category_name=device.category_name,
                model=device.model,
                status=device.status,
                outdated=device.outdated,
                rule_count=len(device.rules),
                last_success_at=device.last_success_at,
                commit=device.commit,
                checked_at=device.result.checked_at if device.current else None,
                violations=[
                    ComplianceViolationOut(
                        rule_id=rule.id, name=rule.name, expect=rule.expect, match=rule.match,
                        text=rule.text, line=violation.line, since=violation.since,
                        exception=device.exceptions.get(rule.id),
                    )
                    for rule, violation in sorted(broken, key=lambda pair: (pair[0].name, pair[0].id))
                ],
            )
        )
    counts = dict.fromkeys(compliance.STATUSES, 0)
    for item in items:
        counts[item.status] += 1
    if status is not None:
        items = [item for item in items if item.status == status]
    items.sort(key=lambda item: compliance.STATUSES.index(item.status))
    return ComplianceDeviceList(items=items[skip : skip + limit], total=len(items), counts=counts)


async def _audit_exception(db: AsyncSession, user: AdminUser, action: str, nas: Nas, rule: ComplianceRule,
                           old: Optional[ComplianceException], new: Optional[dict] = None) -> None:
    await log_audit(
        db,
        admin_user=user.username,
        action=action,
        table_affected="compliance_exceptions",
        target_user=nas_label(nas),
        old_value={"rule": rule.name, "reason": old.reason, "expires_at": old.expires_at.isoformat()} if old else None,
        new_value={"rule": rule.name, **new} if new else None,
        commit=False,
    )


@router.put("/exceptions/{nas_id}/{rule_id}", response_model=ComplianceExceptionOut)
async def set_exception(
    nas_id: int,
    rule_id: int,
    body: ComplianceExceptionIn,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Accept that a device breaks a rule, until a date. Replaces the
    exception it had."""
    now = naive_utc()
    if body.expires_at <= now:
        raise HTTPException(status_code=422, detail="The exception must end in the future")
    # Locked: an edit of the rule ends its exceptions.
    rule = await db.get(ComplianceRule, rule_id, with_for_update=True)
    nas = await db.get(Nas, nas_id)
    if rule is None or nas is None or await db.get(ComplianceViolation, (nas_id, rule_id)) is None:
        raise HTTPException(status_code=404, detail="The device does not break this rule")
    row = await db.get(ComplianceException, (nas_id, rule_id))
    await _audit_exception(db, current_user, "compliance_exception_set", nas, rule, row, body.model_dump(mode="json"))
    if row is None:
        row = ComplianceException(nas_id=nas_id, rule_id=rule_id)
        db.add(row)
    row.reason, row.expires_at = body.reason, body.expires_at
    row.created_by, row.created_at = current_user.username, now
    await db.commit()
    await db.refresh(row)
    return ComplianceExceptionOut.model_validate(row)


@router.delete("/exceptions/{nas_id}/{rule_id}", status_code=204)
async def end_exception(
    nas_id: int,
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """End an exception before its date."""
    row = await db.get(ComplianceException, (nas_id, rule_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Exception not found")
    nas, rule = await db.get(Nas, nas_id), await db.get(ComplianceRule, rule_id)
    await _audit_exception(db, current_user, "compliance_exception_end", nas, rule, row)
    await db.delete(row)
    await db.commit()


@router.get("/report", response_model=ComplianceReport)
async def compliance_report(
    weeks: int = Query(12, ge=1, le=52),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*READERS),
):
    """Devices that comply at the end of each week, current week first."""
    return ComplianceReport(weeks=await compliance.weekly_report(db, weeks, naive_utc()))
