"""add nas_secret_rotations and credential_rotation_jobs.target (RADIUS secret rotation, #271)

Revision ID: v0123e7
Revises: u0123e6
Create Date: 2026-12-21 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "v0123e7"
down_revision: Union[str, None] = "u0123e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Guarded: init.sql already creates both on fresh installs.
    inspector = inspect(op.get_bind())
    tables = inspector.get_table_names()
    if "credential_rotation_jobs" in tables:
        columns = {c["name"] for c in inspector.get_columns("credential_rotation_jobs")}
        if "target" not in columns:
            op.add_column(
                "credential_rotation_jobs",
                sa.Column("target", sa.String(length=16), nullable=False, server_default="local_account"),
            )
    if "nas_secret_rotations" not in tables:
        op.create_table(
            "nas_secret_rotations",
            sa.Column(
                "nas_id", sa.Integer(), sa.ForeignKey("nas.id", ondelete="CASCADE"), primary_key=True
            ),
            sa.Column("pending_secret_enc", sa.String(length=512), nullable=True),
            sa.Column("previous_secret_enc", sa.String(length=512), nullable=True),
            sa.Column("state", sa.String(length=16), nullable=False, server_default="none"),
            sa.Column("last_rotated_at", MySQLDATETIME(fsp=6), nullable=True),
            sa.Column("last_error", sa.String(length=255), nullable=True),
            sa.Column("created_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("updated_at", MySQLDATETIME(fsp=6), nullable=False),
        )


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if "nas_secret_rotations" in inspector.get_table_names():
        op.drop_table("nas_secret_rotations")
    if "credential_rotation_jobs" in inspector.get_table_names():
        columns = {c["name"] for c in inspector.get_columns("credential_rotation_jobs")}
        if "target" in columns:
            op.drop_column("credential_rotation_jobs", "target")
