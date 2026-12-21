"""
Modules router (#264): list the optional modules and let a superadmin enable
or disable them. Every change is written to the admin audit log.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limiter import limiter
from app.core.rbac import Role, require_roles
from app.core.security import get_current_active_user
from app.db.session import get_db
from app.models.models import AdminUser, Module
from app.schemas.schemas import ModuleOut, ModuleToggle
from app.services.audit import log_audit
from app.services.modules import MODULES, enabled_keys, toggle_problem
from app.services.update_orders import naive_utc

router = APIRouter(prefix="/modules", tags=["modules"])


def _out(key: str, enabled: bool) -> ModuleOut:
    info = MODULES[key]
    return ModuleOut(key=key, name=info.name, description=info.description, enabled=enabled)


@router.get("", response_model=list[ModuleOut])
@limiter.limit("120/minute")
async def list_modules(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = Depends(get_current_active_user),
):
    """Every optional module and whether it is enabled. Any signed-in user:
    the panel uses it to hide the pages of disabled modules."""
    enabled = await enabled_keys(db)
    return [_out(key, key in enabled) for key in MODULES]


@router.put("/{key}", response_model=ModuleOut)
@limiter.limit("30/minute")
async def set_module(
    request: Request,
    key: str,
    body: ModuleToggle,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.SUPERADMIN),
):
    """Enable or disable a module. Superadmin only; audited with old and new state."""
    if key not in MODULES:
        raise HTTPException(status_code=404, detail="Module not found")
    # End the token lookup's read transaction so the locked read below sees
    # the latest committed state (MariaDB REPEATABLE READ).
    await db.commit()
    # Lock every module row: a toggle checks the others' state (requirements),
    # so two toggles must not interleave.
    await db.execute(select(Module).with_for_update())
    row = await db.get(Module, key, with_for_update=True)
    old = bool(row and row.enabled)
    if body.enabled != old:
        problem = toggle_problem(key, body.enabled, await enabled_keys(db))
        if problem:
            await db.rollback()
            raise HTTPException(status_code=409, detail=problem)
    if row is None:
        row = Module(key=key)
        db.add(row)
    row.enabled = body.enabled
    row.updated_at = naive_utc()
    row.updated_by = current_user.username
    await log_audit(
        db,
        admin_user=current_user.username,
        action="module_enable" if body.enabled else "module_disable",
        table_affected="modules",
        target_user=key,
        old_value={"enabled": old},
        new_value={"enabled": body.enabled},
        commit=False,
    )
    try:
        await db.commit()
    except IntegrityError:
        # Another superadmin created the row at the same moment.
        await db.rollback()
        raise HTTPException(status_code=409, detail="The module was changed concurrently; retry")
    return _out(key, body.enabled)
