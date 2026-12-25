import datetime
import hashlib
import ipaddress
import re
from sqlalchemy import (
    Column,
    Integer,
    BigInteger,
    LargeBinary,
    Boolean,
    String,
    Date,
    DateTime,
    Text,
    TIMESTAMP,
    JSON,
    UniqueConstraint,
    Index,
    ForeignKey,
    Enum,
    text,
    event,
)
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME, MEDIUMBLOB, MEDIUMTEXT, VARCHAR as MYSQLVARCHAR
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates
from sqlalchemy.sql import func
from sqlalchemy.schema import FetchedValue
from typing import Optional
from app.db.session import Base
import datetime
import secrets


_MAC_ACCEPTED_FORMATS = (
    re.compile(r"^[0-9a-fA-F]{12}$"),
    re.compile(r"^(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$"),
    re.compile(r"^(?:[0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2}$"),
    re.compile(r"^(?:[0-9a-fA-F]{4}\.){2}[0-9a-fA-F]{4}$"),
)


def _normalize_mac(value: str) -> str:
    """Validate exact supported MAC formats, then normalize to 12 lowercase hex."""
    if not any(pattern.fullmatch(value) for pattern in _MAC_ACCEPTED_FORMATS):
        raise ValueError("invalid MAC address format (must be 12 hex chars)")
    return re.sub(r"[:.\-]", "", value).lower()


def _generate_secret() -> str:
    """Generate a random 48-character secret for NAS devices."""
    return secrets.token_urlsafe(36)


class RadCheck(Base):
    __tablename__ = "radcheck"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", index=True
    )
    attribute: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    op: Mapped[str] = mapped_column(String(2), nullable=False, default="==")
    value: Mapped[str] = mapped_column(String(253), nullable=False, default="")


class RadReply(Base):
    __tablename__ = "radreply"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", index=True
    )
    attribute: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    op: Mapped[str] = mapped_column(String(2), nullable=False, default="=")
    value: Mapped[str] = mapped_column(String(253), nullable=False, default="")


class RadUserGroup(Base):
    __tablename__ = "radusergroup"
    username: Mapped[str] = mapped_column(
        String(64), primary_key=True, nullable=False, default=""
    )
    groupname: Mapped[str] = mapped_column(
        String(64), primary_key=True, nullable=False, default=""
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class RadGroupCheck(Base):
    __tablename__ = "radgroupcheck"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    groupname: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", index=True
    )
    attribute: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    op: Mapped[str] = mapped_column(String(2), nullable=False, default="==")
    value: Mapped[str] = mapped_column(String(253), nullable=False, default="")


class RadGroupReply(Base):
    __tablename__ = "radgroupreply"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    groupname: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", index=True
    )
    attribute: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    op: Mapped[str] = mapped_column(String(2), nullable=False, default="=")
    value: Mapped[str] = mapped_column(String(253), nullable=False, default="")


class Nas(Base):
    __tablename__ = "nas"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    nasname: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    shortname: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    type: Mapped[Optional[str]] = mapped_column(
        String(30), default="other", nullable=True
    )
    ports: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    secret: Mapped[str] = mapped_column(String(60), nullable=False, default="secret")
    server: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    community: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(
        String(200), default="RADIUS Client", nullable=True
    )
    # nas-categories feature: structured device classification
    category_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("nas_categories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    category: Mapped[Optional["NasCategory"]] = relationship(
        "NasCategory", back_populates="nases"
    )


