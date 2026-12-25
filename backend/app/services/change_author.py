"""
Who made a configuration change (#359, AI assistants #395).

The user is read from the change message of Cisco IOS / NX-OS and MikroTik.
Every other message reports no user. Authors are stored with each config commit
as compact JSON, so later account changes do not alter them.
"""

from __future__ import annotations

import json
import re
from typing import Iterable, Mapping, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import ConfigCommit, RadCheck
from app.services.account_marks import members
from app.services.device_access import AI_ASSISTANT_GROUP, service_accounts

AUTOMATIC = "automatic"
USER = "user"
LOCAL = "local"
AI = "ai"
UNKNOWN = "unknown"

_CISCO = re.compile(r"%(?:SYS-5-|VSHD-5-VSHD_SYSLOG_)CONFIG_I\b")
# The last " by <user>"; IOS and NX-OS add the line or address after it.
_CISCO_BY = re.compile(r".*\sby (?P<user>\S+)(?P<where> on \S+)?")
_MIKROTIK = re.compile(r"^system(?:,[a-z]+)* .*\b(?:added|changed|removed|moved) by (?P<user>\S+)$")
# What Cisco writes after "by" when nobody logged in: the line or the protocol.
_NO_USER = re.compile(r"console|snmp|(?:vty|tty)\d+")


def extract_user(program: Optional[str], message: str) -> Optional[str]:
    """The user a change message names, or None."""
    text = f"{program or ''} {message}".strip()
    if _CISCO.search(text):
        found = _CISCO_BY.match(text)
        if found is None or (found["where"] is None and _NO_USER.fullmatch(found["user"])):
            return None
        return found["user"]
    found = _MIKROTIK.match(text)
    # A colon is not part of a user name: never guess from such a value.
    if found is None or ":" in found["user"]:
        return None
    return found["user"]


async def authors_of(
    db: AsyncSession, changes: Mapping[str, Iterable[dict]]
) -> dict[str, list[dict]]:
    """The authors of each list of changes, in order of appearance and without
    duplicates. A list without changes has an unknown author."""
    accounts: Optional[set[str]] = None
    assistants: set[str] = set()
    known: dict[str, tuple[str, Optional[str]]] = {}

    async def author(user: Optional[str]) -> tuple[str, Optional[str]]:
        nonlocal accounts, assistants
        if user is None:
            return UNKNOWN, None
        if user.lower() not in known:
            if accounts is None:
                accounts = {name.lower() for name, _ in await service_accounts(db)}
                assistants = {name.lower() for name in await members(db, AI_ASSISTANT_GROUP)}
            # The database compares user names without case; SQLite needs lower().
            name = await db.scalar(
                select(RadCheck.username).where(func.lower(RadCheck.username) == user.lower()).limit(1)
            )
            if (name or user).lower() in accounts:
                known[user.lower()] = AUTOMATIC, None
            elif (name or user).lower() in assistants:
                known[user.lower()] = AI, name or user
            else:
                known[user.lower()] = (USER, name) if name else (LOCAL, None)
        return known[user.lower()]

    result = {}
    for key, entries in changes.items():
        found = [await author(c["user"]) for c in entries] or [(UNKNOWN, None)]
        result[key] = [{"type": type_, "name": name} for type_, name in dict.fromkeys(found)]
    return result


def dump(authors: list[dict]) -> str:
    return json.dumps(authors, separators=(",", ":"))


def has_type(type_: str):
    """SQL condition: a config commit with an author of this type."""
    # Quotes inside a user name are escaped, so only a type can match.
    return ConfigCommit.authors.contains(f'"type":"{type_}"')


async def version_authors(
    db: AsyncSession, nas_id: int, changes: Mapping[str, list[dict]]
) -> dict[str, list[dict]]:
    """Authors of each version of a NAS: the stored ones when the version has a
    config commit that holds them, otherwise classified now."""
    rows = await db.execute(
        select(ConfigCommit.commit, ConfigCommit.authors).where(
            ConfigCommit.nas_id == nas_id,
            ConfigCommit.commit.in_(changes),
            ConfigCommit.authors.is_not(None),
        )
    )
    stored = {commit: json.loads(authors) for commit, authors in rows}
    return stored | await authors_of(db, {oid: c for oid, c in changes.items() if oid not in stored})
