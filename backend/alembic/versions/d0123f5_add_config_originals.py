"""add the encrypted original configurations (#370)

Revision ID: d0123f5
Revises: c0123f4
Create Date: 2026-12-23 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "d0123f5"
down_revision: Union[str, None] = "c0123f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UTC = mysql.DATETIME(fsp=6)


def _exists() -> bool:
    return "config_originals" in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    # init.sql already has the table on fresh installs.
    if _exists():
        return
    op.create_table(
        "config_originals",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("nas_id", sa.Integer(), nullable=False),
        sa.Column("content_enc", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("stored_at", UTC, nullable=False),
        sa.Column("last_seen_at", UTC, nullable=False),
        sa.Index("idx_config_originals_nas", "nas_id", "id"),
        sa.ForeignKeyConstraint(["nas_id"], ["nas.id"], name="fk_config_originals_nas", ondelete="CASCADE"),
        mysql_engine="InnoDB",
    )


def downgrade() -> None:
    if _exists():
        op.drop_table("config_originals")