class RadAcct(Base):
    __tablename__ = "radacct"
    radacctid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    acctsessionid: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", index=True
    )
    acctuniqueid: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, default=""
    )
    username: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", index=True
    )
    groupname: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    realm: Mapped[Optional[str]] = mapped_column(String(64), default="", nullable=True)
    nasipaddress: Mapped[str] = mapped_column(
        String(15), nullable=False, default="", index=True
    )
    nasportid: Mapped[Optional[str]] = mapped_column(String(15), nullable=True)
    nasporttype: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    acctstarttime: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime, index=True, nullable=True
    )
    acctupdatetime: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime, nullable=True
    )
    acctstoptime: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime, index=True, nullable=True
    )
    acctinterval: Mapped[Optional[int]] = mapped_column(
        Integer, index=True, nullable=True
    )
    acctsessiontime: Mapped[Optional[int]] = mapped_column(
        Integer, index=True, nullable=True
    )
    acctauthentic: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    connectinfo_start: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    connectinfo_stop: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    acctinputoctets: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    acctoutputoctets: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    calledstationid: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    callingstationid: Mapped[str] = mapped_column(
        String(50), nullable=False, default=""
    )

    @validates("callingstationid")
    def validate_callingstationid(self, key, value):
        if value is None:
            return value
        return _normalize_mac(value)

    acctterminatecause: Mapped[str] = mapped_column(
        String(32), nullable=False, default=""
    )
    servicetype: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    framedprotocol: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    framedipaddress: Mapped[str] = mapped_column(
        String(15), nullable=False, default="", index=True
    )
    # T08 — extended accounting fields (ISO 27001 A.8.15)
    nasidentifier: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    privilege_level: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    vendor_reply_attrs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # FreeRADIUS node (NODE_NAME) that wrote the row (HA node identity)
    node_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class RadPostAuth(Base):
    __tablename__ = "radpostauth"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    pass_: Mapped[str] = mapped_column(
        "pass", String(64), nullable=False, default=""
    )  # 'pass' is reserved keyword
    reply: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    authdate: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), server_default=func.now(), nullable=False
    )
    # T07 — enhanced traceability fields (ISO 27001 A.8.15, A.5.33)
    nas_ip_address: Mapped[str] = mapped_column(String(15), nullable=False, default="")
    nas_identifier: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    nas_port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    calling_station_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # FreeRADIUS node (NODE_NAME) that logged the attempt; not in CRITICAL_FIELDS_AUTH,
    # so existing integrity hashes stay valid.
    node_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    @validates("calling_station_id")
    def validate_calling_station_id(self, key, value):
        if value is None:
            return value
        return _normalize_mac(value)

    called_station_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    reply_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    event_source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="radius"
    )
    integrity_hash: Mapped[Optional[str]] = mapped_column(String(71), nullable=True)


class AppAuditLog(Base):
    __tablename__ = "app_audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_user: Mapped[str] = mapped_column(String(255), nullable=False)
    target_user: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    table_affected: Mapped[str] = mapped_column(String(50), nullable=False)
    old_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    new_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    timestamp: Mapped[Optional[datetime.datetime]] = mapped_column(
        TIMESTAMP, server_default=func.now(), nullable=True
    )


class AdminUser(Base):
    __tablename__ = "admin_users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(
        String(50), unique=True, index=True, nullable=False
    )
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    force_password_change: Mapped[int] = mapped_column(
        Integer, default=1
    )  # 1=True, 0=False
    # T03 — role column for RBAC (ISO 27001 A.5.15, A.5.18)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="admin")


# T04 — LoginAttempt model for account lockout (ISO 27001 A.5.17)
class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    attempted_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=True
    )
    success: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (Index("idx_username_time", "username", "attempted_at"),)


class PasswordSetupLink(Base):
    """One-time self-service password setup link (#101 part C).

    Only the SHA-256 of the token is stored; the URL is shown once to the
    admin who generated it. A link is valid while used_at and revoked_at are
    NULL and expires_at is in the future.
    """

    __tablename__ = "password_setup_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # radcheck row whose password the link sets (no FK: radcheck is the
    # FreeRADIUS schema; links are deleted with the row by the API).
    radcheck_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    password_type: Mapped[str] = mapped_column(String(64), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=True
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=False), nullable=False
    )
    used_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    revoked_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )


# T05 — RadiusReplyAudit model (ISO 27001 A.5.15, A.8.2, A.5.18)
class RadiusReplyAudit(Base):
    __tablename__ = "radius_reply_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    nas_ip: Mapped[Optional[str]] = mapped_column(String(15), nullable=True)
    nas_identifier: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    radius_group: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reply_attributes: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    privilege_level: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    event_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=True
    )
    admin_user: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    old_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    new_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    record_hash: Mapped[Optional[str]] = mapped_column(String(71), nullable=True)


