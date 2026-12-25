from pydantic import BaseModel
from fastapi import APIRouter, Depends, Query, HTTPException, Header
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, or_, func
from app.db.session import get_db
from app.models.models import Nas, SyslogEvent
from app.core.security import get_current_active_user
from app.models.models import AdminUser
from app.services import config_change, device_restarts
from typing import Optional, List
from datetime import datetime, timedelta, timezone
import asyncio
import base64
import binascii
import csv
import io
import ipaddress
import logging
import os

router = APIRouter(prefix="/syslog", tags=["syslog"])
logger = logging.getLogger(__name__)

SYSLOG_API_KEY = os.getenv("SYSLOG_API_KEY", "")
_INGEST_LOCK = asyncio.Lock()
# The list endpoint never reads more than this window, so a query stays
# bounded however large syslog_events grows (#136).
SYSLOG_QUERY_MAX_HOURS = int(os.getenv("SYSLOG_QUERY_MAX_HOURS", "8"))
# A selective device filter may cover a wider window (#205): a full device IP,
# or a NAS name that resolves to at most SYSLOG_QUERY_FILTERED_MAX_NAS NAS. A
# partial IP prefix ("10.") is not selective: the (device_ip, received_at)
# index cannot bound a LIKE range by date, so it scanned every retained month.
# The message filter (ILIKE '%text%') cannot use an index and keeps the 8 h limit.
SYSLOG_QUERY_FILTERED_MAX_HOURS = int(os.getenv("SYSLOG_QUERY_FILTERED_MAX_HOURS", "168"))
SYSLOG_QUERY_FILTERED_MAX_NAS = 50
# Upper bound on rows in one CSV export; the file is built in memory.
SYSLOG_EXPORT_MAX_ROWS = int(os.getenv("SYSLOG_EXPORT_MAX_ROWS", "50000"))
EXPORT_COLUMNS = [
    "received_at_utc", "device_ip", "nas_name", "facility", "severity",
    "program", "message", "hash",
]


