"""add checkpoints of change records (#357)

Revision ID: c0123f4
Revises: a0123f2
Create Date: 2026-12-23 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "c0123f4"
down_revision: Union[str, None] = "a0123f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UTC = mysql.DATETIME(fsp=6)


def _exists() -> bool:
    return "change_checkpoints" in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    # init.sql already has the table on fresh installs.
    if _exists():
        return
    op.create_table(
        "change_checkpoints",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("change_nas_id", sa.Integer(), nullable=False),
        sa.Column("phase", sa.String(8), nullable=False),
        sa.Column("state", sa.String(8), nullable=False),
        sa.Column("requested_by", sa.String(50), nullable=False),
        sa.Column("requested_at", UTC, nullable=False),
        sa.Column("finished_at", UTC, nullable=True),
        sa.Column("commit", sa.String(64), nullable=True),
        sa.Column("error", sa.String(255), nullable=True),
        sa.Column("run", sa.String(32), nullable=True),
        sa.UniqueConstraint("change_nas_id", "phase", name="uq_change_checkpoints_nas_phase"),
        sa.ForeignKeyConstraint(
            ["change_nas_id"], ["change_record_nas.id"], name="fk_change_checkpoints_nas", ondelete="CASCADE"
        ),
        mysql_engine="InnoDB",
    )


def downgrade() -> None:
    if _exists():
        op.drop_table("change_checkpoints")
