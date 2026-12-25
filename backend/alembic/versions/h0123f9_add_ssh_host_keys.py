"""add the SSH host keys of the NAS (#389)

Revision ID: h0123f9
Revises: g0123f8
Create Date: 2026-12-24 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "h0123f9"
down_revision: Union[str, None] = "g0123f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "nas_ssh_host_keys"


def _has_table() -> bool:
    return TABLE in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    # init.sql already has it on fresh installs.
    if _has_table():
        return
    op.create_table(
        TABLE,
        sa.Column("nas_id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("address", sa.String(255), nullable=False),
        sa.Column("key_type", sa.String(64), nullable=False),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("accepted_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("accepted_by", sa.String(50), nullable=False),
        sa.Column("pending_type", sa.String(64), nullable=True),
        sa.Column("pending_public_key", sa.Text(), nullable=True),
        sa.Column("pending_fingerprint", sa.String(64), nullable=True),
        sa.Column("pending_seen_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.ForeignKeyConstraint(["nas_id"], ["nas.id"], name="fk_nas_ssh_host_keys_nas", ondelete="CASCADE"),
        mysql_engine="InnoDB",
    )


def downgrade() -> None:
    if _has_table():
        op.drop_table(TABLE)
