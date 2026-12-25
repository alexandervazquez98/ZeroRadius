from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import StreamingResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, and_, not_
from starlette.requests import Request
from app.db.session import get_db
from app.models.models import AppAuditLog, AdminUser, RadPostAuth, RadUserGroup
from app.schemas.schemas import AuditLogOut, RadPostAuthOut, SIEMEvent
from app.core.rbac import require_roles, Role
from app.core.security import get_current_active_user
from app.core.limiter import limiter
from app.routers.device_access import contains
from app.services.audit import REDACTED, log_audit, EventCode
from app.services.device_access import AI_ASSISTANT_GROUP, SERVICE_ACCOUNT_GROUP
from typing import Literal, Optional
from datetime import datetime, timezone
import json
import csv
import io

router = APIRouter(prefix="/audit", tags=["audit"])

# Every field the page shows. Never RadPostAuth.pass_: it can hold what the user typed.
ACCESS_COLUMNS = (
    RadPostAuth.username,
    RadPostAuth.reply,
    RadPostAuth.nas_ip_address,
    RadPostAuth.nas_identifier,
    RadPostAuth.calling_station_id,
    RadPostAuth.called_station_id,
    RadPostAuth.reply_message,
    RadPostAuth.event_source,
    RadPostAuth.node_name,
)
ADMIN_COLUMNS = (
    AppAuditLog.admin_user,
    AppAuditLog.action,
    AppAuditLog.table_affected,
    AppAuditLog.target_user,
)


def _value_contains(q: str, column):
    """Search inside a stored JSON value, where accents and quotes are escaped."""
    # Entries older than #101 can hold a password: it must not be found by guessing.
    hidden = and_(column.ilike('%-Password%"value"%'), not_(column.contains(f'"value": "{REDACTED}"')))
    texts = {q, json.dumps(q)[1:-1]}
    return and_(or_(*(match for text in texts for match in contains(text, (column,)))), not_(hidden))


def _between(column, start: Optional[datetime], end: Optional[datetime]) -> list:
    """Date conditions. Records are stored in UTC without an offset."""
    start, end = (
        d.astimezone(timezone.utc).replace(tzinfo=None) if d and d.tzinfo else d for d in (start, end)
    )
    if start and end and end < start:
        raise HTTPException(status_code=422, detail="end_date must be after start_date.")
    return [*([column >= start] if start else []), *([column <= end] if end else [])]


@router.get("/admin", response_model=list[AuditLogOut])
@limiter.limit("60/minute")
async def get_admin_audit_logs(
    request: Request,
    skip: int = 0,
    limit: int = 50,
    search: Optional[str] = Query(default=None, max_length=100),
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.AUDITOR, Role.ADMIN, Role.SUPERADMIN),
):
    """List administrative action logs."""
    limit = min(limit, 100)
    stmt = select(AppAuditLog).order_by(AppAuditLog.timestamp.desc())

    filters = _between(AppAuditLog.timestamp, start_date, end_date)
    if search and (text := search.strip()):
        filters.append(or_(
            *contains(text, ADMIN_COLUMNS),
            _value_contains(text, AppAuditLog.old_value),
            _value_contains(text, AppAuditLog.new_value),
        ))
    stmt = stmt.where(*filters)

    result = await db.execute(stmt.offset(skip).limit(limit))
    return result.scalars().all()


