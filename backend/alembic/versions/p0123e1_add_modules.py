"""add modules (optional NetDevOps modules, #264)

Revision ID: p0123e1
Revises: o0123e0
Create Date: 2026-12-20 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "p0123e1"
down_revision: Union[str, None] = "o0123e0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # init.sql already creates the table on fresh installs. New, empty table:
    # a missing row means disabled, so every module starts off.
    if "modules" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "modules",
        sa.Column("key", sa.String(length=64), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_at", MySQLDATETIME(fsp=6), nullable=False),
        sa.Column("updated_by", sa.String(length=50), nullable=False),
    )


def downgrade() -> None:
    if "modules" in inspect(op.get_bind()).get_table_names():
        op.drop_table("modules")
