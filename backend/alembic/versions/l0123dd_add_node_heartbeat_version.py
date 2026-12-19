"""add node_heartbeats.app_version (node version in the heartbeat, #249)

Revision ID: l0123dd
Revises: k0123dc
Create Date: 2026-12-19 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "l0123dd"
down_revision: Union[str, None] = "k0123dc"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(bind) -> set[str]:
    return {c["name"] for c in inspect(bind).get_columns("node_heartbeats")}


def upgrade() -> None:
    # Nullable column only: nodes on the previous release keep writing their
    # heartbeat without it (init.sql already has it on fresh installs).
    if "app_version" not in _columns(op.get_bind()):
        op.add_column(
            "node_heartbeats",
            sa.Column("app_version", sa.String(length=32), nullable=True),
        )


def downgrade() -> None:
    if "app_version" in _columns(op.get_bind()):
        op.drop_column("node_heartbeats", "app_version")