# T06 — UserNasPrivilegeMap model (ISO 27001 A.5.15, A.8.2)
class AccessPolicyAssignment(Base):
    __tablename__ = "access_policy_assignments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    # T26 — target_key for absolute uniqueness (sha256 hash)
    target_key: Mapped[str] = mapped_column(String(128), nullable=False)
    # nas-categories: nas_ip is nullable when using category-based targeting
    nas_ip: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    calling_station_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    nas_category_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey(
            "nas_categories.id",
            ondelete="SET NULL",
            name="fk_unpm_category",
        ),
        nullable=True,
    )
    category: Mapped[Optional["NasCategory"]] = relationship(
        "NasCategory", foreign_keys=[nas_category_id]
    )
    # network-segments-v1: targeting by network segment and IP ranges
    segment_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey(
            "network_segments.id",
            ondelete="RESTRICT",
            name="fk_unpm_segment",
        ),
        nullable=True,
    )
    segment: Mapped[Optional["NetworkSegment"]] = relationship(
        "NetworkSegment", foreign_keys=[segment_id]
    )
    # CIR-based targeting: circuit_id assignment for CIR resolution flow
    cir_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("circuits.id", ondelete="RESTRICT"),
        nullable=True,
    )
    cir: Mapped[Optional["Circuit"]] = relationship(
        "Circuit", foreign_keys=[cir_id]
    )
    segment_target_key: Mapped[str] = mapped_column(
        String(128), nullable=False, default=""
    )
    target_start_ip: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    target_end_ip: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    nas_identifier: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    nas_vendor: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    radius_group: Mapped[str] = mapped_column(String(64), nullable=False)
    privilege_level: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    justification: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    review_date: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), nullable=True
    )
    is_active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=True
    )
    updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False),
        server_default=text("CURRENT_TIMESTAMP(6)"),
        server_onupdate=FetchedValue(),
        nullable=True,
    )

    __table_args__ = (
        UniqueConstraint("target_key", name="uq_unpm_target_key"),
    )

    @validates("calling_station_id")
    def validate_calling_station_id(self, key, value):
        if value is None:
            return value
        return _normalize_mac(value)

    def compute_target_key(self) -> str:
        """Deterministic sha256 hash for absolute uniqueness.
        Uses length-prefixed components to prevent delimiter injection attacks.
        Distinguishes None from empty values.
        """

        def safe(val):
            if val is None:
                return "4:None"
            s = str(val)
            return f"{len(s)}:{s}"

        components = [
            safe(self.username),
            safe(self.nas_ip),
            safe(self.calling_station_id),
            safe(self.nas_category_id),
            safe(self.segment_id),
            safe(self.cir_id),
            safe(self.target_start_ip),
            safe(self.target_end_ip),
        ]
        raw = "|".join(components)
        return hashlib.sha256(raw.encode()).hexdigest()


@event.listens_for(AccessPolicyAssignment, "before_insert")
def set_target_key_on_insert(mapper, connection, target: AccessPolicyAssignment):
    target.target_key = target.compute_target_key()


@event.listens_for(AccessPolicyAssignment, "before_update")
def set_target_key_on_update(mapper, connection, target: AccessPolicyAssignment):
    target.target_key = target.compute_target_key()


def _build_segment_target_key(
    segment_id: Optional[int],
    target_start_ip: Optional[str],
    target_end_ip: Optional[str],
) -> str:
    """Build logical key for segment rules. Matches compute_target_key logic."""

    def safe(val):
        if val is None:
            return "4:None"
        s = str(val)
        return f"{len(s)}:{s}"

    if segment_id is None:
        return ""

    if not target_start_ip and not target_end_ip:
        return "__base__"

    return f"{safe(target_start_ip)}|{safe(target_end_ip)}"


