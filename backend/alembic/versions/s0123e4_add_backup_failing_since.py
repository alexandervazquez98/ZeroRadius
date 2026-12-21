"""add nas_backup_status.failing_since (config backup notifications, #269)

Revision ID: s0123e4
Revises: r0123e3
Create Date: 2026-12-20 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "s0123e4"
down_revision: Union[str, None] = "r0123e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns() -> set[str]:
    return {c["name"] for c in inspect(op.get_bind()).get_columns("nas_backup_status")}


def upgrade() -> None:
    # New nullable column only. init.sql already has it on fresh installs.
    if "failing_since" not in _columns():
        op.add_column(
            "nas_backup_status",
            sa.Column("failing_since", MySQLDATETIME(fsp=6), nullable=True),
        )


def downgrade() -> None:
    if "failing_since" in _columns():
        op.drop_column("nas_backup_status", "failing_since")
