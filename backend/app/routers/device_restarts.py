"""
Device restarts report (#362): list, weekly and monthly totals and CSV export.

Every panel role reads it, as the Syslog page allows.
"""

from __future__ import annotations

import csv
import datetime
import io
from collections import Counter
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_active_user
from app.db.session import get_db
from app.models.models import DeviceRestart
from app.routers.syslog import SYSLOG_EXPORT_MAX_ROWS, _csv_safe, _like_literal, _utc_naive
from app.schemas.schemas import DeviceRestartList, DeviceRestartReport
from app.services.update_orders import naive_utc

router = APIRouter(
    prefix="/device-restarts",
    tags=["device-restarts"],
    dependencies=[Depends(get_current_active_user)],
)

EXPORT_COLUMNS = ["restarted_at_utc", "nas_name", "nas_ip", "type", "user", "message"]
NEWEST_FIRST = (DeviceRestart.restarted_at.desc(), DeviceRestart.id.desc())


def _filters(
    start_date: Optional[datetime.datetime] = Query(default=None),
    end_date: Optional[datetime.datetime] = Query(default=None),
    nas: Optional[str] = Query(default=None, max_length=128),
    user: Optional[str] = Query(default=None, max_length=128),
    type: Optional[Literal["command", "cold_start"]] = Query(default=None),
) -> list:
    """WHERE clauses shared by the list and the export. ``nas`` matches part of
    the name or the address, ``user`` part of the user name."""
    filters = []
    if start_date:
        filters.append(DeviceRestart.restarted_at >= _utc_naive(start_date))
    if end_date:
        filters.append(DeviceRestart.restarted_at <= _utc_naive(end_date))
    if nas:
        like = f"%{_like_literal(nas)}%"
        filters.append(or_(
            DeviceRestart.nas_name.ilike(like, escape="\\"),
            DeviceRestart.nas_ip.ilike(like, escape="\\"),
        ))
    if user:
        filters.append(DeviceRestart.username.ilike(f"%{_like_literal(user)}%", escape="\\"))
    if type:
        filters.append(DeviceRestart.type == type)
    return filters


@router.get("", response_model=DeviceRestartList)
async def list_restarts(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    filters: list = Depends(_filters),
    db: AsyncSession = Depends(get_db),
):
    """Restarts, newest first."""
    total = await db.scalar(select(func.count()).select_from(DeviceRestart).where(*filters))
    items = (
        await db.execute(
            select(DeviceRestart).where(*filters).order_by(*NEWEST_FIRST).offset(skip).limit(limit)
        )
    ).scalars().all()
    return {"items": items, "total": total}


def _period_start(day: datetime.date, period: str) -> datetime.date:
    if period == "week":
        return day - datetime.timedelta(days=day.weekday())
    return day.replace(day=1)


def _counts(counter: Counter) -> list[dict]:
    ordered = sorted(counter.items(), key=lambda item: (-item[1], item[0] or ""))
    return [{"name": name, "count": count} for name, count in ordered]


@router.get("/report", response_model=DeviceRestartReport)
async def restart_report(
    period: Literal["week", "month"] = "week",
    periods: int = Query(12, ge=1, le=53),
    db: AsyncSession = Depends(get_db),
):
    """Totals per week (Monday 00:00 UTC) or calendar month (UTC), current first.
    A restart without a user counts under a null name."""
    starts = [_period_start(naive_utc().date(), period)]
    while len(starts) < periods:
        starts.append(_period_start(starts[-1] - datetime.timedelta(days=1), period))
    totals = {start: (Counter(), Counter(), Counter()) for start in starts}
    rows = await db.execute(
        select(
            DeviceRestart.restarted_at, DeviceRestart.type, DeviceRestart.username, DeviceRestart.nas_name
        ).where(DeviceRestart.restarted_at >= datetime.datetime.combine(starts[-1], datetime.time()))
    )
    for at, kind, user, nas_name in rows:
        counters = totals.get(_period_start(at.date(), period))
        if counters:  # a device clock ahead of the server is outside the report
            for counter, key in zip(counters, (kind, user, nas_name)):
                counter[key] += 1
    return {
        "periods": [
            {
                "period_start": start,
                "total": sum(by_type.values()),
                "by_type": {"command": by_type["command"], "cold_start": by_type["cold_start"]},
                "by_user": _counts(by_user),
                "by_nas": _counts(by_nas),
            }
            for start, (by_type, by_user, by_nas) in totals.items()
        ]
    }


@router.get("/export")
async def export_restarts(filters: list = Depends(_filters), db: AsyncSession = Depends(get_db)):
    """The restarts that match the list filters as CSV, newest first, capped like
    the syslog export."""
    rows = (
        await db.execute(
            select(DeviceRestart).where(*filters).order_by(*NEWEST_FIRST).limit(SYSLOG_EXPORT_MAX_ROWS + 1)
        )
    ).scalars().all()
    truncated = len(rows) > SYSLOG_EXPORT_MAX_ROWS
    rows = rows[:SYSLOG_EXPORT_MAX_ROWS]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(EXPORT_COLUMNS)
    for r in rows:
        writer.writerow([
            r.restarted_at.isoformat(), _csv_safe(r.nas_name), _csv_safe(r.nas_ip), r.type,
            _csv_safe(r.username or ""), _csv_safe(r.message),
        ])

    filename = f"device_restarts_{naive_utc():%Y%m%dT%H%M%S}.csv"
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "X-Export-Truncated": "true" if truncated else "false",
            "X-Export-Row-Count": str(len(rows)),
        },
    )
