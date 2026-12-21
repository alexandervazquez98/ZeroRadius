"""add nas_local_accounts and credential_rotation_jobs (credential rotation, #270)

Revision ID: u0123e6
Revises: t0123e5
Create Date: 2026-12-21 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "u0123e6"
down_revision: Union[str, None] = "t0123e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # New tables only. init.sql already creates them on fresh installs.
    tables = inspect(op.get_bind()).get_table_names()
    if "nas_local_accounts" not in tables:
        op.create_table(
            "nas_local_accounts",
            sa.Column(
                "nas_id", sa.Integer(), sa.ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True
            ),
            sa.Column("username_enc", sa.String(length=512), nullable=True),
            sa.Column("password_enc", sa.String(length=512), nullable=True),
            sa.Column("retiring_username_enc", sa.String(length=512), nullable=True),
            sa.Column("pending_username_enc", sa.String(length=512), nullable=True),
            sa.Column("pending_password_enc", sa.String(length=512), nullable=True),
            sa.Column("state", sa.String(length=16), nullable=False, server_default="none"),
            sa.Column("generation", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_rotated_at", MySQLDATETIME(fsp=6), nullable=True),
            sa.Column("first_revealed_at", MySQLDATETIME(fsp=6), nullable=True),
            sa.Column("rotate_due_at", MySQLDATETIME(fsp=6), nullable=True),
            sa.Column("last_error", sa.String(length=255), nullable=True),
            sa.Column("created_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("updated_at", MySQLDATETIME(fsp=6), nullable=False),
        )
        op.create_index("idx_nas_local_accounts_due", "nas_local_accounts", ["rotate_due_at"])
    if "credential_rotation_jobs" not in tables:
        op.create_table(
            "credential_rotation_jobs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("kind", sa.String(length=10), nullable=False),
            sa.Column("scope", sa.String(length=10), nullable=False),
            sa.Column("category_id", sa.Integer(), nullable=True),
            sa.Column("nas_ids", sa.JSON(), nullable=False),
            sa.Column("rate_seconds", sa.Integer(), nullable=False, server_default="30"),
            sa.Column("state", sa.String(length=10), nullable=False),
            sa.Column("results", sa.JSON(), nullable=True),
            sa.Column("requested_by", sa.String(length=50), nullable=False),
            sa.Column("dry_run_job_id", sa.Integer(), nullable=True, unique=True),
            sa.Column("error", sa.String(length=255), nullable=True),
            sa.Column("created_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("started_at", MySQLDATETIME(fsp=6), nullable=True),
            sa.Column("finished_at", MySQLDATETIME(fsp=6), nullable=True),
        )
        op.create_index("idx_credential_rotation_jobs_state", "credential_rotation_jobs", ["state"])


def downgrade() -> None:
    tables = inspect(op.get_bind()).get_table_names()
    for table in ("credential_rotation_jobs", "nas_local_accounts"):
        if table in tables:
            op.drop_table(table)
