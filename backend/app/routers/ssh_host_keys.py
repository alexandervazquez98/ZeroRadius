"""
SSH host keys for Oxidized (#389).

Oxidized asks for the stored key type before it connects and reports the key
the device offered before it authenticates. The backend decides.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.models.models import Nas
from app.routers.config_backup import _require_oxidized
from app.services import oxidized, ssh_host_keys
from app.services.modules import require_module

internal = APIRouter(
    prefix="/internal/oxidized/host-keys",
    tags=["config-backup"],
    include_in_schema=False,
    dependencies=[require_module("config_backup"), Depends(_require_oxidized)],
)


async def _nas(db: AsyncSession, node: str) -> Nas:
    nas_id = oxidized.nas_id_of(node)
    nas = await db.get(Nas, nas_id) if nas_id is not None else None
    if nas is None:
        raise HTTPException(status_code=404, detail="Unknown node")
    return nas


@internal.get("")
async def stored_key(node: str = Query(...), db: AsyncSession = Depends(get_db)):
    row = await ssh_host_keys.stored(db, (await _nas(db, node)).id)
    return {"key_type": row.key_type if row else None}


@internal.post("")
async def offered_key(
    node: str = Form(...),
    key_type: str = Form(..., max_length=64),
    public_key: str = Form(..., max_length=8192),
    db: AsyncSession = Depends(get_db),
):
    nas = await _nas(db, node)
    try:
        decision = await ssh_host_keys.offered(db, nas, key_type, public_key)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    await db.commit()
    return {"trusted": decision.trusted, "reason": decision.reason}
