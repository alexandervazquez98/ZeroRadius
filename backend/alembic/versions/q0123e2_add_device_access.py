"""add credential_profiles and nas_management (device access module, #265)

Revision ID: q0123e2
Revises: p0123e1
Create Date: 2026-12-20 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "q0123e2"
down_revision: Union[str, None] = "p0123e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # New tables only: the FreeRADIUS nas table is not changed. init.sql
    # already creates them on fresh installs.
    tables = inspect(op.get_bind()).get_table_names()
    if "credential_profiles" not in tables:
        op.create_table(
            "credential_profiles",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("name", sa.String(length=64), nullable=False, unique=True),
            sa.Column("description", sa.String(length=255), nullable=True),
            sa.Column("username_enc", sa.Text(), nullable=False),
            sa.Column("password_enc", sa.Text(), nullable=False),
            sa.Column("enable_secret_enc", sa.Text(), nullable=True),
            sa.Column("updated_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("updated_by", sa.String(length=50), nullable=False),
        )
    if "nas_management" not in tables:
        op.create_table(
            "nas_management",
            sa.Column(
                "nas_id",
                sa.Integer(),
                sa.ForeignKey("nas.id", ondelete="CASCADE", name="fk_nas_management_nas"),
                primary_key=True,
                autoincrement=False,
            ),
            sa.Column("vendor", sa.String(length=32), nullable=False),
            sa.Column("model", sa.String(length=32), nullable=False),
            sa.Column("mgmt_ip", sa.String(length=45), nullable=True),
            sa.Column("protocol", sa.String(length=8), nullable=False, server_default="ssh"),
            sa.Column("port", sa.Integer(), nullable=True),
            sa.Column(
                "credential_profile_id",
                sa.Integer(),
                sa.ForeignKey(
                    "credential_profiles.id",
                    ondelete="RESTRICT",
                    name="fk_nas_management_profile",
                ),
                nullable=True,
            ),
            sa.Column("backup_enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("updated_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("updated_by", sa.String(length=50), nullable=False),
        )
        op.create_index(
            "idx_nas_management_profile", "nas_management", ["credential_profile_id"]
        )


def downgrade() -> None:
    tables = inspect(op.get_bind()).get_table_names()
    if "nas_management" in tables:
        op.drop_table("nas_management")
    if "credential_profiles" in tables:
        op.drop_table("credential_profiles")
