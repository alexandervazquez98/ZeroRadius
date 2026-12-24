"""add the device restarts detected on syslog ingestion (#362)

Revision ID: g0123f8
Revises: e0123f6
Create Date: 2026-12-24 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "g0123f8"
down_revision: Union[str, None] = "e0123f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "device_restarts"


def _has_table() -> bool:
    return TABLE in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    # init.sql already has it on fresh installs.
    if _has_table():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("nas_id", sa.Integer(), nullable=True),
        sa.Column("nas_name", sa.String(128), nullable=False),
        sa.Column("nas_ip", sa.String(45), nullable=False),
        sa.Column("restarted_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("username", sa.String(128), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["nas_id"], ["nas.id"], name="fk_device_restarts_nas", ondelete="SET NULL"),
        mysql_engine="InnoDB",
    )
    op.create_index("idx_device_restarts_restarted_at", TABLE, ["restarted_at"])


def downgrade() -> None:
    if _has_table():
        op.drop_table(TABLE)
