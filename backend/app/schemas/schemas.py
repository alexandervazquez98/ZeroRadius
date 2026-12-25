import ipaddress
import json
import re
from datetime import date, datetime, timezone
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# --- Base Types ---
_CIR_RATE_PATTERN = re.compile(r"^\d+$")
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


# --- CIR Base Schemas ---


class CIRProfilePayload(BaseModel):
    name: str
    downlink_high: str
    uplink_high: str
    downlink_low: str
    uplink_low: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        value = (v or "").strip()
        if not value:
            raise ValueError("name is required")
        return value

    @field_validator(
        "downlink_high", "uplink_high", "downlink_low", "uplink_low", mode="before"
    )
    @classmethod
    def validate_rate(cls, v: str) -> str:
        value = str(v or "").strip()
        if not value:
            raise ValueError("rate value is required")
        if not _CIR_RATE_PATTERN.match(value):
            raise ValueError("rate must be numeric")
        return value


class CIRProfileOut(CIRProfilePayload):
    groupname: str
    model_config = ConfigDict(from_attributes=True)


class CIRResolutionTraceItem(BaseModel):
    step: str
    matched: bool
    detail: Optional[str] = None


# --- Radius Core Schemas ---


class RadCheckBase(BaseModel):
    username: str
    attribute: str
    op: str = ":="
    value: str


class RadCheckCreate(RadCheckBase):
    pass


class RadCheckUpdate(BaseModel):
    username: Optional[str] = None
    attribute: Optional[str] = None
    op: Optional[str] = None
    value: Optional[str] = None


# radcheck attributes whose value is a credential (cleartext or hash).
# Their value is write-only: the API never returns it (issue #101).
PASSWORD_ATTRIBUTES = frozenset(
    {
        "Cleartext-Password",
        "User-Password",
        "MD5-Password",
        "SMD5-Password",
        "SHA-Password",
        "SSHA-Password",
        "SHA2-Password",
        "SSHA2-256-Password",
        "SSHA2-512-Password",
        "Crypt-Password",
        "NT-Password",
        "LM-Password",
        "Password-With-Header",
    }
)
_PASSWORD_ATTRIBUTES_FOLDED = frozenset(a.casefold() for a in PASSWORD_ATTRIBUTES)


def is_password_attribute(attribute: Optional[str]) -> bool:
    """FreeRADIUS matches attribute names case-insensitively, so must we."""
    return bool(attribute) and attribute.casefold() in _PASSWORD_ATTRIBUTES_FOLDED


# Password types an admin can choose when creating or resetting a password.
# Must match frontend/src/constants/passwordTypes.js.
SETTABLE_PASSWORD_TYPES = ("Cleartext-Password", "MD5-Password", "NT-Password")


def settable_password_type(attribute: Optional[str]) -> Optional[str]:
    """Canonical settable type matching ``attribute`` (case-insensitive), or None.

    A plaintext password can only be written under these types: the backend
    hashes MD5/NT and stores Cleartext as is. Writing it under any other
    password attribute (Crypt-Password, SSHA-Password, ...) would store the
    plaintext where FreeRADIUS expects a hash.
    """
    if not attribute:
        return None
    for candidate in SETTABLE_PASSWORD_TYPES:
        if candidate.casefold() == attribute.casefold():
            return candidate
    return None


class PasswordResetRequest(BaseModel):
    """Admin password reset (#101 B): give a password or ask for one."""

    password: Optional[str] = None
    generate: bool = False
    # Defaults to the row's current password type.
    password_type: Optional[str] = None


class PasswordResetOut(BaseModel):
    id: int
    username: str
    attribute: str
    # Only set when the server generated the password; shown once, never stored.
    generated_password: Optional[str] = None


class SetupLinkRequest(BaseModel):
    """Generate a self-service password setup link (#101 C)."""

    # Defaults to the row's current password type.
    password_type: Optional[str] = None


class SetupLinkOut(BaseModel):
    id: int
    username: str
    attribute: str
    # Returned once; the frontend builds the URL from it. Never stored.
    token: str
    expires_at: datetime


class SetupLinkStatus(BaseModel):
    """Latest setup link of a radcheck row, as shown in the Users panel."""

    status: str  # pending | expired | used | revoked
    created_by: str
    created_at: Optional[datetime] = None
    expires_at: datetime
    used_at: Optional[datetime] = None


class PasswordSetupInfo(BaseModel):
    username: str
    expires_at: datetime


class PasswordSetupSubmit(BaseModel):
    password: str


class RadCheckOut(BaseModel):
    id: int
    username: str
    attribute: str
    op: str = ":="
    # None for password attributes; see has_password.
    value: Optional[str] = None
    has_password: bool = False
    # Latest self-service setup link for this row, if any (#101 C).
    setup_link: Optional[SetupLinkStatus] = None
    # Set by the users list (#395).
    ai_assistant: bool = False
    # Only in the answer to a rename: access policies moved to the new name (#326).
    moved_policies: Optional[int] = None
    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _hide_credentials(self):
        if is_password_attribute(self.attribute):
            self.has_password = True
            self.value = None
        return self


class RadReplyBase(BaseModel):
    username: str
    attribute: str
    op: str = "="
    value: str


