"""add credential_profiles.source (password from a RADIUS user, #303)

Revision ID: w0123e8
Revises: v0123e7
Create Date: 2026-12-22 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "w0123e8"
down_revision: Union[str, None] = "v0123e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns() -> set[str]:
    inspector = inspect(op.get_bind())
    if "credential_profiles" not in inspector.get_table_names():
        return set()
    return {c["name"] for c in inspector.get_columns("credential_profiles")}


def upgrade() -> None:
    # Guarded: init.sql already creates it on fresh installs.
    columns = _columns()
    if columns and "source" not in columns:
        op.add_column(
            "credential_profiles",
            sa.Column("source", sa.String(length=16), nullable=False, server_default="vault"),
        )


def downgrade() -> None:
    # RADIUS profiles stay with an empty stored password. Switch them to a stored
    # one first: see docs/netdevops/credential-vault.md.
    if "source" in _columns():
        op.drop_column("credential_profiles", "source")