@event.listens_for(AccessPolicyAssignment, "before_insert")
@event.listens_for(AccessPolicyAssignment, "before_update")
def _sync_segment_target_key(mapper, connection, target):
    target.segment_target_key = _build_segment_target_key(
        target.segment_id,
        target.target_start_ip,
        target.target_end_ip,
    )


# --- Access Policies Domain Models ---


class NetworkSegment(Base):
    """Network Segments for access policy targeting."""

    __tablename__ = "network_segments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False, index=True
    )
    cidr: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=True
    )
    updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False),
        server_default=text("CURRENT_TIMESTAMP(6)"),
        server_onupdate=FetchedValue(),
        nullable=True,
    )


# nas-categories feature: structured NAS device classification
class NasCategory(Base):
    """Structured category for NAS devices (AP, SM, Camera, Switch, etc.).

    criticality:
        - critical:    Only privileged roles may access. Extra policy enforcement.
        - standard:    Normal network devices.
        - restricted:  Limited-access devices (read-only or no user access by default).
    """

    __tablename__ = "nas_categories"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    description: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    criticality: Mapped[str] = mapped_column(
        String(20), nullable=False, default="standard"
    )
    vendor: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=True
    )

    nases: Mapped[list["Nas"]] = relationship("Nas", back_populates="category")
    devices: Mapped[list["DeviceRegistry"]] = relationship("DeviceRegistry", back_populates="category")


class Circuit(Base):
    """Circuit Identifier Records for CIR-based access resolution."""

    __tablename__ = "circuits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False, index=True
    )
    circuit_id: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    carrier: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False, default="ethernet")
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=True
    )
    updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False),
        server_default=text("CURRENT_TIMESTAMP(6)"),
        server_onupdate=FetchedValue(),
        nullable=True,
    )

    assignments: Mapped[list["AccessPolicyAssignment"]] = relationship(
        "AccessPolicyAssignment", back_populates="cir"
    )


class DeviceRegistry(Base):
    """Known endpoint devices (SMs, CPEs) identified by MAC address.
    Assigned to a NAS category so RADIUS can resolve device-level policies
    without registering individual MACs in access_policy_assignments.
    """

    __tablename__ = "device_registry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mac: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    category_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("nas_categories.id", ondelete="SET NULL", name="fk_device_category"),
        nullable=True,
    )
    category: Mapped[Optional["NasCategory"]] = relationship("NasCategory", back_populates="devices")
    nas_ip: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    is_active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=True
    )
    updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime(timezone=False),
        server_default=text("CURRENT_TIMESTAMP(6)"),
        server_onupdate=FetchedValue(),
        nullable=True,
    )

    @validates("mac")
    def normalize_mac(self, key, value):
        if value is None:
            return value
        return _normalize_mac(value)


# syslog-compliance: Phase 2 - SyslogEvent model with hash chain for integrity
class SyslogEvent(Base):
    __tablename__ = "syslog_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    received_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), server_default=func.now(), nullable=False
    )
    device_ip: Mapped[str] = mapped_column(String(45), nullable=False)
    facility: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    severity: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    program: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    previous_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Each index serves one query that otherwise scans the whole table (#136):
    # list keyset pagination, nas-status MAX per device, hash-chain backlog.
    __table_args__ = (
        Index("idx_syslog_received_id", "received_at", "id"),
        Index("idx_syslog_device_received", "device_ip", "received_at"),
        Index("idx_syslog_hash_pending", "hash", mysql_length={"hash": 1}),
    )


# HA node heartbeat (#158): one row per node, written by the primary's
# heartbeat replay (radius/), read by GET /nodes.
class NodeHeartbeat(Base):
    __tablename__ = "node_heartbeats"

    node_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    node_role: Mapped[str] = mapped_column(String(16), nullable=False)
    # Node clock, UTC.
    sent_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )
    # Primary clock when written, UTC.
    received_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )
    first_seen_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )
    replication_lag_seconds: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    queue_backlog: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # ok | failed | disabled
    status_server: Mapped[str] = mapped_column(String(16), nullable=False)
    # Image version X.Y.Z of the node (#249); NULL for nodes that predate it.
    app_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Last report of the node's update agent (#252): order id and
    # claim | succeeded | rolled_back | failed; NULL when it sent none.
    update_order_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    update_state: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # Backups of the node (#335), parsed by services/node_backup.py; NULL when it
    # takes none or predates the report.
    backup_report: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Dictionaries in use by the node (#378), "<fingerprint>:<ok|kept|failed>",
    # read by services/node_status.py; NULL for nodes that predate it.
    dictionary_report: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


# Dictionaries changed in the panel (#378). They win over the files of the
# release; content NULL removes one. See services/dictionary_store.py.
class RadiusDictionary(Base):
    __tablename__ = "radius_dictionaries"

    filename: Mapped[str] = mapped_column(
        String(255).with_variant(
            MYSQLVARCHAR(255, charset="utf8mb4", collation="utf8mb4_bin"), "mysql"
        ),
        primary_key=True,
    )
    content: Mapped[Optional[str]] = mapped_column(
        Text().with_variant(MEDIUMTEXT(charset="utf8mb4"), "mysql"), nullable=True
    )
    # UTC
    updated_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )


