"""Marks of RADIUS users kept as reserved groups: service account and AI assistant (#395).

A user holds one of them at most. User names and group names are compared as
the database does for RADIUS, without case.
"""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import RadUserGroup
from app.services.audit import log_audit
from app.services.device_access import AI_ASSISTANT_GROUP, AI_ASSISTANT_PRIORITY, SERVICE_ACCOUNT_GROUP

_MARKS = {SERVICE_ACCOUNT_GROUP: "a service account", AI_ASSISTANT_GROUP: "an AI assistant"}
_OTHER = {SERVICE_ACCOUNT_GROUP: AI_ASSISTANT_GROUP, AI_ASSISTANT_GROUP: SERVICE_ACCOUNT_GROUP}


def reserved_group(name: str) -> Optional[str]:
    """The reserved group a name stands for, or None."""
    # The database ignores case and trailing spaces.
    folded = name.rstrip().lower()
    return folded if folded in _MARKS else None


async def members(db: AsyncSession, group: str) -> list[str]:
    rows = await db.execute(select(RadUserGroup.username).where(RadUserGroup.groupname == group))
    return list(rows.scalars().all())


async def _has_mark(db: AsyncSession, username: str, group: str) -> bool:
    row = await db.execute(
        select(RadUserGroup.username)
        .where(func.lower(RadUserGroup.username) == username.lower(), RadUserGroup.groupname == group)
        .limit(1)
    )
    return row.first() is not None


async def refuse_second_mark(db: AsyncSession, username: str, group: str) -> None:
    """409 when ``username`` already holds the other mark than ``group``."""
    other = _OTHER[group]
    if await _has_mark(db, username, other):
        raise HTTPException(
            status_code=409,
            detail=f"'{username}' is {_MARKS[other]}: remove that mark first. "
            "A user cannot be a service account and an AI assistant.",
        )


def refuse_ai_group(name: str) -> None:
    """422 when the AI assistants group is used for something that grants access."""
    if reserved_group(name) == AI_ASSISTANT_GROUP:
        raise HTTPException(
            status_code=422,
            detail=f"The name {AI_ASSISTANT_GROUP} is reserved: it only marks AI assistants and gives no access",
        )


async def move_ai_mark(db: AsyncSession, admin: str, old: str, new: str) -> None:
    """Carry the AI mark of a renamed user. The caller commits."""
    # The database finds "Ana" for "ana": nothing to move.
    if old.lower() == new.lower() or not await _has_mark(db, old, AI_ASSISTANT_GROUP):
        return
    await refuse_second_mark(db, new, AI_ASSISTANT_GROUP)
    if not await _has_mark(db, new, AI_ASSISTANT_GROUP):
        db.add(RadUserGroup(username=new, groupname=AI_ASSISTANT_GROUP, priority=AI_ASSISTANT_PRIORITY))
    await db.execute(
        delete(RadUserGroup).where(
            func.lower(RadUserGroup.username) == old.lower(), RadUserGroup.groupname == AI_ASSISTANT_GROUP
        )
    )
    await log_audit(
        db, admin, "RENAME_USER", "radusergroup", new,
        old_value={"group": AI_ASSISTANT_GROUP, "username": old},
        new_value={"group": AI_ASSISTANT_GROUP, "username": new},
        commit=False,
    )
