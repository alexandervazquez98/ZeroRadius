"""add node_name to radacct and radpostauth (HA node identity)

Revision ID: g0123d8
Revises: a1b2c3d8
Create Date: 2026-11-30 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "g0123d8"
down_revision: Union[str, None] = "a1b2c3d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("radacct", "radpostauth")


def _has_node_name(bind, table: str) -> bool:
    return "node_name" in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        if not _has_node_name(bind, table):  # init.sql already has it on fresh installs
            op.add_column(table, sa.Column("node_name", sa.String(length=64), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        if _has_node_name(bind, table):
            op.drop_column(table, "node_name")
