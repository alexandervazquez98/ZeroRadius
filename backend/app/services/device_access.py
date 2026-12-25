"""
Device access (#265): management data of each NAS and its login credentials.

Credentials are decrypted only here, by ``reveal_credentials``, which every
service (Oxidized backups, rotation) must use: each read is audited.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import CredentialProfile, Nas, NasManagement, RadCheck, RadUserGroup
from app.schemas.schemas import is_password_attribute
from app.services.audit import log_audit
from app.services.vault import get_vault

DEFAULT_PORTS = {"ssh": 22, "telnet": 23, "https": 443}
SOURCE_RADIUS = "radius"
# Only RADIUS users in this group can be used by a credential profile (#303).
# Must match frontend/src/constants/serviceAccounts.js.
SERVICE_ACCOUNT_GROUP = "zr-service-accounts"
# RADIUS users in this group are shown apart from people (#395). It carries no
# attribute and never changes a login. Must match
# frontend/src/constants/aiAssistants.js.
AI_ASSISTANT_GROUP = "zr-ai-assistants"
# Groups are read in priority order and a group without Fall-Through stops the
# rest: the largest value keeps this one behind every group that grants access.
AI_ASSISTANT_PRIORITY = 2147483647


class NoCredentials(LookupError):
    """The NAS has no management data or no credential profile."""


class CredentialsUnavailable(NoCredentials):
    """The RADIUS user of a profile cannot be used. The message has no username."""


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str
    enable_secret: Optional[str]

    def __repr__(self) -> str:  # never print secrets in logs or tracebacks
        return f"Credentials(username={self.username!r}, password=***, enable_secret=***)"


def host_of(nasname: str) -> Optional[str]:
    """The single address a nasname names, or None for a subnet."""
    try:
        net = ipaddress.ip_network(nasname.strip(), strict=False)
    except ValueError:
        return None
    if net.num_addresses == 1:
        return str(net.network_address)
    return None


def effective_mgmt_ip(nas: Nas, mgmt: Optional[NasManagement]) -> Optional[str]:
    if mgmt is not None and mgmt.mgmt_ip:
        return mgmt.mgmt_ip
    return host_of(nas.nasname)


def effective_port(mgmt: Optional[NasManagement]) -> Optional[int]:
    if mgmt is None:
        return None
    return mgmt.port or DEFAULT_PORTS.get(mgmt.protocol)


async def _radius_passwords(db: AsyncSession, username: str) -> list[tuple[str, str]]:
    # Columns, not entities: a long session must never reuse an old password.
    rows = await db.execute(
        select(RadCheck.attribute, RadCheck.value).where(RadCheck.username == username)
    )
    return [(attribute, value) for attribute, value in rows.all() if is_password_attribute(attribute)]


async def radius_password(db: AsyncSession, username: str) -> str:
    """Current password of a RADIUS service account, or CredentialsUnavailable."""
    member = await db.execute(
        select(RadUserGroup.groupname).where(
            RadUserGroup.username == username, RadUserGroup.groupname == SERVICE_ACCOUNT_GROUP
        )
    )
    if member.first() is None:
        raise CredentialsUnavailable(f"The RADIUS user is not in the group {SERVICE_ACCOUNT_GROUP}")
    passwords = await _radius_passwords(db, username)
    if len(passwords) > 1:
        raise CredentialsUnavailable("The RADIUS user has more than one password")
    if not passwords or not passwords[0][1]:
        raise CredentialsUnavailable("The RADIUS user does not exist or has no password")
    attribute, value = passwords[0]
    if attribute.casefold() != "cleartext-password":
        raise CredentialsUnavailable(
            f"The RADIUS user's password is stored as {attribute}; only Cleartext-Password can be used"
        )
    return value


async def service_accounts(db: AsyncSession) -> list[tuple[str, Optional[str]]]:
    """RADIUS users a profile may point at, each with what stops its use, or None."""
    names = await db.execute(
        select(RadUserGroup.username)
        .where(RadUserGroup.groupname == SERVICE_ACCOUNT_GROUP)
        .distinct()
        .order_by(RadUserGroup.username)
    )
    accounts: list[tuple[str, Optional[str]]] = []
    for username in names.scalars().all():
        try:
            await radius_password(db, username)
            accounts.append((username, None))
        except CredentialsUnavailable as exc:
            accounts.append((username, str(exc)))
    return accounts


async def resolve_credentials(db: AsyncSession, profile: CredentialProfile) -> Credentials:
    """Credentials of a profile, whatever its source. The caller audits the read."""
    vault = get_vault()
    username = vault.decrypt(profile.username_enc)
    return Credentials(
        username=username,
        password=(
            await radius_password(db, username)
            if profile.source == SOURCE_RADIUS
            else vault.decrypt(profile.password_enc)
        ),
        enable_secret=(
            vault.decrypt(profile.enable_secret_enc) if profile.enable_secret_enc else None
        ),
    )


async def credentials_problem(db: AsyncSession, nas_id: int) -> Optional[str]:
    """Why the RADIUS user of a NAS's profile cannot be used now, or None."""
    mgmt = await db.get(NasManagement, nas_id)
    if mgmt is None or mgmt.credential_profile_id is None:
        return None
    profile = await db.get(CredentialProfile, mgmt.credential_profile_id)
    if profile is None or profile.source != SOURCE_RADIUS:
        return None
    try:
        await resolve_credentials(db, profile)
    except CredentialsUnavailable as exc:
        return str(exc)
    return None