# HA replication-lag beacon (#158): the primary's backend rewrites row 1 every
# 10 s; replication carries it to the replicas, which read their lag from it.
class HaBeacon(Base):
    __tablename__ = "ha_beacon"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    # Primary clock, UTC.
    beat_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )


# Encrypted copies of the server files (#335), written by zr-backup.sh. The
# recovery key itself is never stored: only its public half (certificate).
class ServerFileKey(Base):
    __tablename__ = "server_file_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # base64 DER on one line.
    certificate: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)


class ServerFileCopy(Base):
    __tablename__ = "server_file_copies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key_id: Mapped[int] = mapped_column(
        ForeignKey("server_file_keys.id", name="fk_server_file_copies_key"), nullable=False
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )
    node_name: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)


class ServerFileChunk(Base):
    __tablename__ = "server_file_chunks"

    copy_id: Mapped[int] = mapped_column(
        ForeignKey(
            "server_file_copies.id", name="fk_server_file_chunks_copy", ondelete="CASCADE"
        ),
        primary_key=True,
        autoincrement=False,
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    data: Mapped[bytes] = mapped_column(
        LargeBinary().with_variant(MEDIUMBLOB, "mysql", "mariadb"), nullable=False
    )


# Global notifications (#197). Acknowledging is global: one admin marks a
# notification read for every admin. dedup_key identifies the event that
# produced it, so a restarted backend or a second worker never repeats it.
class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # UTC.
    created_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6),
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    # info | warning | error
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    # backup (for now)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(191), nullable=False, unique=True)
    acked_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    acked_by: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)


# Staged CD (#251). Update orders: a superadmin's authorization to update one
# replica to the primary's release. The primary writes `pending` and
# `cancelled`; `expired` is computed on read from expires_at. The replica's
# update agent (#252) moves an order through running / succeeded /
# rolled_back / failed. Replication carries the table to the replicas.
class UpdateOrder(Base):
    __tablename__ = "update_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    tag: Mapped[str] = mapped_column(String(64), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    authorized_by: Mapped[str] = mapped_column(String(50), nullable=False)
    # Primary clock, UTC.
    authorized_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )
    # Primary clock, UTC: an order not started by then is expired.
    expires_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )
    # pending | running | succeeded | rolled_back | failed | cancelled
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )


# One row per successful deploy of the primary, written by
# scripts/deploy/deploy.sh (the backend has no git access). An update order
# takes its tag and commit SHA from the latest row of the primary's version.
class Deployment(Base):
    __tablename__ = "deployments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_name: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    tag: Mapped[str] = mapped_column(String(64), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    # UTC.
    deployed_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )
    # deployed
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    # Reason from the release's CHANGELOG `**Replica-incompatible:**` marker
    # (#253); NULL when the release can be applied to replicas by an order.
    replica_incompatible: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )


