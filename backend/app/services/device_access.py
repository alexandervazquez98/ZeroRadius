"""
Device access (#265): management data of each NAS and its login credentials.

Credentials are decrypted only here, by ``reveal_credentials``, which every
service (Oxidized backups, rotation) must use: each read is audited.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import CredentialProfile, Nas, NasManagement
from app.services.audit import log_audit
from app.services.vault import get_vault

DEFAULT_PORTS = {"ssh": 22, "telnet": 23}


class NoCredentials(LookupError):
    """The NAS has no management data or no credential profile."""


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
    vault = get_vault()
    creds = Credentials(
        username=vault.decrypt(profile.username_enc),
        password=vault.decrypt(profile.password_enc),
        enable_secret=(
            vault.decrypt(profile.enable_secret_enc) if profile.enable_secret_enc else None
        ),
    )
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
    for enc in (profile.password_enc, profile.enable_secret_enc, profile.username_enc):
        if not enc:
            continue
        try:
            secret = vault.decrypt(enc)
        except Exception:
            continue
        if len(secret) >= 3:
            text = text.replace(secret, "***")
    return text
