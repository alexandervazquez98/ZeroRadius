"""Access policies follow their RADIUS user (#326).

``access_policy_assignments`` names the user as text, so a rename or a delete
of the user must carry its policies. The callers commit.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.models import AccessPolicyAssignment, RadCheck
from app.schemas.schemas import is_password_attribute
from app.services.access_policies_service import to_out_schema
from app.services.audit import EventCode, log_audit

TABLE = "access_policy_assignments"


class NameTaken(Exception):
    """The new name belongs to another user or already has policies."""


async def _policies(db: AsyncSession, username: str) -> list[AccessPolicyAssignment]:
    rows = await db.execute(
        select(AccessPolicyAssignment)
        .options(
            selectinload(AccessPolicyAssignment.category),
            selectinload(AccessPolicyAssignment.segment),
        )
        .where(AccessPolicyAssignment.username == username)
        .order_by(AccessPolicyAssignment.id)
    )
    return list(rows.scalars().all())


async def _other_attributes(db: AsyncSession, username: str, row_id: int) -> list[str]:
    rows = await db.execute(
        select(RadCheck.attribute).where(RadCheck.username == username, RadCheck.id != row_id)
    )
    return list(rows.scalars().all())


async def leaves_name(db: AsyncSession, row: RadCheck) -> bool:
    """Whether renaming ``row`` renames the user: nothing keeps logging in with the old name."""
    rest = await _other_attributes(db, row.username, row.id)
    return not (any(map(is_password_attribute, rest)) or (rest and not is_password_attribute(row.attribute)))


async def move_policies(db: AsyncSession, admin: str, row: RadCheck, new_name: str) -> int:
    """Move the policies of ``row``'s user to ``new_name``; call it before renaming the row.

    They stay when the user keeps logging in with the old name, that is, when
    only an extra attribute is renamed. Raises NameTaken rather than give them
    to another user.
    """
    old_name = row.username
    if not await leaves_name(db, row):
        return 0
    policies = await _policies(db, old_name)
    if not policies:
        return 0
    # MariaDB compares names without case: "Ana" -> "ana" is the same user.
    if old_name.lower() != new_name.lower() and (
        await _other_attributes(db, new_name, row.id) or await _policies(db, new_name)
    ):
        raise NameTaken(
            f"'{new_name}' already exists as a RADIUS user or has access policies, "
            f"so the policies of '{old_name}' cannot be moved to it"
        )
    for policy in policies:
        policy.username = new_name
        await log_audit(
            db, admin, "RENAME_USER", TABLE, new_name,
            old_value={"id": policy.id, "username": old_name},
            new_value={"id": policy.id, "username": new_name},
            event_code=EventCode.ADMIN_002, commit=False,
        )
    return len(policies)


async def delete_policies_without_user(db: AsyncSession, admin: str, username: str) -> int:
    """Delete the policies of a name with no radcheck rows left.

    Otherwise whoever creates a user with that name later would inherit them.
    """
    await db.flush()
    if (await db.execute(select(RadCheck.id).where(RadCheck.username == username).limit(1))).first():
        return 0
    policies = await _policies(db, username)
    for policy in policies:
        await log_audit(
            db, admin, "DELETE_USER", TABLE, username,
            old_value=to_out_schema(policy).model_dump(mode="json"),
            event_code=EventCode.ADMIN_002, commit=False,
        )
        await db.delete(policy)
    return len(policies)
