"""add automation_runs (automation engine, #274)

Revision ID: t0123e5
Revises: s0123e4
Create Date: 2026-12-21 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME, MEDIUMTEXT


# revision identifiers, used by Alembic.
revision: str = "t0123e5"
down_revision: Union[str, None] = "s0123e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # New table only. init.sql already creates it on fresh installs.
    if "automation_runs" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "automation_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("run_uuid", sa.String(length=36), nullable=False),
        sa.Column("playbook", sa.String(length=64), nullable=False),
        sa.Column("purpose", sa.String(length=200), nullable=False),
        sa.Column("requested_by", sa.String(length=50), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("target_nas_ids", sa.JSON(), nullable=False),
        sa.Column("host_results", sa.JSON(), nullable=True),
        sa.Column("output", MEDIUMTEXT(), nullable=True),
        sa.Column("error", sa.String(length=255), nullable=True),
        sa.Column("created_at", MySQLDATETIME(fsp=6), nullable=False),
        sa.Column("started_at", MySQLDATETIME(fsp=6), nullable=True),
        sa.Column("finished_at", MySQLDATETIME(fsp=6), nullable=True),
        sa.UniqueConstraint("run_uuid", name="uq_automation_runs_uuid"),
    )
    op.create_index("idx_automation_runs_state", "automation_runs", ["state"])


def downgrade() -> None:
    if "automation_runs" in inspect(op.get_bind()).get_table_names():
        op.drop_table("automation_runs")
