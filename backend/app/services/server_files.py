"""
Encrypted copy of the server files (#335): recovery key and state.

scripts/backup/zr-backup.sh packs what a database backup does not hold (.env,
certificates, configuration history), encrypts it with the certificate stored
here and saves it in server_file_copies. The recovery key is the private half:
create_key returns it once and nothing keeps it. scripts/backup/restore-files.sh
rebuilds the private key from it.
"""

import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import ServerFileCopy, ServerFileKey
from app.services.backup_status import (
    DEFAULT_MAX_AGE_HOURS,
    DEFAULT_STATE_DIR,
    BackupRun,
    _positive_int,
    _read,
    _Unreadable,
    parse_time,
)

KEY_PREFIX = "ZRK1"
# A new key is copied within one BACKUP_BINLOG_INTERVAL (5 minutes by default).
FIRST_COPY_GRACE = timedelta(hours=1)


@dataclass
class ServerFilesStatus:
    alert: bool
    reasons: list[str] = field(default_factory=list)
    key: Optional[ServerFileKey] = None
    # Newest copy made with the key in use.
    last_copy: Optional[ServerFileCopy] = None
    last_check: Optional[str] = None


def generate_key() -> tuple[str, str, str]:
    """(recovery key, certificate, fingerprint). Only the last two are stored."""
    private = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ZeroRadius recovery key")])
    start = datetime.now(timezone.utc) - timedelta(days=1)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + timedelta(days=36500))
        .sign(private, hashes.SHA256())
    )
    secret = private.private_numbers().private_value.to_bytes(32, "big").hex()
    groups = [secret[i:i + 8] for i in range(0, len(secret), 8)]
    return (
        "-".join([KEY_PREFIX, *groups]),
        base64.b64encode(certificate.public_bytes(serialization.Encoding.DER)).decode(),
        certificate.fingerprint(hashes.SHA256()).hex()[:8],
    )


def _naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


async def current_key(db: AsyncSession) -> Optional[ServerFileKey]:
    return await db.scalar(select(ServerFileKey).order_by(ServerFileKey.id.desc()).limit(1))


async def get_status(
    db: AsyncSession, state_dir: Path = Path(DEFAULT_STATE_DIR), now: Optional[datetime] = None
) -> ServerFilesStatus:
    now = _naive(now or datetime.now(timezone.utc))
    key = await current_key(db)
    if key is None:
        return ServerFilesStatus(alert=True, reasons=["no recovery key: the server files are not copied"])
    copy = await db.scalar(
        select(ServerFileCopy)
        .where(ServerFileCopy.key_id == key.id)
        .order_by(ServerFileCopy.id.desc())
        .limit(1)
    )
    run: Optional[BackupRun] = None
    reasons: list[str] = []
    try:
        run = _read(Path(state_dir) / "files.json")
    except _Unreadable:
        reasons.append("the state of the last copy cannot be read")
    settled = now - _naive(key.created_at) > FIRST_COPY_GRACE
    if run is not None and not run.ok:
        reasons.append(f"the last copy failed: {run.error or 'unknown error'}")
    if copy is None:
        if settled:
            reasons.append("no copy with the recovery key in use")
    elif settled and not reasons:
        # A run without changes stores nothing: its time is in the state file.
        checked = parse_time(run.last_success) if run else None
        max_hours = _positive_int("BACKUP_MAX_AGE_HOURS", DEFAULT_MAX_AGE_HOURS)
        if checked is None or now - _naive(checked) > timedelta(hours=max_hours):
            reasons.append(f"not checked for changes for more than {max_hours} h")
    return ServerFilesStatus(
        alert=bool(reasons),
        reasons=reasons,
        key=key,
        last_copy=copy,
        last_check=run.last_success if run else None,
    )
