"""
Notifications router (#197): global notifications for admins.

Acknowledging is global: one admin marks a notification read for every admin,
and the panel shows who did it and when.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limiter import limiter
from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import AdminUser
from app.schemas.schemas import (
    NotificationAckAllResponse,
    NotificationListResponse,
    NotificationOut,
    NotificationUnreadCount,
)
from app.services import notifications as service

router = APIRouter(prefix="/notifications", tags=["notifications"])

ADMINS = (Role.ADMIN, Role.SUPERADMIN)


@router.get("", response_model=NotificationListResponse)
@limiter.limit("120/minute")
async def list_notifications(
    request: Request,
    unread: bool = False,
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Notifications, newest first; `unread=true` lists only unacknowledged ones."""
    items, total = await service.list_notifications(db, unread, skip, limit)
    return NotificationListResponse(items=items, total=total)


@router.get("/unread-count", response_model=NotificationUnreadCount)
@limiter.limit("120/minute")
async def unread_count(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Number of notifications nobody has acknowledged yet."""
    return NotificationUnreadCount(unread=await service.unread_count(db))


@router.post("/ack-all", response_model=NotificationAckAllResponse)
@limiter.limit("30/minute")
async def ack_all(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Mark every unread notification read for all admins."""
    return NotificationAckAllResponse(acked=await service.ack_all(db, current_user.username))


@router.post("/{notification_id}/ack", response_model=NotificationOut)
@limiter.limit("60/minute")
async def ack(
    request: Request,
    notification_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(*ADMINS),
):
    """Mark one notification read for all admins; the first acknowledgement is kept."""
    note = await service.ack(db, notification_id, current_user.username)
    if note is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    return note