class RadReplyCreate(RadReplyBase):
    pass


class RadReplyOut(RadReplyBase):
    id: int
    model_config = ConfigDict(from_attributes=True)


class RadGroupCheckBase(BaseModel):
    groupname: str
    attribute: str
    op: str = ":="
    value: str


class RadGroupCheckCreate(RadGroupCheckBase):
    pass


class RadGroupCheckOut(RadGroupCheckBase):
    id: int
    model_config = ConfigDict(from_attributes=True)


class RadGroupReplyBase(BaseModel):
    groupname: str
    attribute: str
    op: str = ":="
    value: str


class RadGroupReplyCreate(RadGroupReplyBase):
    pass


class RadGroupReplyOut(RadGroupReplyBase):
    id: int
    model_config = ConfigDict(from_attributes=True)


class RadUserGroupBase(BaseModel):
    username: str
    groupname: str
    priority: int = 1


class RadUserGroupCreate(RadUserGroupBase):
    pass


# --- NAS & Category Schemas ---


class NasCategoryBase(BaseModel):
    name: str
    description: Optional[str] = None
    criticality: str = "standard"  # critical | standard | restricted
    vendor: Optional[str] = None


class NasCategoryCreate(NasCategoryBase):
    @field_validator("criticality")
    @classmethod
    def validate_criticality(cls, v: str) -> str:
        valid = {"critical", "standard", "restricted"}
        if v not in valid:
            raise ValueError(f"criticality must be one of {valid}")
        return v


class NasCategoryOut(NasCategoryBase):
    id: int
    created_at: Optional[datetime] = None
    # Number of NAS in the category; only filled by GET /nas-categories.
    nas_count: Optional[int] = None
    model_config = ConfigDict(from_attributes=True)


class NetworkSegmentBase(BaseModel):
    name: str
    cidr: str
    description: Optional[str] = None


class NetworkSegmentCreate(NetworkSegmentBase):
    @field_validator("cidr")
    @classmethod
    def validate_cidr(cls, v: str) -> str:
        try:
            network = ipaddress.ip_network(v, strict=False)
            if not isinstance(network, ipaddress.IPv4Network):
                raise ValueError("cidr must be IPv4 only")
            return f"{network.network_address}/{network.prefixlen}"
        except ValueError:
            raise ValueError("cidr must be a valid IPv4 network CIDR")


