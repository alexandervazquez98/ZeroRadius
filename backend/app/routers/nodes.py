"""
Nodes router (#158): read-only view of the HA nodes and their last heartbeat.
Topology changes are never made from the panel.
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limiter import limiter
from app.core.rbac import Role, require_roles
from app.db.session import get_db
from app.models.models import AdminUser
from app.schemas.schemas import NodesResponse
from app.services.node_status import list_nodes

router = APIRouter(prefix="/nodes", tags=["nodes"])


@router.get("", response_model=NodesResponse)
@limiter.limit("60/minute")
async def get_nodes(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: AdminUser = require_roles(Role.ADMIN, Role.SUPERADMIN),
):
    """
    One entry per node that sent a heartbeat, with `status` (green / yellow /
    red) and `reasons`, plus the thresholds used. Requires admin or superadmin.
    """
    return await list_nodes(db)
