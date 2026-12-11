"""merge heads: node heartbeats (HA tracker) and policy placeholder cleanup (main)

Both h0123d9 and i0123da revise g0123d8, so merging main into the HA tracker
left two Alembic heads and `alembic upgrade head` refused to run. This revision
only joins the two branches; it changes no schema or data.

Revision ID: j0123db
Revises: h0123d9, i0123da
Create Date: 2026-12-10 00:00:00.000000

"""

from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = "j0123db"
down_revision: Union[str, Sequence[str], None] = ("h0123d9", "i0123da")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
