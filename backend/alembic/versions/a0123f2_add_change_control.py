"""add change records and config commits (#272)

Revision ID: a0123f2
Revises: z0123f1
Create Date: 2026-12-23 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "a0123f2"
down_revision: Union[str, None] = "z0123f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UTC = mysql.DATETIME(fsp=6)


def _has_column() -> bool:
    return "previous_success_at" in {
        c["name"] for c in inspect(op.get_bind()).get_columns("nas_backup_status")
    }


def upgrade() -> None:
    # New tables and a nullable column; init.sql already has them on fresh installs.
    existing = set(inspect(op.get_bind()).get_table_names())
    if not _has_column():
        op.add_column("nas_backup_status", sa.Column("previous_success_at", UTC, nullable=True))
    if "change_records" not in existing:
        op.create_table(
            "change_records",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("type", sa.String(16), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("ticket", sa.String(64), nullable=True),
            sa.Column("window_start", UTC, nullable=False),
            sa.Column("window_end", UTC, nullable=False),
            sa.Column("created_by", sa.String(50), nullable=False),
            sa.Column("created_at", UTC, nullable=False),
            sa.Column("cancelled_by", sa.String(50), nullable=True),
            sa.Column("cancelled_at", UTC, nullable=True),
            mysql_engine="InnoDB",
        )
    if "change_record_nas" not in existing:
        op.create_table(
            "change_record_nas",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("change_id", sa.Integer(), nullable=False),
            sa.Column("nas_id", sa.Integer(), nullable=True),
            sa.Column("nas_name", sa.String(128), nullable=False),
            sa.UniqueConstraint("change_id", "nas_id", name="uq_change_record_nas"),
            sa.Index("ix_change_record_nas_nas_id", "nas_id"),
            sa.ForeignKeyConstraint(
                ["change_id"], ["change_records.id"], name="fk_change_record_nas_change", ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(["nas_id"], ["nas.id"], name="fk_change_record_nas_nas", ondelete="SET NULL"),
            mysql_engine="InnoDB",
        )
    if "config_commits" not in existing:
        op.create_table(
            "config_commits",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("nas_id", sa.Integer(), nullable=True),
            sa.Column("nas_name", sa.String(128), nullable=False),
            sa.Column("commit", sa.String(64), nullable=False),
            sa.Column("committed_at", UTC, nullable=False),
            sa.Column("first_change_at", UTC, nullable=False),
            sa.Column("last_change_at", UTC, nullable=False),
            sa.Column("time_source", sa.String(16), nullable=False),
            sa.Column("change_id", sa.Integer(), nullable=True),
            sa.Column("linked_by", sa.String(50), nullable=True),
            sa.UniqueConstraint("nas_id", "commit", name="uq_config_commits_nas_commit"),
            sa.Index("idx_config_commits_committed_at", "committed_at"),
            sa.Index("ix_config_commits_change_id", "change_id"),
            sa.ForeignKeyConstraint(["nas_id"], ["nas.id"], name="fk_config_commits_nas", ondelete="SET NULL"),
            sa.ForeignKeyConstraint(
                ["change_id"], ["change_records.id"], name="fk_config_commits_change", ondelete="SET NULL"
            ),
            mysql_engine="InnoDB",
        )


def downgrade() -> None:
    existing = set(inspect(op.get_bind()).get_table_names())
    for table in ("config_commits", "change_record_nas", "change_records"):
        if table in existing:
            op.drop_table(table)
    if _has_column():
        op.drop_column("nas_backup_status", "previous_success_at")
