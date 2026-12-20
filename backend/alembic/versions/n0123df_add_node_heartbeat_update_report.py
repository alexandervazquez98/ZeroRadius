"""add node_heartbeats.update_order_id / update_state (update agent report, #252)

Revision ID: n0123df
Revises: m0123de
Create Date: 2026-12-19 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "n0123df"
down_revision: Union[str, None] = "m0123de"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(bind) -> set[str]:
    return {c["name"] for c in inspect(bind).get_columns("node_heartbeats")}


def upgrade() -> None:
    # Nullable columns only: nodes on the previous release keep writing their
    # heartbeat without them (init.sql already has them on fresh installs).
    existing = _columns(op.get_bind())
    if "update_order_id" not in existing:
        op.add_column(
            "node_heartbeats", sa.Column("update_order_id", sa.Integer(), nullable=True)
        )
    if "update_state" not in existing:
        op.add_column(
            "node_heartbeats",
            sa.Column("update_state", sa.String(length=16), nullable=True),
        )


def downgrade() -> None:
    existing = _columns(op.get_bind())
    for name in ("update_state", "update_order_id"):
        if name in existing:
            op.drop_column("node_heartbeats", name)