# Single row (id 1) kept by the primary's beacon loop: how long the primary
# has been green on its current version (the soak clock of #251).
class PrimaryHealth(Base):
    __tablename__ = "primary_health"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # UTC; NULL while the primary is not green.
    healthy_since: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=False
    )


# Optional modules (#264). A missing row means disabled: the registry of
# known modules lives in app.services.modules.
class Module(Base):
    __tablename__ = "modules"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    # UTC.
    updated_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6),
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    updated_by: Mapped[str] = mapped_column(String(50), nullable=False)


# Device access module (#265): credential profiles for logging in to NAS.
# Username, password and enable secret are Fernet tokens (app.services.vault);
# the key lives in ZR_VAULT_KEY, never in the database.
class CredentialProfile(Base):
    __tablename__ = "credential_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    username_enc: Mapped[str] = mapped_column(Text, nullable=False)
    password_enc: Mapped[str] = mapped_column(Text, nullable=False)
    enable_secret_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # vault | radius (#303). With radius the password is read from radcheck on
    # every use and password_enc holds an encrypted empty string.
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="vault", server_default=text("'vault'")
    )
    # UTC.
    updated_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6),
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    updated_by: Mapped[str] = mapped_column(String(50), nullable=False)


# Device access module (#265): how each NAS is managed. One-to-one with nas;
# FreeRADIUS's nas table is not changed.
class NasManagement(Base):
    __tablename__ = "nas_management"

    nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True
    )
    vendor: Mapped[str] = mapped_column(String(32), nullable=False)
    # Oxidized model name (ios, nxos, aoscx, routeros, ...).
    model: Mapped[str] = mapped_column(String(32), nullable=False)
    # NULL: the address in nas.nasname.
    mgmt_ip: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    # ssh | telnet | https
    protocol: Mapped[str] = mapped_column(String(8), nullable=False, default="ssh")
    # NULL: the protocol's default port.
    port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    credential_profile_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("credential_profiles.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    backup_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    # UTC.
    updated_at: Mapped[datetime.datetime] = mapped_column(
        MySQLDATETIME(fsp=6),
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    updated_by: Mapped[str] = mapped_column(String(50), nullable=False)


# Accepted SSH host key of a NAS (#389), and the key it offered instead, if any.
class NasSshHostKey(Base):
    __tablename__ = "nas_ssh_host_keys"

    nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True
    )
    # host:port where the accepted key was last seen.
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    key_type: Mapped[str] = mapped_column(String(64), nullable=False)
    # Base64 of the public key blob. Not a secret.
    public_key: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    accepted_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    # "automatic" for the first key seen.
    accepted_by: Mapped[str] = mapped_column(String(50), nullable=False)
    pending_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pending_public_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pending_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pending_seen_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )


# Config backup module (#266): result of the last Oxidized run per NAS,
# reported by Oxidized's exec hook.
class NasBackupStatus(Base):
    __tablename__ = "nas_backup_status"

    nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True
    )
    # ok | failed
    last_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # UTC.
    last_attempt_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    last_success_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    last_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # UTC. The success before last_success_at: where the interval of a change
    # starts when its node_success event arrives before its commit (#272).
    previous_success_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    # UTC. First failure since the last success (#269): one notification per
    # failure streak. NULL while backups succeed.
    failing_since: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    # Git commit of the last stored change.
    last_commit: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # UTC. NULL for a commit stored before #342, which is never shown as new.
    last_commit_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    # The commit someone last acknowledged or read, for everyone (#342).
    acked_commit: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    acked_by: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    acked_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )


# Automation engine (#274): one row per Ansible run. Never holds credentials;
# ``output`` is stored with the secrets masked.
class AutomationRun(Base):
    __tablename__ = "automation_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_uuid: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    playbook: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str] = mapped_column(String(200), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(50), nullable=False)
    # pending | running | successful | failed | timeout | error
    state: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    target_nas_ids: Mapped[list] = mapped_column(JSON, nullable=False)
    host_results: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    output: Mapped[Optional[str]] = mapped_column(
        Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True
    )
    error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # UTC.
    created_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    started_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    finished_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )


