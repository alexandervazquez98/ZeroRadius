"""add deployments.replica_incompatible (staged CD schema compatibility, #253)

Revision ID: o0123e0
Revises: n0123df
Create Date: 2026-12-19 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "o0123e0"
down_revision: Union[str, None] = "n0123df"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(bind) -> set[str]:
    return {c["name"] for c in inspect(bind).get_columns("deployments")}


def upgrade() -> None:
    # Nullable and additive (expand only): the previous release never reads it.
    if "replica_incompatible" not in _columns(op.get_bind()):
        op.add_column(
            "deployments",
            sa.Column("replica_incompatible", sa.String(length=255), nullable=True),
        )


def downgrade() -> None:
    if "replica_incompatible" in _columns(op.get_bind()):
        op.drop_column("deployments", "replica_incompatible")
