"""add node_heartbeats.backup_report (backups of each node, #335)

Revision ID: x0123e9
Revises: w0123e8
Create Date: 2026-12-23 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "x0123e9"
down_revision: Union[str, None] = "w0123e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns() -> set[str]:
    return {c["name"] for c in inspect(op.get_bind()).get_columns("node_heartbeats")}


def upgrade() -> None:
    # New nullable column only. init.sql already has it on fresh installs.
    if "backup_report" not in _columns():
        op.add_column(
            "node_heartbeats", sa.Column("backup_report", sa.String(length=128), nullable=True)
        )


def downgrade() -> None:
    if "backup_report" in _columns():
        op.drop_column("node_heartbeats", "backup_report")
