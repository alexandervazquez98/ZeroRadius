"""add compliance rules and results (#273)

Revision ID: i0123fa
Revises: h0123f9
Create Date: 2026-12-23 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "i0123fa"
down_revision: Union[str, None] = "h0123f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UTC = mysql.DATETIME(fsp=6)


def upgrade() -> None:
    # New tables only; init.sql already has them on fresh installs.
    existing = set(inspect(op.get_bind()).get_table_names())
    if "compliance_rules" not in existing:
        op.create_table(
            "compliance_rules",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("category_id", sa.Integer(), nullable=False),
            sa.Column("model", sa.String(32), nullable=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("expect", sa.String(16), nullable=False),
            sa.Column("match", sa.String(16), nullable=False),
            sa.Column("text", sa.String(255), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("updated_by", sa.String(50), nullable=False),
            sa.Column("updated_at", UTC, nullable=False),
            sa.Index("ix_compliance_rules_category_id", "category_id"),
            sa.ForeignKeyConstraint(
                ["category_id"], ["nas_categories.id"], name="fk_compliance_rules_category", ondelete="CASCADE"
            ),
            mysql_engine="InnoDB",
        )
    if "compliance_results" not in existing:
        op.create_table(
            "compliance_results",
            sa.Column("nas_id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("commit", sa.String(64), nullable=False),
            sa.Column("rules_hash", sa.String(64), nullable=False),
            sa.Column("checked_at", UTC, nullable=False),
            sa.Column("notified", sa.Boolean(), nullable=False),
            sa.ForeignKeyConstraint(
                ["nas_id"], ["nas.id"], name="fk_compliance_results_nas", ondelete="CASCADE"
            ),
            mysql_engine="InnoDB",
        )
    if "compliance_violations" not in existing:
        op.create_table(
            "compliance_violations",
            sa.Column("nas_id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("rule_id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("line", sa.String(255), nullable=True),
            sa.Column("since", UTC, nullable=False),
            sa.Index("ix_compliance_violations_rule_id", "rule_id"),
            sa.ForeignKeyConstraint(
                ["nas_id"], ["nas.id"], name="fk_compliance_violations_nas", ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["rule_id"], ["compliance_rules.id"], name="fk_compliance_violations_rule", ondelete="CASCADE"
            ),
            mysql_engine="InnoDB",
        )
    if "compliance_exceptions" not in existing:
        op.create_table(
            "compliance_exceptions",
            sa.Column("nas_id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("rule_id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("expires_at", UTC, nullable=False),
            sa.Column("created_by", sa.String(50), nullable=False),
            sa.Column("created_at", UTC, nullable=False),
            sa.Index("ix_compliance_exceptions_rule_id", "rule_id"),
            sa.ForeignKeyConstraint(
                ["nas_id"], ["nas.id"], name="fk_compliance_exceptions_nas", ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["rule_id"], ["compliance_rules.id"], name="fk_compliance_exceptions_rule", ondelete="CASCADE"
            ),
            mysql_engine="InnoDB",
        )
    if "compliance_daily" not in existing:
        op.create_table(
            "compliance_daily",
            sa.Column("day", sa.Date(), primary_key=True),
            sa.Column("compliant", sa.Integer(), nullable=False),
            sa.Column("drift", sa.Integer(), nullable=False),
            sa.Column("unknown", sa.Integer(), nullable=False),
            mysql_engine="InnoDB",
        )


def downgrade() -> None:
    existing = set(inspect(op.get_bind()).get_table_names())
    for table in (
        "compliance_exceptions", "compliance_violations", "compliance_results", "compliance_daily", "compliance_rules",
    ):
        if table in existing:
            op.drop_table(table)