class NetworkSegmentUpdate(BaseModel):
    name: Optional[str] = None
    cidr: Optional[str] = None
    description: Optional[str] = None

    @field_validator("cidr")
    @classmethod
    def validate_cidr(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        try:
            network = ipaddress.ip_network(v, strict=False)
            if not isinstance(network, ipaddress.IPv4Network):
                raise ValueError("cidr must be IPv4 only")
            return f"{network.network_address}/{network.prefixlen}"
        except ValueError:
            raise ValueError("cidr must be a valid IPv4 network CIDR")


class NetworkSegmentOut(NetworkSegmentBase):
    id: int
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


# --- Circuit (CIR) Schemas ---


class CircuitType(str):
    ETHERNET = "ethernet"
    MPLS = "mpls"
    VPN = "vpn"
    WIRELESS = "wireless"
    OTHER = "other"


_CIR_TYPES = {"ethernet", "mpls", "vpn", "wireless", "other"}


class CircuitBase(BaseModel):
    name: str
    circuit_id: str
    carrier: Optional[str] = None
    type: str = "ethernet"
    description: Optional[str] = None
    is_active: int = 1

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        if v not in _CIR_TYPES:
            raise ValueError(f"type must be one of {_CIR_TYPES}")
        return v


class CircuitCreate(CircuitBase):
    @field_validator("circuit_id")
    @classmethod
    def validate_circuit_id(cls, v: str) -> str:
        value = (v or "").strip()
        if not value:
            raise ValueError("circuit_id is required")
        return value


class CircuitUpdate(BaseModel):
    name: Optional[str] = None
    circuit_id: Optional[str] = None
    carrier: Optional[str] = None
    type: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[int] = None

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        if v not in _CIR_TYPES:
            raise ValueError(f"type must be one of {_CIR_TYPES}")
        return v


class CircuitOut(CircuitBase):
    id: int
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


class NasCreate(BaseModel):
    nasname: str
    shortname: Optional[str] = None
    type: Optional[str] = "other"
    ports: Optional[int] = None
    secret: str = "secret"
    description: Optional[str] = None
    category_id: Optional[int] = None

    @field_validator("secret")
    @classmethod
    def secret_min_length(cls, v: str) -> str:
        if len(v) < 32:
            raise ValueError(
                f"NAS secret must be at least 32 characters (got {len(v)})"
            )
        return v

    @field_validator("nasname")
    @classmethod
    def validate_nasname(cls, v: str) -> str:
        try:
            ipaddress.ip_address(v)
            return v
        except ValueError:
            pass
        try:
            ipaddress.ip_network(v, strict=False)
            return v
        except ValueError:
            pass
        hostname_re = re.compile(
            r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?$"
        )
        if hostname_re.match(v):
            return v
        raise ValueError("nasname must be a valid IP, CIDR, or hostname")

    @field_validator("category_id")
    @classmethod
    def category_id_must_be_positive(cls, v: int | None) -> int | None:
        if v is not None and v <= 0:
            raise ValueError("category_id must be positive")
        return v


class NasOut(BaseModel):
    id: int
    nasname: str
    shortname: Optional[str] = None
    type: str = "other"
    ports: Optional[int] = None
    secret: str
    description: Optional[str] = None
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class NasBulkRowError(BaseModel):
    """One rejected CSV row. ``row`` is the 1-based data row number (header excluded)."""

    row: int
    nasname: Optional[str] = None
    error: str


class NasBulkResult(BaseModel):
    created: int
    updated: int
    errors: list[NasBulkRowError]
    dry_run: bool


# --- Privilege Map Schemas ---


class AccessPolicyAssignmentCreate(BaseModel):
    username: str
    nas_ip: Optional[str] = None

    @field_validator("nas_ip")
    @classmethod
    def validate_nas_ip(cls, v):
        if v is None:
            return v
        try:
            ip = ipaddress.ip_address(v)
            if not isinstance(ip, ipaddress.IPv4Address):
                raise ValueError("nas_ip must be IPv4 only")
            return str(ip)
        except ValueError:
            raise ValueError("nas_ip must be a valid IPv4 address")

    calling_station_id: Optional[str] = None

    @field_validator("calling_station_id")
    @classmethod
    def validate_mac(cls, v):
        if v is None:
            return v
        return _normalize_mac(v)

    nas_category_id: Optional[int] = None
    segment_id: Optional[int] = None
    cir_id: Optional[int] = None
    target_start_ip: Optional[str] = None
    target_end_ip: Optional[str] = None

    @field_validator("target_start_ip", "target_end_ip")
    @classmethod
    def validate_range_ip(cls, v):
        if v is None or v.strip() == "":
            return v
        try:
            ip = ipaddress.ip_address(v)
            if not isinstance(ip, ipaddress.IPv4Address):
                raise ValueError("Exception IPs must be IPv4 only")
            return str(ip)
        except ValueError:
            raise ValueError("Exception IPs must be valid IPv4 addresses")

    nas_identifier: Optional[str] = None
    nas_vendor: Optional[str] = None
    radius_group: str
    privilege_level: Optional[str] = None
    justification: Optional[str] = None
    approved_by: Optional[str] = None
    review_date: Optional[date] = None
    is_active: int = 1

    @model_validator(mode="after")
    def require_nas_target(self):
        has_ip = bool(self.nas_ip and self.nas_ip.strip())
        has_mac = bool(self.calling_station_id and self.calling_station_id.strip())
        has_cat = self.nas_category_id is not None
        has_seg = self.segment_id is not None
        has_cir = self.cir_id is not None

        is_range_exception = has_seg and (
            bool(self.target_start_ip and self.target_start_ip.strip())
            or bool(self.target_end_ip and self.target_end_ip.strip())
        )

        # 1. IP + MAC is allowed (high specificity), but NOTHING ELSE
        if has_ip and has_mac:
            if has_cat or has_seg or has_cir:
                raise ValueError(
                    "IP+MAC targeting cannot be combined with Category, Segment, or CIR"
                )
            return self

        # 2. Range Exception (Segment + IPs) allowed, but NOTHING ELSE
        if is_range_exception:
            if has_cat or has_ip or has_mac or has_cir:
                raise ValueError(
                    "Network Segment range exceptions cannot be combined with other methods"
                )
            return self

        # 3. Otherwise, strictly ONE targeting method (IP, MAC, Category, Segment, or CIR)
        provided = sum([has_ip, has_mac, has_cat, has_seg, has_cir])
        if provided == 0:
            raise ValueError("targeting method required")
        if provided > 1:
            raise ValueError("exactly one targeting method required")

        return self


class AccessPolicyAssignmentOut(BaseModel):
    id: int
    username: str
    nas_ip: Optional[str] = None
    calling_station_id: Optional[str] = None
    nas_category_id: Optional[int] = None
    nas_category_name: Optional[str] = None
    segment_id: Optional[int] = None
    segment_name: Optional[str] = None
    cir_id: Optional[int] = None
    cir_name: Optional[str] = None
    target_start_ip: Optional[str] = None
    target_end_ip: Optional[str] = None
    nas_identifier: Optional[str] = None
    nas_vendor: Optional[str] = None
    radius_group: str
    privilege_level: Optional[str] = None
    justification: Optional[str] = None
    approved_by: Optional[str] = None
    review_date: Optional[date] = None
    is_active: int = 1
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    days_until_review: Optional[int] = None
    model_config = ConfigDict(from_attributes=True)


class AccessPolicyAssignmentBulkCreate(BaseModel):
    username: str
    nas_ips: List[str]
    radius_group: str
    nas_identifier: Optional[str] = None
    nas_vendor: Optional[str] = None
    privilege_level: Optional[str] = None
    justification: Optional[str] = None
    approved_by: Optional[str] = None
    review_date: Optional[date] = None
    is_active: int = 1

    @field_validator("nas_ips")
    @classmethod
    def validate_nas_ips_ipv4_only(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("nas_ips must contain at least one IPv4 address")

        normalized: List[str] = []
        for ip_raw in v:
            ip_candidate = ip_raw.strip()
            try:
                ip = ipaddress.ip_address(ip_candidate)
            except ValueError:
                raise ValueError("nas_ips entries must be valid IPv4 addresses")

            if not isinstance(ip, ipaddress.IPv4Address):
                raise ValueError("nas_ips entries must be IPv4 only")

            normalized.append(str(ip))

        return normalized


# --- CIR Advanced Schemas ---


class CIRAssignmentPayload(AccessPolicyAssignmentCreate):
    @field_validator("radius_group")
    @classmethod
    def validate_radius_group(cls, v: str) -> str:
        value = (v or "").strip()
        if not value:
            raise ValueError("radius_group is required")
        if not value.startswith("cir_"):
            raise ValueError("radius_group must start with cir_")
        return value


class CIRPreviewRequest(BaseModel):
    username: str

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        value = (v or "").strip()
        if not value:
            raise ValueError("username is required")
        return value

    nas_ip: str

    @field_validator("nas_ip")
    @classmethod
    def validate_nas_ip(cls, v: str) -> str:
        try:
            ip = ipaddress.ip_address(v)
            if not isinstance(ip, ipaddress.IPv4Address):
                raise ValueError("nas_ip must be IPv4 only")
            return str(ip)
        except ValueError:
            raise ValueError("nas_ip must be a valid IPv4 address")

    calling_station_id: Optional[str] = None

    @field_validator("calling_station_id")
    @classmethod
    def validate_mac(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        return _normalize_mac(v)


class CIRPreviewResponse(BaseModel):
    resolution_path: str
    mapping: Optional[AccessPolicyAssignmentOut] = None
    profile: Optional[CIRProfileOut] = None
    trace: List[CIRResolutionTraceItem]


# --- Session & Audit Schemas ---


class SessionOut(BaseModel):
    """An open accounting session (radacct row with no stop time).

    For device administration logins, ``callingstationid`` holds the source IP
    the administrator connected from; for network access it is the client MAC.
    """

    radacctid: int
    acctsessionid: str = ""
    acctuniqueid: str = ""
    username: str
    nasipaddress: str
    nasidentifier: Optional[str] = None
    nas_name: Optional[str] = None
    callingstationid: str = ""
    framedipaddress: str = ""
    servicetype: Optional[str] = None
    acctstarttime: Optional[datetime] = None
    acctupdatetime: Optional[datetime] = None
    session_time: Optional[int] = None
    input_octets: Optional[int] = None
    output_octets: Optional[int] = None
    node_name: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class AuditLogOut(BaseModel):
    id: int
    admin_user: str
    target_user: Optional[str] = None
    action: str
    table_affected: str
    timestamp: datetime
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


# --- Auth & Admin Schemas ---


class Token(BaseModel):
    access_token: str
    token_type: str


class TokenData(BaseModel):
    username: Optional[str] = None


class RadPostAuthOut(BaseModel):
    id: int
    username: str
    reply: str
    authdate: Optional[datetime] = None
    nas_ip_address: Optional[str] = None
    nas_identifier: Optional[str] = None
    calling_station_id: Optional[str] = None
    called_station_id: Optional[str] = None
    reply_message: Optional[str] = None
    event_source: Optional[str] = None
    node_name: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


def _validate_admin_role(value: Optional[str]) -> Optional[str]:
    """Admin accounts must carry one of the RBAC roles; anything else has no
    permissions at all and is almost always a typo."""
    from app.core.rbac import Role

    allowed = [r.value for r in Role]
    if value is not None and value not in allowed:
        raise ValueError(f"role must be one of: {', '.join(allowed)}")
    return value


class AdminUserCreate(BaseModel):
    username: str
    password: str
    email: Optional[str] = None
    is_active: int = 1
    role: str = "admin"

    _check_role = field_validator("role")(_validate_admin_role)


class AdminUserUpdate(BaseModel):
    password: Optional[str] = None
    is_active: Optional[int] = None
    email: Optional[str] = None
    role: Optional[str] = None

    _check_role = field_validator("role")(_validate_admin_role)


class AdminUserOut(BaseModel):
    id: int
    username: str
    email: Optional[str] = None
    is_active: int
    role: str
    force_password_change: int
    model_config = ConfigDict(from_attributes=True)


# --- Utility & System Schemas ---


class SIEMEvent(BaseModel):
    event_id: int
    timestamp_utc: datetime
    identity: dict
    action: str
    table_affected: str
    authorization_result: Optional[str] = None
    old_value: Optional[Any] = None
    new_value: Optional[Any] = None


class NTPStatusResponse(BaseModel):
    synchronized: bool
    offset_ms: Optional[float] = None
    stratum: Optional[int] = None
    reference_server: Optional[str] = None
    last_sync: Optional[str] = None
    alert: bool
    configured: bool = True


class BackupRunResponse(BaseModel):
    ok: bool
    last_attempt: Optional[str] = None
    last_success: Optional[str] = None
    file: Optional[str] = None
    error: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    duration_seconds: Optional[int] = None
    size_bytes: Optional[int] = None


class BackupProgressResponse(BaseModel):
    started_at: Optional[str] = None
    percent: Optional[int] = None
    eta_seconds: Optional[int] = None


class BackupStatusResponse(BaseModel):
    alert: bool
    reasons: List[str]
    full: Optional[BackupRunResponse] = None
    binlogs: Optional[BackupRunResponse] = None
    # A full backup in progress (#194), null otherwise.
    running: Optional[BackupProgressResponse] = None
    # Next scheduled full backup from BACKUP_TIME (#199), null when invalid.
    next_full_at: Optional[str] = None


class _UtcModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_validator("created_at", check_fields=False)
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        # Stored as naive UTC; send it with its zone so browsers convert it.
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class ServerFileKeyOut(_UtcModel):
    fingerprint: str
    created_at: datetime
    created_by: str


class ServerFileCopyOut(_UtcModel):
    created_at: datetime
    size_bytes: int


class ServerFilesStatusResponse(BaseModel):
    """Encrypted copy of the server files (#335). Never its content."""

    alert: bool
    reasons: List[str]
    key: Optional[ServerFileKeyOut] = None
    last_copy: Optional[ServerFileCopyOut] = None
    last_check: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class RecoveryKeyRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class RecoveryKeyResponse(BaseModel):
    # Shown once: the server does not keep it.
    recovery_key: str
    fingerprint: str


class NotificationOut(BaseModel):
    id: int
    created_at: datetime
    level: str
    source: str
    title: str
    message: str
    acked_at: Optional[datetime] = None
    acked_by: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

    @field_validator("created_at", "acked_at")
    @classmethod
    def _utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        # Stored as naive UTC; send it with its zone so browsers convert it.
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class NotificationListResponse(BaseModel):
    items: List[NotificationOut]
    total: int


class NotificationUnreadCount(BaseModel):
    unread: int


class NotificationAckAllResponse(BaseModel):
    acked: int


class UpdateOfferResponse(BaseModel):
    version: str
    tag: str
    commit_sha: str


class NodeUpdateResponse(BaseModel):
    """Update state of one replica (#251)."""

    # up to date | update available | updating | updated | rolled back |
    # failed | expired | cancelled | unknown
    state: str
    target_version: Optional[str] = None
    order_id: Optional[int] = None
    # pending | running | succeeded | rolled_back | failed | cancelled | expired
    order_state: Optional[str] = None
    authorized_by: Optional[str] = None
    authorized_at: Optional[str] = None
    expires_at: Optional[str] = None
    offer: Optional[UpdateOfferResponse] = None
    blocked_reason: Optional[str] = None


class PrimaryHealthResponse(BaseModel):
    version: Optional[str] = None
    healthy_since: Optional[str] = None
    healthy_seconds: Optional[int] = None
    soak_seconds: int


class UpdateOrderPasswordRequest(BaseModel):
    """Password re-entry of the superadmin authorizing or cancelling an order."""

    password: str


class UpdateOrderResponse(BaseModel):
    id: int
    node_name: str
    version: str
    tag: str
    commit_sha: str
    authorized_by: str
    authorized_at: str
    expires_at: str
    state: str


class NodeUpdateReportResponse(BaseModel):
    """Last report of the node's update agent (#252)."""

    order_id: int
    state: str  # claim | succeeded | rolled_back | failed


class NodeBackupResponse(BaseModel):
    """Backups a node takes itself, as its heartbeat reports them (#335)."""

    alert: bool
    reasons: List[str]
    last_full_at: Optional[str] = None
    last_full_size_bytes: Optional[int] = None
    last_binlog_at: Optional[str] = None
    free_bytes: Optional[int] = None


class NodeStatusResponse(BaseModel):
    node_name: str
    node_role: str
    status: str  # green | yellow | red
    reasons: List[str]
    sent_at: Optional[str] = None
    received_at: Optional[str] = None
    first_seen_at: Optional[str] = None
    replication_lag_seconds: Optional[int] = None
    queue_backlog: Optional[int] = None
    status_server: str
    version: Optional[str] = None  # #249
    update: Optional[NodeUpdateResponse] = None  # #251; replicas only
    update_report: Optional[NodeUpdateReportResponse] = None  # #252
    backup: Optional[NodeBackupResponse] = None  # #335


class NodeThresholdsResponse(BaseModel):
    stale_seconds: int
    lag_warn_seconds: int
    backlog_warn: int


class NodesResponse(BaseModel):
    nodes: List[NodeStatusResponse]
    thresholds: NodeThresholdsResponse
    primary_health: Optional[PrimaryHealthResponse] = None  # #251


class ContainerStatsResponse(BaseModel):
    id: str
    name: str
    status: str
    state: str
    cpu_percent: float
    memory_usage_mb: float
    memory_limit_mb: float
    memory_percent: float
    network_rx_mb: float
    network_tx_mb: float


class ContainerStatsListResponse(BaseModel):
    containers: list[ContainerStatsResponse]
    total: int
    running: int
    stopped: int


class SystemResourcesResponse(BaseModel):
    cpu_percent: float
    cpu_count: int
    memory_total_gb: float
    memory_used_gb: float
    memory_percent: float
    disk_total_gb: float
    disk_used_gb: float
    disk_percent: float
    network_interfaces: list[str]


# --- Syslog Schemas ---


class SyslogEventOut(BaseModel):
    id: int
    timestamp: datetime
    device_ip: str
    message: str
    facility: Optional[str] = None
    priority: Optional[str] = None
    hostname: Optional[str] = None
    tag: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class LoginAttemptOut(BaseModel):
    id: int
    username: str
    ip_address: Optional[str] = None
    attempted_at: Optional[datetime] = None
    success: int
    model_config = ConfigDict(from_attributes=True)


# --- Optional modules (#264) ---


class ModuleOut(BaseModel):
    key: str
    name: str
    description: str
    enabled: bool


class ModuleToggle(BaseModel):
    enabled: bool


# --- Device access (#265) ---
# Secret fields carry no pydantic constraints: a validation error would echo
# the rejected value. The router checks their length with a safe message.


class CredentialProfileCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    description: Optional[str] = Field(None, max_length=255)
    username: str
    # radius (#303): ``username`` is a RADIUS user and no password is stored.
    source: Literal["vault", "radius"] = "vault"
    password: Optional[str] = None
    enable_secret: Optional[str] = None


class CredentialProfileUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=64)
    description: Optional[str] = Field(None, max_length=255)
    username: Optional[str] = None
    source: Literal["vault", "radius"] = "vault"  # omitted keeps it
    password: Optional[str] = None
    # "" clears the enable secret; omitted keeps it.
    enable_secret: Optional[str] = None


class ServiceAccountOut(BaseModel):
    """A RADIUS user of the service account group; ``problem`` says why it cannot be used."""

    username: str
    problem: Optional[str] = None
    # Without an active access policy RADIUS rejects its logins (#326).
    has_policy: bool = False


class CredentialProfileOut(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    username: str
    source: Literal["vault", "radius"] = "vault"
    has_password: bool
    has_enable_secret: bool
    nas_count: int
    updated_at: datetime
    updated_by: str


def _normalize_model(v: object) -> object:
    """Oxidized models and automation platforms are lowercase names (#305)."""
    return v.strip().lower() if isinstance(v, str) else v


# Models whose backup can use the web interface of the device (#370).
HTTPS_MODELS = ("cambiumepmp",)


def check_https_model(protocol: str, model: str) -> None:
    if protocol == "https" and model not in HTTPS_MODELS:
        raise ValueError(f"https is only supported by the models: {', '.join(HTTPS_MODELS)}")


class NasManagementIn(BaseModel):
    vendor: str = Field(..., min_length=1, max_length=32)
    model: str = Field(..., min_length=1, max_length=32)
    mgmt_ip: Optional[str] = None
    protocol: Literal["ssh", "telnet", "https"] = "ssh"
    port: Optional[int] = Field(None, ge=1, le=65535)
    credential_profile_id: Optional[int] = None
    backup_enabled: bool = False

    _model = field_validator("model", mode="before")(_normalize_model)

    @field_validator("mgmt_ip")
    @classmethod
    def _valid_ip(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v.strip() == "":
            return None
        try:
            return str(ipaddress.ip_address(v.strip()))
        except ValueError:
            raise ValueError("mgmt_ip must be an IP address")

    @model_validator(mode="after")
    def _https_model(self):
        check_https_model(self.protocol, self.model)
        return self


class SshHostKeyOut(BaseModel):
    """Stored SSH host key of a NAS (#389). Fingerprints only."""

    model_config = ConfigDict(from_attributes=True)

    key_type: str
    fingerprint: str
    accepted_at: datetime
    accepted_by: str
    pending_type: Optional[str] = None
    pending_fingerprint: Optional[str] = None
    pending_seen_at: Optional[datetime] = None


class PendingSshHostKey(BaseModel):
    nas_id: int
    name: str
    host_key: SshHostKeyOut


class SshHostKeyAcceptItem(BaseModel):
    nas_id: int
    # The fingerprint shown to the administrator.
    fingerprint: str = Field(..., max_length=64)


class SshHostKeyAccept(BaseModel):
    items: list[SshHostKeyAcceptItem] = Field(..., min_length=1, max_length=5000)


class SshHostKeyAcceptResult(BaseModel):
    nas_id: int
    accepted: bool
    message: Optional[str] = None


class SshHostKeyAcceptResults(BaseModel):
    results: list[SshHostKeyAcceptResult]


class NasManagementOut(BaseModel):
    nas_id: int
    nasname: str
    shortname: Optional[str] = None
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    managed: bool
    vendor: Optional[str] = None
    model: Optional[str] = None
    mgmt_ip: Optional[str] = None
    effective_mgmt_ip: Optional[str] = None
    protocol: Optional[str] = None
    port: Optional[int] = None
    effective_port: Optional[int] = None
    credential_profile_id: Optional[int] = None
    credential_profile_name: Optional[str] = None
    backup_enabled: Optional[bool] = None
    # The automation engine can drive this model; None while unmanaged.
    automation_supported: Optional[bool] = None
    updated_at: Optional[datetime] = None
    updated_by: Optional[str] = None
    # None until a first SSH connection (#389).
    host_key: Optional[SshHostKeyOut] = None


class NasManagementList(BaseModel):
    items: list[NasManagementOut]
    total: int
    automation_platforms: list[str]


class NasManagementBulk(BaseModel):
    """Targets: every NAS of ``category_id``, or the chosen ``nas_ids``."""

    category_id: Optional[int] = None
    nas_ids: Optional[list[int]] = Field(None, min_length=1, max_length=5000)
    vendor: Optional[str] = Field(None, min_length=1, max_length=32)
    model: Optional[str] = Field(None, min_length=1, max_length=32)
    protocol: Optional[Literal["ssh", "telnet", "https"]] = None
    port: Optional[int] = Field(None, ge=1, le=65535)
    credential_profile_id: Optional[int] = None
    backup_enabled: Optional[bool] = None

    _model = field_validator("model", mode="before")(_normalize_model)

    @model_validator(mode="after")
    def _one_target(self):
        if (self.category_id is None) == (self.nas_ids is None):
            raise ValueError("Give either category_id or nas_ids")
        return self


class NasManagementBulkResult(BaseModel):
    created: int
    updated: int
    warnings: list[str] = []


class NasManagementRowWarning(BaseModel):
    row: int
    nasname: str
    warning: str


class NasManagementCsvResult(BaseModel):
    created: int
    updated: int
    errors: list[NasBulkRowError]
    # Rows that were applied (or would be) but need attention.
    warnings: list[NasManagementRowWarning] = []
    dry_run: bool


# Config backup module (#266)
class BackupStatusOut(BaseModel):
    nas_id: int
    nasname: str
    shortname: Optional[str] = None
    category_name: Optional[str] = None
    backup_enabled: bool
    has_credentials: bool
    last_attempt_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_status: Optional[str] = None
    last_error: Optional[str] = None
    last_commit: Optional[str] = None
    last_commit_at: Optional[datetime] = None
    # Nobody has acknowledged or read the last commit yet (#342).
    is_new: bool
    stale: bool
    # Asked for from the panel and still without a result (#357).
    backup_requested_at: Optional[datetime] = None


class ConfigAckRequest(BaseModel):
    commit: str = Field(min_length=1, max_length=64)


class ConfigOriginalOut(BaseModel):
    id: int
    size_bytes: int
    stored_at: datetime
    last_seen_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ConfigOriginalList(BaseModel):
    # Whether the NAS's Oxidized model sends the original.
    supported: bool
    items: List[ConfigOriginalOut]


class ConfigOriginalDownload(BaseModel):
    reason: str = Field(max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason is required")
        return value


class BackupRequestOut(BaseModel):
    requested_at: datetime


class BackupStatusList(BaseModel):
    items: list[BackupStatusOut]
    total: int
    stale_count: int
    stale_after_hours: int
    service: Literal["running", "stopped", "missing", "unknown"]


# Change control module (#272)
class ChangeRecordCreate(BaseModel):
    type: Literal["standard", "normal", "emergency"]
    nas_ids: list[int] = Field(min_length=1, max_length=1000)
    reason: str = Field(max_length=500)
    ticket: Optional[str] = Field(default=None, max_length=64)
    window_start: datetime
    window_end: datetime

    @field_validator("reason")
    @classmethod
    def _reason_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason is required")
        return value

    @field_validator("ticket")
    @classmethod
    def _blank_ticket(cls, value: Optional[str]) -> Optional[str]:
        return (value or "").strip() or None

    @field_validator("window_start", "window_end")
    @classmethod
    def _to_naive_utc(cls, value: datetime) -> datetime:
        # Stored as naive UTC; a value without offset is already UTC.
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value

    @model_validator(mode="after")
    def _window_order(self):
        if self.window_end <= self.window_start:
            raise ValueError("window_end must be after window_start")
        return self


class ChangeCheckpointOut(BaseModel):
    """Version a NAS had before or after the change (#357)."""

    state: Literal["pending", "ok", "failed"]
    requested_by: str
    requested_at: datetime
    finished_at: Optional[datetime] = None
    commit: Optional[str] = None
    error: Optional[str] = None
    # A "before" taken once the window had started.
    late: bool


class ChangeDeviceOut(BaseModel):
    # None once the NAS is deleted.
    nas_id: Optional[int] = None
    nas_name: str
    # None: never taken.
    before: Optional[ChangeCheckpointOut] = None
    after: Optional[ChangeCheckpointOut] = None


class CheckpointRequest(BaseModel):
    phase: Literal["before", "after"]
    # None: every NAS of the record without that checkpoint.
    nas_ids: Optional[list[int]] = Field(default=None, min_length=1, max_length=1000)


class ChangeRecordOut(BaseModel):
    id: int
    type: str
    reason: str
    ticket: Optional[str] = None
    window_start: datetime
    window_end: datetime
    created_by: str
    created_at: datetime
    cancelled_by: Optional[str] = None
    cancelled_at: Optional[datetime] = None
    # Recorded after its window started (emergencies only).
    late: bool
    devices: list[ChangeDeviceOut]
    commit_count: int


class ChangeRecordList(BaseModel):
    items: list[ChangeRecordOut]
    total: int


class ChangeAuthorOut(BaseModel):
    type: Literal["automatic", "user", "local", "unknown", "ai"]
    # Only for a RADIUS user.
    name: Optional[str] = None


class ConfigCommitOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    nas_id: Optional[int] = None
    nas_name: str
    commit: str
    committed_at: datetime
    first_change_at: datetime
    last_change_at: datetime
    time_source: Literal["syslog", "interval"]
    change_id: Optional[int] = None
    linked_by: Optional[str] = None
    # None: stored before authors were recorded (#359).
    authors: Optional[list[ChangeAuthorOut]] = None

    @field_validator("authors", mode="before")
    @classmethod
    def _stored_authors(cls, value):
        return json.loads(value) if isinstance(value, str) else value


class ConfigCommitList(BaseModel):
    items: list[ConfigCommitOut]
    total: int


class CommitLinkRequest(BaseModel):
    change_id: int


class ChangeReportWeek(BaseModel):
    # Monday, UTC.
    week_start: date
    total: int
    registered: int
    # None without changes.
    percent: Optional[float] = None


class ChangeReport(BaseModel):
    target_percent: int
    weeks: list[ChangeReportWeek]


# --- Device restarts (#362) ---


class DeviceRestartOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    # None: unregistered address, or the NAS was deleted.
    nas_id: Optional[int]
    nas_name: str
    nas_ip: str
    # UTC.
    restarted_at: datetime
    type: Literal["command", "cold_start"]
    username: Optional[str]
    message: str


class DeviceRestartList(BaseModel):
    items: list[DeviceRestartOut]
    total: int


class DeviceRestartCount(BaseModel):
    # None: restarts without a user (by_user).
    name: Optional[str]
    count: int


class DeviceRestartTypes(BaseModel):
    command: int
    cold_start: int


class DeviceRestartPeriod(BaseModel):
    # Monday or first day of the month, UTC.
    period_start: date
    total: int
    by_type: DeviceRestartTypes
    by_user: list[DeviceRestartCount]
    by_nas: list[DeviceRestartCount]


class DeviceRestartReport(BaseModel):
    periods: list[DeviceRestartPeriod]


# Compliance module (#273)
class ComplianceRuleIn(BaseModel):
    category_id: int
    # Oxidized model the rule is limited to; None: the whole category.
    model: Optional[str] = Field(default=None, max_length=32)
    name: str = Field(max_length=128)
    expect: Literal["present", "absent"]
    match: Literal["line", "pattern"]
    text: str = Field(max_length=255)
    enabled: bool = True

    @field_validator("model")
    @classmethod
    def _model_lowercase(cls, value: Optional[str]) -> Optional[str]:
        return (value or "").strip().lower() or None

    @field_validator("name")
    @classmethod
    def _name_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name is required")
        return value

    @field_validator("text")
    @classmethod
    def _one_line(cls, value: str) -> str:
        value = value.strip()
        if len(value.splitlines()) != 1:
            raise ValueError("text must be one line")
        return value

    @model_validator(mode="after")
    def _not_only_wildcards(self):
        if self.match == "pattern" and not self.text.replace("*", "").strip():
            raise ValueError("a pattern needs some text besides *")
        return self


class ComplianceRuleOut(BaseModel):
    id: int
    category_id: int
    category_name: str
    model: Optional[str] = None
    name: str
    expect: Literal["present", "absent"]
    match: Literal["line", "pattern"]
    text: str
    enabled: bool
    updated_by: str
    updated_at: datetime


class ComplianceExceptionIn(BaseModel):
    reason: str = Field(max_length=500)
    expires_at: datetime

    @field_validator("reason")
    @classmethod
    def _reason_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason is required")
        return value

    @field_validator("expires_at")
    @classmethod
    def _to_naive_utc(cls, value: datetime) -> datetime:
        # Stored as naive UTC; a value without offset is already UTC.
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


class ComplianceExceptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reason: str
    expires_at: datetime
    created_by: str
    created_at: datetime


class ComplianceViolationOut(BaseModel):
    rule_id: int
    name: str
    expect: Literal["present", "absent"]
    match: Literal["line", "pattern"]
    text: str
    # The forbidden line found; None when a required line is missing.
    line: Optional[str] = None
    since: datetime
    # The deviation is accepted and does not count.
    exception: Optional[ComplianceExceptionOut] = None


class ComplianceDeviceOut(BaseModel):
    nas_id: int
    nasname: str
    shortname: Optional[str] = None
    category_name: str
    model: Optional[str] = None
    status: Literal["drift", "outdated", "no_data", "pending", "compliant"]
    # The last backup is older than 24 h, whatever the status.
    outdated: bool
    rule_count: int
    last_success_at: Optional[datetime] = None
    commit: Optional[str] = None
    # None until the last backup is checked with the current rules.
    checked_at: Optional[datetime] = None
    violations: list[ComplianceViolationOut]


class ComplianceDeviceList(BaseModel):
    items: list[ComplianceDeviceOut]
    total: int
    counts: dict[str, int]


class ComplianceReportWeek(BaseModel):
    # Monday, UTC.
    week_start: date
    compliant: int
    drift: int
    # Without a recent backup, or not checked yet.
    unknown: int
    # Share of all of them that comply; None without data.
    percent: Optional[float] = None


class ComplianceReport(BaseModel):
    weeks: list[ComplianceReportWeek]