def _utc_naive(value: Optional[datetime]) -> Optional[datetime]:
    """received_at is stored as naive UTC; drop any offset after converting."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def max_range_hours(device_filtered: bool) -> int:
    """Longest window allowed: wider when the query is narrowed to some devices."""
    if device_filtered:
        return max(SYSLOG_QUERY_MAX_HOURS, SYSLOG_QUERY_FILTERED_MAX_HOURS)
    return SYSLOG_QUERY_MAX_HOURS


def _is_full_ip(text: Optional[str]) -> bool:
    try:
        ipaddress.ip_address((text or "").strip())
        return True
    except ValueError:
        return False


def is_device_filtered(device_ip: Optional[str], nas_ips: Optional[List[str]]) -> bool:
    """True when the filters narrow the query enough for the wider window."""
    if _is_full_ip(device_ip):
        return True
    return nas_ips is not None and len(nas_ips) <= SYSLOG_QUERY_FILTERED_MAX_NAS


def resolve_window(
    start: Optional[datetime],
    end: Optional[datetime],
    now: datetime,
    device_filtered: bool = False,
):
    """Return the (start, end) window to query.

    Omitted dates default to a SYSLOG_QUERY_MAX_HOURS span; an explicit range may
    be up to max_range_hours(device_filtered) long.
    """
    span = timedelta(hours=SYSLOG_QUERY_MAX_HOURS)
    limit = max_range_hours(device_filtered)
    if start is None and end is None:
        end = now
    if start is None:
        start = end - span
    if end is None:
        end = start + span
    if end < start:
        raise HTTPException(status_code=422, detail="end_date must be after start_date.")
    if end - start > timedelta(hours=limit):
        suffix = " when filtering by device IP or NAS name" if device_filtered else ""
        raise HTTPException(
            status_code=422,
            detail=f"The time range cannot exceed {limit} hours{suffix}.",
        )
    return start, end


def encode_cursor(event) -> str:
    raw = f"{event.received_at.isoformat()}|{event.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str):
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        stamp, _, event_id = base64.urlsafe_b64decode(padded).decode().partition("|")
        return datetime.fromisoformat(stamp), int(event_id)
    except (ValueError, UnicodeDecodeError, binascii.Error):
        raise HTTPException(status_code=422, detail="Invalid cursor.")


async def _nas_names(db: AsyncSession, ips) -> dict:
    """Map each device IP to its registered NAS shortname, in one query."""
    if not ips:
        return {}
    rows = await db.execute(
        select(Nas.nasname, Nas.shortname).where(Nas.nasname.in_(ips)).order_by(Nas.id)
    )
    names = {}
    for nasname, shortname in rows:
        if shortname:
            names.setdefault(nasname, shortname)
    return names


async def _nas_ips(db: AsyncSession, nas_name: Optional[str]) -> Optional[List[str]]:
    """IPs (nasname) of the NAS whose shortname contains nas_name, or None if unset.

    Syslog events do not store the NAS name; it is resolved from the nas table,
    so only events from registered NAS can match a name filter.
    """
    if not nas_name:
        return None
    rows = await db.execute(
        select(Nas.nasname).where(
            Nas.shortname.ilike(f"%{_like_literal(nas_name)}%", escape="\\")
        )
    )
    return sorted({ip for (ip,) in rows})


def _like_literal(text: str) -> str:
    """Escape LIKE wildcards so user input matches literally."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _event_filters(start, end, device_ip, message, severity, facility, nas_ips=None) -> list:
    """WHERE clauses shared by the list and the export, so both match the same rows."""
    filters = [SyslogEvent.received_at >= start, SyslogEvent.received_at <= end]
    if _is_full_ip(device_ip):
        # A full address means one device: an exact match lets the index bound
        # the date range too, which the 7-day window relies on (#205).
        filters.append(SyslogEvent.device_ip == device_ip.strip())
    elif device_ip:
        # Prefix match ("192.168" matches "192.168.1.50"); can use the
        # (device_ip, received_at) index, unlike ILIKE, which wraps LOWER().
        filters.append(SyslogEvent.device_ip.like(f"{_like_literal(device_ip)}%", escape="\\"))
    if nas_ips is not None:
        # An empty list means no NAS matched: in_([]) is always false.
        filters.append(SyslogEvent.device_ip.in_(nas_ips))
    if message:
        filters.append(SyslogEvent.message.ilike(f"%{_like_literal(message)}%", escape="\\"))
    if severity is not None:
        filters.append(SyslogEvent.severity == severity)
    if facility is not None:
        filters.append(SyslogEvent.facility == facility)
    return filters


