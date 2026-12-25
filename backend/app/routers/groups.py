from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, update
from typing import Optional
from starlette.requests import Request
from app.db.session import get_db
from app.models.models import RadGroupCheck, RadGroupReply, RadUserGroup, AdminUser
from app.schemas.schemas import (
    RadGroupCheckCreate,
    RadGroupCheckOut,
    RadGroupReplyCreate,
    RadGroupReplyOut,
    RadUserGroupCreate,
)
from app.services.account_marks import members, refuse_ai_group, refuse_second_mark, reserved_group
from app.services.audit import log_audit, EventCode
from app.services.device_access import AI_ASSISTANT_GROUP, AI_ASSISTANT_PRIORITY
from app.services.macro_policies import (
    NAME_MAX,
    delete_macro_policies,
    macro_exists,
    macro_usage,
    move_macro_policies,
    refuse_emptying,
    refuse_inherited_name,
)
from app.services.vsa_guard import validate_vsa_vendor_consistency, check_high_privilege
from app.core.security import get_current_active_user
from app.core.rbac import require_roles, Role
from app.core.limiter import limiter

router = APIRouter(prefix="/groups", tags=["groups"])


# --- Group Policies (Reply) ---
@router.get("/reply", response_model=list[RadGroupReplyOut])
@limiter.limit("60/minute")
async def get_group_replies(
    request: Request,
    groupname: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    query = select(RadGroupReply)
    if groupname:
        query = query.where(RadGroupReply.groupname == groupname)
    result = await db.execute(query)
    return result.scalars().all()


@router.post("/reply", response_model=RadGroupReplyOut)
@limiter.limit("30/minute")
async def create_group_reply(
    request: Request,
    reply: RadGroupReplyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    # VSA validation: check vendor consistency if nas_vendor context is available
    # For create, attributes are individual — validate based on attribute prefix
    attrs = [{"name": reply.attribute, "value": reply.value}]

    # High-privilege guard: only superadmin can assign high-priv attributes
    if check_high_privilege(attrs):
        if getattr(current_user, "role", None) != Role.SUPERADMIN.value:
            raise HTTPException(
                status_code=403,
                detail="Assigning high-privilege attributes requires superadmin role.",
            )

    refuse_ai_group(reply.groupname)
    await refuse_inherited_name(db, reply.groupname)
    new_reply = RadGroupReply(**reply.model_dump())
    db.add(new_reply)
    await db.commit()
    await db.refresh(new_reply)
    await log_audit(
        db,
        current_user.username,
        "CREATE",
        "radgroupreply",
        reply.groupname,
        new_value=reply.model_dump(),
        event_code=EventCode.ADMIN_006,
    )
    return new_reply


@router.delete("/reply/{id}")
@limiter.limit("30/minute")
async def delete_group_reply(
    request: Request,
    id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    result = await db.execute(select(RadGroupReply).where(RadGroupReply.id == id))
    item = result.scalars().first()
    if not item:
        raise HTTPException(status_code=404, detail="Attribute not found")

    await refuse_emptying(db, item.groupname)
    old_data = {
        "groupname": item.groupname,
        "attribute": item.attribute,
        "op": item.op,
        "value": item.value,
    }
    await db.delete(item)
    await db.commit()
    await log_audit(
        db,
        current_user.username,
        "DELETE",
        "radgroupreply",
        item.groupname,
        old_value=old_data,
        event_code=EventCode.ADMIN_006,
    )
    return {"ok": True}


@router.put("/reply/{id}", response_model=RadGroupReplyOut)
@limiter.limit("30/minute")
async def update_group_reply(
    request: Request,
    id: int,
    reply: RadGroupReplyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    # VSA validation
    attrs = [{"name": reply.attribute, "value": reply.value}]
    if check_high_privilege(attrs):
        if getattr(current_user, "role", None) != Role.SUPERADMIN.value:
            raise HTTPException(
                status_code=403,
                detail="Assigning high-privilege attributes requires superadmin role.",
            )

    result = await db.execute(select(RadGroupReply).where(RadGroupReply.id == id))
    item = result.scalars().first()
    if not item:
        raise HTTPException(status_code=404, detail="Attribute not found")

    if reply.groupname.lower() != item.groupname.lower():
        raise HTTPException(status_code=422, detail="An attribute cannot be moved to another macro")

    old_data = {
        "groupname": item.groupname,
        "attribute": item.attribute,
        "op": item.op,
        "value": item.value,
    }

    item.attribute = reply.attribute
    item.op = reply.op
    item.value = reply.value

    await db.commit()
    await db.refresh(item)
    await log_audit(
        db,
        current_user.username,
        "UPDATE",
        "radgroupreply",
        reply.groupname,
        old_value=old_data,
        new_value=reply.model_dump(),
        event_code=EventCode.ADMIN_006,
    )
    return item


# --- Group Checks (Huntgroups) ---
@router.get("/check", response_model=list[RadGroupCheckOut])
@limiter.limit("60/minute")
async def get_group_checks(
    request: Request,
    groupname: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    query = select(RadGroupCheck)
    if groupname:
        query = query.where(RadGroupCheck.groupname == groupname)
    result = await db.execute(query)
    return result.scalars().all()


@router.post("/check", response_model=RadGroupCheckOut)
@limiter.limit("30/minute")
async def create_group_check(
    request: Request,
    check: RadGroupCheckCreate,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    refuse_ai_group(check.groupname)
    await refuse_inherited_name(db, check.groupname)
    new_check = RadGroupCheck(**check.model_dump())
    db.add(new_check)
    await db.commit()
    await db.refresh(new_check)
    await log_audit(
        db,
        current_user.username,
        "CREATE",
        "radgroupcheck",
        check.groupname,
        new_value=check.model_dump(),
        event_code=EventCode.ADMIN_004,
    )
    return new_check


@router.delete("/check/{id}")
@limiter.limit("30/minute")
async def delete_group_check(
    request: Request,
    id: int,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    result = await db.execute(select(RadGroupCheck).where(RadGroupCheck.id == id))
    item = result.scalars().first()
    if not item:
        raise HTTPException(status_code=404, detail="Attribute not found")

    await refuse_emptying(db, item.groupname)
    old_data = {
        "groupname": item.groupname,
        "attribute": item.attribute,
        "op": item.op,
        "value": item.value,
    }
    await db.delete(item)
    await db.commit()
    await log_audit(
        db,
        current_user.username,
        "DELETE",
        "radgroupcheck",
        item.groupname,
        old_value=old_data,
        event_code=EventCode.ADMIN_004,
    )
    return {"ok": True}


@router.put("/check/{id}", response_model=RadGroupCheckOut)
@limiter.limit("30/minute")
async def update_group_check(
    request: Request,
    id: int,
    check: RadGroupCheckCreate,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    result = await db.execute(select(RadGroupCheck).where(RadGroupCheck.id == id))
    item = result.scalars().first()
    if not item:
        raise HTTPException(status_code=404, detail="Attribute not found")

    if check.groupname.lower() != item.groupname.lower():
        raise HTTPException(status_code=422, detail="An attribute cannot be moved to another macro")

    old_data = {
        "groupname": item.groupname,
        "attribute": item.attribute,
        "op": item.op,
        "value": item.value,
    }

    item.attribute = check.attribute
    item.op = check.op
    item.value = check.value

    await db.commit()
    await db.refresh(item)
    await log_audit(
        db,
        current_user.username,
        "UPDATE",
        "radgroupcheck",
        check.groupname,
        old_value=old_data,
        new_value=check.model_dump(),
        event_code=EventCode.ADMIN_004,
    )
    return item


@router.get("/usage")
@limiter.limit("60/minute")
async def get_macro_usage(
    request: Request,
    groupname: str,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    """Users and access policies that depend on a macro (#330).

    ``token`` identifies this list: ``DELETE /groups/policy`` takes it as the
    confirmation, so it only deletes what was shown.
    """
    usage = await macro_usage(db, groupname)
    return {
        "groupname": groupname,
        "policies": len(usage.policies),
        "users": usage.users,
        "token": usage.token,
    }


@router.delete("/policy")
@limiter.limit("30/minute")
async def delete_entire_policy(
    request: Request,
    groupname: str,
    confirm: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    """Delete a macro together with the access policies that use it.

    A macro in use answers 409 unless ``confirm`` is the ``token`` of its
    current ``GET /groups/usage``. Only a superadmin deletes access policies,
    so an admin has to reassign them first.
    """
    if not groupname:
        raise HTTPException(status_code=400, detail="Groupname required")

    usage = await macro_usage(db, groupname, lock=True)
    if usage.policies and current_user.role != Role.SUPERADMIN.value:
        raise HTTPException(
            status_code=403,
            detail=(
                f"This macro is used by {usage.summary()}. Only a superadmin can delete access "
                "policies: assign another macro to them first."
            ),
        )
    if usage.in_use and confirm != usage.token:
        reason = (
            "The users of this macro changed since they were shown. It is now used"
            if confirm
            else "This macro is used"
        )
        raise HTTPException(
            status_code=409,
            detail=f"{reason} by {usage.summary()}, who would lose this access. Review them and confirm.",
        )

    deleted = await delete_macro_policies(db, current_user.username, usage)
    for model in (RadGroupCheck, RadGroupReply, RadUserGroup):
        await db.execute(delete(model).where(model.groupname == groupname))
    await log_audit(
        db,
        current_user.username,
        "DELETE",
        "policy",
        groupname,
        event_code=EventCode.ADMIN_004,
        commit=False,
    )
    await db.commit()
    return {"message": f"Policy {groupname} deleted", "deleted_policies": deleted}


# --- User Group Assignment ---
@router.post("/assign", response_model=RadUserGroupCreate)
@limiter.limit("30/minute")
async def assign_user_to_group(
    request: Request,
    assignment: RadUserGroupCreate,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    mark = reserved_group(assignment.groupname)
    if mark:
        assignment.groupname = mark
        if mark == AI_ASSISTANT_GROUP:
            # Set here so no caller can put it before a group that grants access.
            assignment.priority = AI_ASSISTANT_PRIORITY

    # Check if assignment exists
    result = await db.execute(
        select(RadUserGroup).where(
            RadUserGroup.username == assignment.username,
            RadUserGroup.groupname == assignment.groupname,
        )
    )
    existing = result.scalars().first()
    if existing:
        return existing
    if mark:
        await refuse_second_mark(db, assignment.username, mark)

    new_assign = RadUserGroup(**assignment.model_dump())
    db.add(new_assign)
    await db.commit()
    await log_audit(
        db,
        current_user.username,
        "ASSIGN",
        "radusergroup",
        assignment.username,
        new_value=assignment.model_dump(),
        event_code=EventCode.ADMIN_002,
    )
    return new_assign


@router.get("/list", response_model=list[RadUserGroupCreate])
@limiter.limit("60/minute")
async def get_all_groups_list(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    res_reply = await db.execute(select(RadGroupReply.groupname).distinct())
    res_check = await db.execute(select(RadGroupCheck.groupname).distinct())

    groups_reply = set(res_reply.scalars().all())
    groups_check = set(res_check.scalars().all())

    all_groups = sorted(list(groups_reply | groups_check))

    return [{"username": "", "groupname": g, "priority": 0} for g in all_groups if g]


# --- New Endpoints for User-Group Management ---
@router.get("/user/{username}", response_model=list[RadUserGroupCreate])
@limiter.limit("60/minute")
async def get_user_groups(
    request: Request,
    username: str,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    result = await db.execute(
        select(RadUserGroup).where(RadUserGroup.username == username)
    )
    return result.scalars().all()


@router.delete("/user/{username}/{groupname}")
@limiter.limit("30/minute")
async def remove_user_from_group(
    request: Request,
    username: str,
    groupname: str,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    result = await db.execute(
        select(RadUserGroup).where(
            RadUserGroup.username == username,
            RadUserGroup.groupname == groupname,
        )
    )
    item = result.scalars().first()
    if not item:
        raise HTTPException(status_code=404, detail="User group assignment not found")

    await db.delete(item)
    await db.commit()
    await log_audit(
        db,
        current_user.username,
        "DELETE",
        "radusergroup",
        username,
        old_value={"group": groupname},
        event_code=EventCode.ADMIN_002,
    )
    return {"ok": True, "message": f"User {username} removed from group {groupname}"}


@router.get("/members/{groupname}", response_model=list[RadUserGroupCreate])
@limiter.limit("60/minute")
async def get_group_members(
    request: Request,
    groupname: str,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    result = await db.execute(
        select(RadUserGroup).where(RadUserGroup.groupname == groupname)
    )
    return result.scalars().all()


# --- Group Management: Rename and Get by Name ---
@router.get("/by-name/{groupname}", response_model=None)
async def get_group_by_name(
    groupname: str,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    """Get all reply and check attributes for a specific group."""
    reply_result = await db.execute(
        select(RadGroupReply).where(RadGroupReply.groupname == groupname)
    )
    check_result = await db.execute(
        select(RadGroupCheck).where(RadGroupCheck.groupname == groupname)
    )

    replies = reply_result.scalars().all()
    checks = check_result.scalars().all()

    if not replies and not checks:
        raise HTTPException(status_code=404, detail="Group not found")

    return {
        "groupname": groupname,
        "replies": [
            {"id": r.id, "attribute": r.attribute, "op": r.op, "value": r.value}
            for r in replies
        ],
        "checks": [
            {"id": c.id, "attribute": c.attribute, "op": c.op, "value": c.value}
            for c in checks
        ],
    }


@router.put("/rename", response_model=None)
@limiter.limit("30/minute")
async def rename_group(
    request: Request,
    old_groupname: str,
    new_groupname: str,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN, Role.ADMIN),
):
    """Rename a macro with its attributes, members and access policies (#330)."""
    new_groupname = new_groupname.strip()
    if not new_groupname or not old_groupname:
        raise HTTPException(status_code=400, detail="Group names required")
    if len(new_groupname) > NAME_MAX:
        raise HTTPException(status_code=422, detail=f"The name cannot exceed {NAME_MAX} characters")

    mark = reserved_group(new_groupname)
    if mark and new_groupname.lower() != old_groupname.strip().lower():
        # A rename moves attributes and members: neither may slip past the marks.
        refuse_ai_group(new_groupname)
        for username in await members(db, old_groupname):
            await refuse_second_mark(db, username, mark)

    usage = await macro_usage(db, old_groupname)
    if not usage.in_use and not await macro_exists(db, old_groupname):
        raise HTTPException(status_code=404, detail="Group not found")

    # MariaDB compares names without case or trailing spaces: "Core" -> "core" is the same macro.
    if new_groupname.lower() != old_groupname.strip().lower() and (
        await macro_exists(db, new_groupname) or (await macro_usage(db, new_groupname)).in_use
    ):
        raise HTTPException(
            status_code=409,
            detail=f"The name '{new_groupname}' is already used by another macro, its members or access policies",
        )

    moved = 0
    if new_groupname != old_groupname:
        moved = await move_macro_policies(db, current_user.username, old_groupname, new_groupname)
        for model in (RadGroupReply, RadGroupCheck, RadUserGroup):
            await db.execute(
                update(model).where(model.groupname == old_groupname).values(groupname=new_groupname)
            )
        await log_audit(
            db,
            current_user.username,
            "RENAME",
            "group",
            old_groupname,
            old_value={"old_name": old_groupname},
            new_value={"new_name": new_groupname},
            event_code=EventCode.ADMIN_006,
            commit=False,
        )
        await db.commit()

    return {
        "ok": True,
        "message": f"Group renamed from {old_groupname} to {new_groupname}",
        "moved_policies": moved,
    }
