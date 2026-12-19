"""add notifications (global notifications, #197)

Revision ID: k0123dc
Revises: j0123db
Create Date: 2026-12-16 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "k0123dc"
down_revision: Union[str, None] = "j0123db"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # init.sql already creates the table on fresh installs. New table only:
    # no existing data is changed.
    if "notifications" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "created_at",
            MySQLDATETIME(fsp=6),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
        ),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("dedup_key", sa.String(length=191), nullable=False, unique=True),
        sa.Column("acked_at", MySQLDATETIME(fsp=6), nullable=True),
        sa.Column("acked_by", sa.String(length=50), nullable=True),
    )
    op.create_index("idx_notifications_acked_at", "notifications", ["acked_at"])


def downgrade() -> None:
    if "notifications" in inspect(op.get_bind()).get_table_names():
        op.drop_table("notifications")