@router.get("/access", response_model=list[RadPostAuthOut])
@limiter.limit("60/minute")
async def get_access_logs(
    request: Request,
    skip: int = 0,
    limit: int = 50,
    search: Optional[str] = Query(default=None, max_length=100),
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    nas_ip: Optional[str] = None,
    accounts: Optional[Literal["people", "service", "ai"]] = None,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    """List RADIUS authentication attempts (Access-Accept/Reject) with NAS traceability.

    ``accounts`` keeps the logins of service accounts (#344), of AI assistants
    (#395), or of everyone else (``people``).
    """
    limit = min(limit, 100)
    stmt = select(RadPostAuth).order_by(RadPostAuth.authdate.desc())

    filters = _between(RadPostAuth.authdate, start_date, end_date)
    if search and (text := search.strip()):
        filters.append(or_(*contains(text, ACCESS_COLUMNS)))
    if nas_ip and (text := nas_ip.strip()):
        filters.extend(contains(text, (RadPostAuth.nas_ip_address,)))
    if accounts:
        # Compared by the database, as RADIUS does when it reads the groups of a user.
        is_service, is_ai = (
            RadPostAuth.username.in_(select(RadUserGroup.username).where(RadUserGroup.groupname == group))
            for group in (SERVICE_ACCOUNT_GROUP, AI_ASSISTANT_GROUP)
        )
        # One list per login: a service account wins if both marks exist.
        wanted = {
            "service": (is_service,),
            "ai": (is_ai, ~is_service),
            "people": (~is_service, ~is_ai),
        }
        filters.extend(wanted[accounts])

    stmt = stmt.where(*filters)

    result = await db.execute(stmt.offset(skip).limit(limit))
    return result.scalars().all()


@router.get("/export")
@limiter.limit("20/minute")
async def export_audit_siem(
    request: Request,
    format: str = Query("json", pattern="^(json|csv)$"),
    from_date: Optional[str] = Query(None, alias="from"),
    to_date: Optional[str] = Query(None, alias="to"),
    event_type: Optional[str] = Query(None, pattern="^(AUTH|ACCT|ADMIN)?$"),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.AUDITOR, Role.ADMIN, Role.SUPERADMIN),
):
    """
    SIEM export endpoint — returns audit logs in JSON or CSV format.
    Requires auditor, admin, or superadmin role.
    Logs ADMIN-008 event on each call.
    """
    stmt = select(AppAuditLog).order_by(AppAuditLog.timestamp.desc())

    # Date filtering
    if from_date:
        try:
            dt_from = datetime.fromisoformat(from_date)
            stmt = stmt.where(AppAuditLog.timestamp >= dt_from)
        except ValueError:
            raise HTTPException(
                status_code=422, detail="Invalid 'from' date format. Use ISO 8601."
            )

    if to_date:
        try:
            dt_to = datetime.fromisoformat(to_date)
            stmt = stmt.where(AppAuditLog.timestamp <= dt_to)
        except ValueError:
            raise HTTPException(
                status_code=422, detail="Invalid 'to' date format. Use ISO 8601."
            )

    # Event type filter (prefix match on action)
    if event_type:
        stmt = stmt.where(AppAuditLog.action.ilike(f"%{event_type}%"))

    result = await db.execute(stmt)
    records = result.scalars().all()

    # Log ADMIN-008 audit export event
    await log_audit(
        db,
        admin_user=current_user.username,
        action=f"SIEM export ({format}, {len(records)} records)",
        table_affected="app_audit_log",
        target_user=None,
        event_code=EventCode.ADMIN_008,
    )

    # Build SIEM events
    siem_events = [
        {
            "event_id": r.id,
            "timestamp_utc": r.timestamp.isoformat() if r.timestamp else None,
            "identity": {
                "admin_user": r.admin_user,
                "target_user": r.target_user,
            },
            "action": r.action,
            "table_affected": r.table_affected,
            "authorization_result": None,
            "old_value": json.loads(r.old_value) if r.old_value else None,
            "new_value": json.loads(r.new_value) if r.new_value else None,
        }
        for r in records
    ]

    if format == "csv":
        output = io.StringIO()
        writer = csv.DictWriter(
            output,
            fieldnames=[
                "event_id",
                "timestamp_utc",
                "admin_user",
                "target_user",
                "action",
                "table_affected",
            ],
        )
        writer.writeheader()
        for ev in siem_events:
            writer.writerow(
                {
                    "event_id": ev["event_id"],
                    "timestamp_utc": ev["timestamp_utc"],
                    "admin_user": ev["identity"]["admin_user"],
                    "target_user": ev["identity"]["target_user"],
                    "action": ev["action"],
                    "table_affected": ev["table_affected"],
                }
            )
        csv_content = output.getvalue()
        return StreamingResponse(
            iter([csv_content]),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=audit_export.csv"},
        )

    # JSON response: stream for large datasets, regular for small
    if len(siem_events) >= 1000:

        def generate():
            yield "["
            for i, ev in enumerate(siem_events):
                yield json.dumps(ev)
                if i < len(siem_events) - 1:
                    yield ","
            yield "]"

        return StreamingResponse(generate(), media_type="application/json")

    return JSONResponse(content=siem_events)