def _csv_safe(value):
    """Neutralize spreadsheet formulas: device messages are untrusted input."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


class SyslogEventIn(BaseModel):
    received_at: datetime
    device_ip: str
    facility: Optional[int] = None
    severity: Optional[int] = None
    program: Optional[str] = None
    message: str


class SyslogEventOut(BaseModel):
    id: int
    received_at: datetime
    device_ip: str
    facility: Optional[int]
    severity: Optional[int]
    program: Optional[str]
    message: str
    previous_hash: Optional[str]
    hash: Optional[str]
    # Shortname of the registered NAS whose nasname equals device_ip (#187).
    nas_name: Optional[str] = None

    class Config:
        from_attributes = True


class SyslogListResponse(BaseModel):
    events: List[SyslogEventOut]
    has_more: bool
    # Events matching the filters in the whole window (not just this page).
    total: int
    next_cursor: Optional[str]
    start_date: datetime
    end_date: datetime
    # Span used when start_date and end_date are omitted.
    default_range_hours: int
    # Longest window allowed for this request's filters.
    max_range_hours: int
    # Longest window allowed with a device_ip or nas_name filter (#205).
    filtered_max_range_hours: int


class NasSyslogStatusOut(BaseModel):
    id: int
    nasname: str
    shortname: Optional[str]
    last_seen: Optional[datetime]
    silent: bool


class NasSyslogStatusResponse(BaseModel):
    threshold_hours: int
    total: int
    silent_count: int
    reporting_count: int
    devices: List[NasSyslogStatusOut]


@router.get("/nas-status", response_model=NasSyslogStatusResponse)
async def get_nas_syslog_status_endpoint(
    hours: Optional[int] = Query(default=None, ge=1, le=720),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    """
    Report which registered NAS have not sent syslog within the threshold.
    Threshold defaults to SYSLOG_SILENT_HOURS (24 h); `hours` overrides it.
    """
    from app.services.syslog_nas_status import get_nas_syslog_status

    return await get_nas_syslog_status(db, hours)


@router.post("/ingest", status_code=201, response_model=dict)
async def ingest_syslog_events(
    events: List[SyslogEventIn],
    db: AsyncSession = Depends(get_db),
    x_api_key: Optional[str] = Header(None, alias="x-api-key"),
):
    """
    Bulk ingest syslog events from rsyslog.
    Accepts a JSON array of syslog events and bulk inserts them.
    Hash chain is calculated by the background worker.
    Can use x-api-key header for authentication (optional, falls back to session auth).
    """
    if SYSLOG_API_KEY and x_api_key != SYSLOG_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid API key")

    if not events:
        raise HTTPException(status_code=400, detail="No events provided")

    mappings = []
    for event in events:
        mappings.append(
            {
                "received_at": event.received_at,
                "device_ip": event.device_ip,
                "facility": event.facility,
                "severity": event.severity,
                "program": event.program,
                "message": event.message,
            }
        )

    # One batch at a time: the hash chain is verified by id adjacency, so ids
    # must be committed in increasing order even when several sites forward
    # at once (#156). The backend runs a single process, so a process lock is
    # enough.
    async with _INGEST_LOCK:
        await db.run_sync(
            lambda sync_db: sync_db.execute(SyslogEvent.__table__.insert(), mappings)
        )
        await db.commit()

    logger.debug("Ingested %d syslog events", len(mappings))
    # Config backup on change (#267). Never fails the ingest: the events are
    # already stored.
    try:
        await config_change.handle_ingested(db, events)
    except Exception as exc:
        logger.warning("Config change detection failed: %s", exc)
    # Restart detection (#362), on its own: neither failure stops the other.
    try:
        await device_restarts.handle_ingested(db, events)
    except Exception as exc:
        logger.warning("Device restart detection failed: %s", exc)
    return {"ingested": len(mappings)}


@router.get("", response_model=SyslogListResponse)
async def get_syslog_events(
    limit: int = Query(default=50, ge=1, le=500),
    cursor: Optional[str] = Query(default=None, max_length=200),
    start_date: Optional[datetime] = Query(default=None, alias="start_date"),
    end_date: Optional[datetime] = Query(default=None, alias="end_date"),
    device_ip: Optional[str] = Query(default=None, max_length=45),
    nas_name: Optional[str] = Query(default=None, max_length=64),
    message: Optional[str] = Query(default=None, max_length=500),
    severity: Optional[int] = Query(default=None, ge=0, le=7),
    facility: Optional[int] = Query(default=None, ge=0, le=23),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    """
    List syslog events newest first within a time window.

    The window defaults to the last SYSLOG_QUERY_MAX_HOURS (8) hours and can
    never be longer, unless `device_ip` is a full IP address or `nas_name`
    matches at most SYSLOG_QUERY_FILTERED_MAX_NAS (50) NAS: then it may be up
    to SYSLOG_QUERY_FILTERED_MAX_HOURS (168) hours (#205). `nas_name` matches
    registered NAS shortnames (case-insensitive substring). Pages are keyset-paginated: pass `next_cursor` from the
    previous response as `cursor`. `total` counts the matching events in the
    window; the bounded window keeps that count cheap (#136).
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    nas_ips = await _nas_ips(db, nas_name)
    device_filtered = is_device_filtered(device_ip, nas_ips)
    start, end = resolve_window(_utc_naive(start_date), _utc_naive(end_date), now, device_filtered)

    filters = _event_filters(start, end, device_ip, message, severity, facility, nas_ips)
    total = (
        await db.execute(select(func.count()).select_from(SyslogEvent).where(and_(*filters)))
    ).scalar_one()
    if cursor:
        cursor_at, cursor_id = decode_cursor(cursor)
        filters.append(
            or_(
                SyslogEvent.received_at < cursor_at,
                and_(SyslogEvent.received_at == cursor_at, SyslogEvent.id < cursor_id),
            )
        )

    stmt = (
        select(SyslogEvent)
        .where(and_(*filters))
        .order_by(SyslogEvent.received_at.desc(), SyslogEvent.id.desc())
        .limit(limit + 1)
    )
    rows = (await db.execute(stmt)).scalars().all()
    has_more = len(rows) > limit
    events = rows[:limit]
    names = await _nas_names(db, {e.device_ip for e in events})
    out = []
    for e in events:
        item = SyslogEventOut.model_validate(e)
        item.nas_name = names.get(e.device_ip)
        out.append(item)

    return {
        "events": out,
        "has_more": has_more,
        "total": total,
        "next_cursor": encode_cursor(events[-1]) if has_more else None,
        "start_date": start,
        "end_date": end,
        "default_range_hours": SYSLOG_QUERY_MAX_HOURS,
        "max_range_hours": max_range_hours(device_filtered),
        "filtered_max_range_hours": max_range_hours(True),
    }


@router.get("/export")
async def export_syslog_events(
    start_date: Optional[datetime] = Query(default=None),
    end_date: Optional[datetime] = Query(default=None),
    device_ip: Optional[str] = Query(default=None, max_length=45),
    nas_name: Optional[str] = Query(default=None, max_length=64),
    message: Optional[str] = Query(default=None, max_length=500),
    severity: Optional[int] = Query(default=None, ge=0, le=7),
    facility: Optional[int] = Query(default=None, ge=0, le=23),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    """
    Download, as CSV, every event that matches the same filters and window as
    GET /syslog, newest first. At most SYSLOG_EXPORT_MAX_ROWS rows; when more
    match, the file holds the newest ones and `X-Export-Truncated` is `true`.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    nas_ips = await _nas_ips(db, nas_name)
    device_filtered = is_device_filtered(device_ip, nas_ips)
    start, end = resolve_window(_utc_naive(start_date), _utc_naive(end_date), now, device_filtered)
    filters = _event_filters(start, end, device_ip, message, severity, facility, nas_ips)

    stmt = (
        select(SyslogEvent)
        .where(and_(*filters))
        .order_by(SyslogEvent.received_at.desc(), SyslogEvent.id.desc())
        .limit(SYSLOG_EXPORT_MAX_ROWS + 1)
    )
    rows = (await db.execute(stmt)).scalars().all()
    truncated = len(rows) > SYSLOG_EXPORT_MAX_ROWS
    rows = rows[:SYSLOG_EXPORT_MAX_ROWS]
    names = await _nas_names(db, {e.device_ip for e in rows})

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(EXPORT_COLUMNS)
    for e in rows:
        writer.writerow([
            e.received_at.isoformat(),
            e.device_ip,
            _csv_safe(names.get(e.device_ip) or ""),
            "" if e.facility is None else e.facility,
            "" if e.severity is None else e.severity,
            _csv_safe(e.program or ""),
            _csv_safe(e.message),
            e.hash or "",
        ])

    filename = f"syslog_{start:%Y%m%dT%H%M%S}_{end:%Y%m%dT%H%M%S}.csv"
    # Starlette appends "; charset=utf-8" to text/* media types itself.
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "X-Export-Truncated": "true" if truncated else "false",
            "X-Export-Row-Count": str(len(rows)),
        },
    )