async def drop_orphan_marks(db: AsyncSession, username: str) -> list[str]:
    """Take a name without passwords out of the service accounts and AI assistants.

    Otherwise whoever creates a user with that name later would inherit them.
    Returns the groups it left. The caller commits.
    """
    await db.flush()
    if await _radius_passwords(db, username):
        return []
    dropped = []
    for group in (SERVICE_ACCOUNT_GROUP, AI_ASSISTANT_GROUP):
        result = await db.execute(
            delete(RadUserGroup).where(RadUserGroup.username == username, RadUserGroup.groupname == group)
        )
        if result.rowcount:
            dropped.append(group)
    return dropped


async def reveal_credentials(
    db: AsyncSession, nas_id: int, *, actor: str, purpose: str
) -> Credentials:
    """Decrypt the credentials of one NAS for a service, and audit the read."""
    mgmt = await db.get(NasManagement, nas_id)
    if mgmt is None or mgmt.credential_profile_id is None:
        raise NoCredentials(f"NAS {nas_id} has no credential profile")
    profile = await db.get(CredentialProfile, mgmt.credential_profile_id)
    if profile is None:  # deleted meanwhile
        raise NoCredentials(f"NAS {nas_id} has no credential profile")
    nas = await db.get(Nas, nas_id)
    creds = await resolve_credentials(db, profile)
    await log_audit(
        db,
        admin_user=actor,
        action="credential_read",
        table_affected="credential_profiles",
        target_user=nas.nasname if nas else str(nas_id),
        new_value={"profile": profile.name, "purpose": purpose},
    )
    return creds


async def redact_credentials(db: AsyncSession, nas_id: int, text: str) -> str:
    """Remove the NAS's own credentials from ``text`` (e.g. an Oxidized error).

    The decrypted values never leave this function, so the read is not
    audited: nothing is revealed.
    """
    mgmt = await db.get(NasManagement, nas_id)
    profile = (
        await db.get(CredentialProfile, mgmt.credential_profile_id)
        if mgmt is not None and mgmt.credential_profile_id is not None
        else None
    )
    if profile is None:
        return text
    vault = get_vault()
    secrets = []
    for enc in (profile.password_enc, profile.enable_secret_enc, profile.username_enc):
        if not enc:
            continue
        try:
            secrets.append(vault.decrypt(enc))
        except Exception:
            continue
    if profile.source == SOURCE_RADIUS and secrets:
        # Even if the user can no longer be used: the service may still hold it.
        secrets = [value for _, value in await _radius_passwords(db, secrets[-1])] + secrets
    for secret in secrets:
        if len(secret) >= 3:
            text = text.replace(secret, "***")
    return text
