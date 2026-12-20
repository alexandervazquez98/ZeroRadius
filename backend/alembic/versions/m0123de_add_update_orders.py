"""add update_orders, deployments and primary_health (replica update orders, #251)

Revision ID: m0123de
Revises: l0123dd
Create Date: 2026-12-19 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import DATETIME as MySQLDATETIME


# revision identifiers, used by Alembic.
revision: str = "m0123de"
down_revision: Union[str, None] = "l0123dd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # init.sql already creates the tables on fresh installs. New tables only:
    # no existing data is changed.
    existing = set(inspect(op.get_bind()).get_table_names())
    if "update_orders" not in existing:
        op.create_table(
            "update_orders",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("node_name", sa.String(length=64), nullable=False),
            sa.Column("version", sa.String(length=32), nullable=False),
            sa.Column("tag", sa.String(length=64), nullable=False),
            sa.Column("commit_sha", sa.String(length=40), nullable=False),
            sa.Column("authorized_by", sa.String(length=50), nullable=False),
            sa.Column("authorized_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("expires_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("state", sa.String(length=16), nullable=False),
            sa.Column("updated_at", MySQLDATETIME(fsp=6), nullable=False),
        )
        op.create_index("idx_update_orders_node_name", "update_orders", ["node_name"])
    if "deployments" not in existing:
        op.create_table(
            "deployments",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("node_name", sa.String(length=64), nullable=False),
            sa.Column("version", sa.String(length=32), nullable=False),
            sa.Column("tag", sa.String(length=64), nullable=False),
            sa.Column("commit_sha", sa.String(length=40), nullable=False),
            sa.Column("deployed_at", MySQLDATETIME(fsp=6), nullable=False),
            sa.Column("result", sa.String(length=16), nullable=False),
        )
        op.create_index("idx_deployments_version", "deployments", ["version"])
    if "primary_health" not in existing:
        op.create_table(
            "primary_health",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("version", sa.String(length=32), nullable=True),
            sa.Column("healthy_since", MySQLDATETIME(fsp=6), nullable=True),
            sa.Column("updated_at", MySQLDATETIME(fsp=6), nullable=False),
        )


def downgrade() -> None:
    existing = set(inspect(op.get_bind()).get_table_names())
    for table in ("primary_health", "deployments", "update_orders"):
        if table in existing:
            op.drop_table(table)
