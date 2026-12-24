"""add the authors of a configuration change (#359)

Revision ID: f0123f7
Revises: e0123f6
Create Date: 2026-12-24 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "f0123f7"
down_revision: Union[str, None] = "e0123f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "config_commits"
COLUMN = "authors"


def _has_column() -> bool:
    return COLUMN in {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    # New nullable column only; init.sql already has it on fresh installs.
    # Changes stored before have no authors: they are not backfilled.
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column(TABLE, COLUMN)