# Credential rotation (#270): the local emergency account of each NAS. Username
# and password are encrypted with the vault; they are never returned by a list
# nor written to a run record or the audit log.
class NasLocalAccount(Base):
    __tablename__ = "nas_local_accounts"

    nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True
    )
    # Current account (A) the staff reveals.
    username_enc: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    password_enc: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Previous account waiting to be deleted from the device.
    retiring_username_enc: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # New account (B) stored before the device is contacted.
    pending_username_enc: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    pending_password_enc: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # none | active | rotating | cleanup_pending | failed
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # UTC.
    last_rotated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    first_revealed_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    rotate_due_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True, index=True
    )
    last_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    updated_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)


# One request to check (dry run) or rotate the local account of several NAS.
class CredentialRotationJob(Base):
    __tablename__ = "credential_rotation_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # dry_run | rotate | auto
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    # all | category | nas
    scope: Mapped[str] = mapped_column(String(10), nullable=False)
    # local_account (#270) | radius_secret (#271)
    target: Mapped[str] = mapped_column(
        String(16), nullable=False, default="local_account", server_default="local_account"
    )
    category_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    nas_ids: Mapped[list] = mapped_column(JSON, nullable=False)
    rate_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    # pending | running | done | failed
    state: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    # One entry per NAS: {nas_id, name, status, msg}. Never a password.
    results: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    requested_by: Mapped[str] = mapped_column(String(50), nullable=False)
    # One rotate job per dry run: a confirm cannot be applied twice.
    dry_run_job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, unique=True)
    error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    started_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    finished_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )


# RADIUS shared secret rotation of one NAS (#271). Secrets are encrypted and
# never returned by the API.
class NasSecretRotation(Base):
    __tablename__ = "nas_secret_rotations"

    nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True
    )
    # New secret stored before the device is contacted; the secret it replaces.
    pending_secret_enc: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    previous_secret_enc: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # none | rotating | verifying | done | reverted | manual | failed
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    # UTC.
    last_rotated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )
    last_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    updated_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)


# Change control module (#272). A record is never edited or deleted, only
# cancelled, so the report cannot be changed by moving a window afterwards.
class ChangeRecord(Base):
    __tablename__ = "change_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # standard | normal | emergency
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    # Reference in an external ticket system.
    ticket: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # UTC.
    window_start: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    window_end: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    created_by: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    cancelled_by: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    cancelled_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        MySQLDATETIME(fsp=6), nullable=True
    )


