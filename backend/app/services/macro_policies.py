"""Access policies follow their RADIUS macro (#330).

A macro is only a name shared by rows of ``radgroupreply`` and
``radgroupcheck``: it exists while it has at least one attribute.
``access_policy_assignments.radius_group`` holds that name as text, so a
rename or a delete of the macro must carry its policies. A policy left behind
lets its user log in without the attributes, and a new macro with that name
would be inherited without assigning it. The callers commit.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.models import AccessPolicyAssignment, RadGroupCheck, RadGroupReply, RadUserGroup
from app.services.access_policies_service import to_out_schema
from app.services.audit import EventCode, log_audit

TABLE = "access_policy_assignments"
NAME_MAX = 64


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


@dataclass
class MacroUsage:
    policies: list[AccessPolicyAssignment]
    members: list[str]  # radusergroup

    @property
    def in_use(self) -> bool:
        return bool(self.policies or self.members)

    @property
    def users(self) -> list[dict]:
        """Affected users, with how many access policies each one loses."""
        count = Counter(p.username for p in self.policies)
        names = sorted(set(count) | set(self.members), key=str.lower)
        return [{"username": n, "policies": count[n]} for n in names]

    @property
    def token(self) -> str:
        """Changes when the affected policies or users change."""
        parts = sorted(f"{p.id}:{p.username}" for p in self.policies) + sorted(self.members)
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]

    def summary(self) -> str:
        return (
            f"{_plural(len(self.users), 'user', 'users')} "
            f"({_plural(len(self.policies), 'access policy', 'access policies')})"
        )


async def macro_exists(db: AsyncSession, name: str) -> bool:
    return await _attribute_count(db, name) > 0


async def _attribute_count(db: AsyncSession, name: str, lock: bool = False) -> int:
    total = 0
    for model in (RadGroupReply, RadGroupCheck):
        query = select(model.id).where(model.groupname == name)
        rows = await db.execute(query.with_for_update() if lock else query)
        total += len(rows.all())
    return total


async def macro_usage(db: AsyncSession, name: str, lock: bool = False) -> MacroUsage:
    """What depends on a macro. ``lock`` holds it until the caller commits."""
    query = (
        select(AccessPolicyAssignment)
        .options(
            selectinload(AccessPolicyAssignment.category),
            selectinload(AccessPolicyAssignment.segment),
        )
        .where(AccessPolicyAssignment.radius_group == name)
        .order_by(AccessPolicyAssignment.id)
    )
    policies = await db.execute(query.with_for_update() if lock else query)
    members = await db.execute(select(RadUserGroup.username).where(RadUserGroup.groupname == name))
    return MacroUsage(list(policies.scalars().all()), list(members.scalars().all()))


async def refuse_inherited_name(db: AsyncSession, name: str) -> None:
    """409 when a macro about to be created would be inherited by leftover policies."""
    if await macro_exists(db, name):
        return
    policies = (await macro_usage(db, name)).policies
    if policies:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{_plural(len(policies), 'access policy', 'access policies')} already "
                f"{'uses' if len(policies) == 1 else 'use'} the name '{name}' of a macro that no longer "
                "exists and would inherit this one. Reassign or delete them in Access Policies, "
                "or use another name."
            ),
        )


async def refuse_emptying(db: AsyncSession, name: str, removed: int = 1) -> None:
    """409 when removing ``removed`` attributes would make a macro in use disappear."""
    # Locked: two requests must not each delete one of the last two attributes.
    if await _attribute_count(db, name, lock=True) > removed:
        return
    usage = await macro_usage(db, name)
    if usage.in_use:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This is the last attribute of '{name}', which is used by {usage.summary()}. "
                "Add another attribute first, or delete the whole macro."
            ),
        )


async def move_macro_policies(db: AsyncSession, admin: str, old: str, new: str) -> int:
    policies = (await macro_usage(db, old, lock=True)).policies
    for policy in policies:
        policy.radius_group = new
        await log_audit(
            db, admin, "RENAME_MACRO", TABLE, policy.username,
            old_value={"id": policy.id, "radius_group": old},
            new_value={"id": policy.id, "radius_group": new},
            event_code=EventCode.ADMIN_002, commit=False,
        )
    return len(policies)


async def delete_macro_policies(db: AsyncSession, admin: str, usage: MacroUsage) -> int:
    for policy in usage.policies:
        await log_audit(
            db, admin, "DELETE_MACRO", TABLE, policy.username,
            old_value=to_out_schema(policy).model_dump(mode="json"),
            event_code=EventCode.ADMIN_002, commit=False,
        )
        await db.delete(policy)
    return len(usage.policies)
