"""add nas_backup_status (config backup module, #266)

Revision ID: r0123e3
Revises: q0123e2
Create Date: 2026-12-20 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "r0123e3"
down_revision: Union[str, None] = "q0123e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # New table only. init.sql already creates it on fresh installs.
    if "nas_backup_status" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "nas_backup_status",
        sa.Column(
            "nas_id",
            sa.Integer(),
            sa.ForeignKey("nas.id", ondelete="CASCADE", name="fk_nas_backup_status_nas"),
            primary_key=True,
            autoincrement=False,
        ),
        sa.Column("last_status", sa.String(length=16), nullable=True),
        sa.Column("last_attempt_at", MySQLDATETIME(fsp=6), nullable=True),
        sa.Column("last_success_at", MySQLDATETIME(fsp=6), nullable=True),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        sa.Column("last_commit", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    if "nas_backup_status" in inspect(op.get_bind()).get_table_names():
        op.drop_table("nas_backup_status")