# The NAS of a change record. The name is kept when the NAS is deleted.
class ChangeRecordNas(Base):
    __tablename__ = "change_record_nas"
    __table_args__ = (UniqueConstraint("change_id", "nas_id", name="uq_change_record_nas"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    change_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("change_records.id", ondelete="CASCADE"), nullable=False
    )
    nas_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    nas_name: Mapped[str] = mapped_column(String(128), nullable=False)


# Version a NAS of a change record had before or after the change (#357).
class ChangeCheckpoint(Base):
    __tablename__ = "change_checkpoints"
    __table_args__ = (UniqueConstraint("change_nas_id", "phase", name="uq_change_checkpoints_nas_phase"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    change_nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("change_record_nas.id", ondelete="CASCADE"), nullable=False
    )
    # before | after
    phase: Mapped[str] = mapped_column(String(8), nullable=False)
    # pending | ok | failed
    state: Mapped[str] = mapped_column(String(8), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(50), nullable=False)
    # UTC.
    requested_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    finished_at: Mapped[Optional[datetime.datetime]] = mapped_column(MySQLDATETIME(fsp=6), nullable=True)
    commit: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Duration Oxidized reported for the run: joins its success and its commit.
    run: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


# Configuration exactly as the device exported it, secrets included (#370).
class ConfigOriginal(Base):
    __tablename__ = "config_originals"
    __table_args__ = (Index("idx_config_originals_nas", "nas_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nas_id: Mapped[int] = mapped_column(Integer, ForeignKey("nas.id", ondelete="CASCADE"), nullable=False)
    # Encrypted with ZR_VAULT_KEY.
    content_enc: Mapped[str] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False)
    # Size of the file, not of the encrypted text.
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    # UTC. First and last backup that brought this version.
    stored_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    last_seen_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)


# One restart of a device, detected on syslog ingestion (#362).
class DeviceRestart(Base):
    __tablename__ = "device_restarts"
    __table_args__ = (Index("idx_device_restarts_restarted_at", "restarted_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # NULL: the address is not a registered NAS, or the NAS was deleted.
    nas_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="SET NULL"), nullable=True
    )
    # Name when detected; the address for an unregistered device.
    nas_name: Mapped[str] = mapped_column(String(128), nullable=False)
    nas_ip: Mapped[str] = mapped_column(String(45), nullable=False)
    # UTC, when the first message of the restart was received.
    restarted_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    # command | cold_start
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # The syslog message that set the type.
    message: Mapped[str] = mapped_column(Text, nullable=False)


# One configuration change stored by Oxidized while change control is enabled.
# The first configuration of a NAS is its baseline and is not listed here.
class ConfigCommit(Base):
    __tablename__ = "config_commits"
    __table_args__ = (
        UniqueConstraint("nas_id", "commit", name="uq_config_commits_nas_commit"),
        Index("idx_config_commits_committed_at", "committed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nas_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="SET NULL"), nullable=True
    )
    nas_name: Mapped[str] = mapped_column(String(128), nullable=False)
    commit: Mapped[str] = mapped_column(String(64), nullable=False)
    # UTC. When the change was made: first and last syslog message (syslog), or
    # the previous successful backup and this commit (interval).
    committed_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    first_change_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    last_change_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    # syslog | interval
    time_source: Mapped[str] = mapped_column(String(16), nullable=False)
    # NULL: unregistered.
    change_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("change_records.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # NULL: linked by the reconciliation.
    linked_by: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # JSON list of who made the changes (#359); NULL: stored before it was recorded.
    authors: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


# Compliance (#273): one line that the configuration of the NAS of a category
# must have or must not have.
class ComplianceRule(Base):
    __tablename__ = "compliance_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas_categories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Oxidized model; NULL: every NAS of the category.
    model: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # present | absent
    expect: Mapped[str] = mapped_column(String(16), nullable=False)
    # line | pattern
    match: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(50), nullable=False)
    updated_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)


# The last check of a NAS: which configuration, with which rules.
class ComplianceResult(Base):
    __tablename__ = "compliance_results"

    nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    commit: Mapped[str] = mapped_column(String(64), nullable=False)
    rules_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # UTC.
    checked_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    # The bell already says that it does not comply.
    notified: Mapped[bool] = mapped_column(Boolean, nullable=False)


# A rule broken by a NAS on its last check.
class ComplianceViolation(Base):
    __tablename__ = "compliance_violations"

    nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    rule_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("compliance_rules.id", ondelete="CASCADE"), primary_key=True,
        autoincrement=False, index=True,
    )
    # The forbidden line found; NULL when a required line is missing.
    line: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # UTC. First check that found it.
    since: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)


# A deviation accepted until a date: the NAS may break the rule.
class ComplianceException(Base):
    __tablename__ = "compliance_exceptions"

    nas_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    rule_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("compliance_rules.id", ondelete="CASCADE"), primary_key=True,
        autoincrement=False, index=True,
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    # UTC.
    expires_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)
    created_by: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(MySQLDATETIME(fsp=6), nullable=False)


# How many NAS complied at the end of each day (UTC), for the weekly report.
class ComplianceDaily(Base):
    __tablename__ = "compliance_daily"

    day: Mapped[datetime.date] = mapped_column(Date, primary_key=True)
    compliant: Mapped[int] = mapped_column(Integer, nullable=False)
    drift: Mapped[int] = mapped_column(Integer, nullable=False)
    unknown: Mapped[int] = mapped_column(Integer, nullable=False)
