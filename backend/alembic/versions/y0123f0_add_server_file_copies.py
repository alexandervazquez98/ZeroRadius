"""add server_file_keys, server_file_copies and server_file_chunks (#335)

Revision ID: y0123f0
Revises: x0123e9
Create Date: 2026-12-23 06:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "y0123f0"
down_revision: Union[str, None] = "x0123e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # New tables only. init.sql already has them on fresh installs.
    tables = set(inspect(op.get_bind()).get_table_names())
    if "server_file_keys" not in tables:
        op.create_table(
            "server_file_keys",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("certificate", sa.Text, nullable=False),
            sa.Column("fingerprint", sa.String(16), nullable=False),
            sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
            sa.Column("created_by", sa.String(64), nullable=False),
            mysql_engine="InnoDB",
        )
    if "server_file_copies" not in tables:
        op.create_table(
            "server_file_copies",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("key_id", sa.Integer, nullable=False),
            sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
            sa.Column("node_name", sa.String(64), nullable=False),
            sa.Column("size_bytes", sa.BigInteger, nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.ForeignKeyConstraint(
                ["key_id"], ["server_file_keys.id"], name="fk_server_file_copies_key"
            ),
            mysql_engine="InnoDB",
        )
    if "server_file_chunks" not in tables:
        op.create_table(
            "server_file_chunks",
            sa.Column("copy_id", sa.Integer, primary_key=True, autoincrement=False),
            sa.Column("seq", sa.Integer, primary_key=True, autoincrement=False),
            sa.Column("data", mysql.MEDIUMBLOB, nullable=False),
            sa.ForeignKeyConstraint(
                ["copy_id"], ["server_file_copies.id"],
                name="fk_server_file_chunks_copy", ondelete="CASCADE",
            ),
            mysql_engine="InnoDB",
        )


def downgrade() -> None:
    tables = set(inspect(op.get_bind()).get_table_names())
    for name in ("server_file_chunks", "server_file_copies", "server_file_keys"):
        if name in tables:
            op.drop_table(name)
