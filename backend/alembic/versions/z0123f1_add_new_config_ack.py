"""add the date and the acknowledgement of the last configuration (#342)

Revision ID: z0123f1
Revises: y0123f0
Create Date: 2026-12-23 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = "z0123f1"
down_revision: Union[str, None] = "y0123f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "nas_backup_status"
COLUMNS = {
    "last_commit_at": mysql.DATETIME(fsp=6),
    "acked_commit": sa.String(length=64),
    "acked_by": sa.String(length=50),
    "acked_at": mysql.DATETIME(fsp=6),
}


def _columns() -> set[str]:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    # New nullable columns only; init.sql already has them on fresh installs.
    # Commits stored before have no date, so they are not shown as new.
    existing = _columns()
    for name, type_ in COLUMNS.items():
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    existing = _columns()
    for name in COLUMNS:
        if name in existing:
            op.drop_column(TABLE, name)
