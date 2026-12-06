"""add node_heartbeats and ha_beacon (HA node heartbeat, #158)

Revision ID: h0123d9
Revises: g0123d8
Create Date: 2026-12-05 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "h0123d9"
down_revision: Union[str, None] = "g0123d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, table: str) -> bool:
    return table in inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    # init.sql already creates both tables on fresh installs.
    if not _has_table(bind, "node_heartbeats"):
        op.create_table(
            "node_heartbeats",
            sa.Column("node_name", sa.String(length=64), primary_key=True),
            sa.Column("node_role", sa.String(length=16), nullable=False),
            sa.Column("sent_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("received_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("first_seen_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("replication_lag_seconds", sa.Integer(), nullable=True),
            sa.Column("queue_backlog", sa.Integer(), nullable=True),
            sa.Column("status_server", sa.String(length=16), nullable=False),
        )
    if not _has_table(bind, "ha_beacon"):
        op.create_table(
            "ha_beacon",
            sa.Column(
                "id", sa.Integer(), primary_key=True, autoincrement=False
            ),
            sa.Column("beat_at", MySQLDATETIME(fsp=6), nullable=False),
        )


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("ha_beacon", "node_heartbeats"):
        if _has_table(bind, table):
            op.drop_table(table)
