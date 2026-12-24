"""add the dictionaries changed in the panel and their report per node (#378)

Revision ID: e0123f6
Revises: d0123f5
Create Date: 2026-12-24 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "e0123f6"
down_revision: Union[str, None] = "d0123f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> list[str]:
    return inspect(op.get_bind()).get_table_names()


def _has_report() -> bool:
    columns = inspect(op.get_bind()).get_columns("node_heartbeats")
    return any(c["name"] == "dictionary_report" for c in columns)


def upgrade() -> None:
    # init.sql already has both on fresh installs.
    if "radius_dictionaries" not in _tables():
        op.create_table(
            "radius_dictionaries",
            sa.Column("filename", mysql.VARCHAR(255, charset="utf8mb4", collation="utf8mb4_bin"), primary_key=True),
            sa.Column("content", mysql.MEDIUMTEXT(charset="utf8mb4"), nullable=True),
            sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
            mysql_engine="InnoDB",
        )
    if not _has_report():
        op.add_column("node_heartbeats", sa.Column("dictionary_report", sa.String(32), nullable=True))


def downgrade() -> None:
    if _has_report():
        op.drop_column("node_heartbeats", "dictionary_report")
    if "radius_dictionaries" in _tables():
        op.drop_table("radius_dictionaries")
