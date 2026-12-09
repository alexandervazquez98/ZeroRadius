"""remove the 'Created via UI' policy placeholder where it is redundant (#151)

Revision ID: i0123da
Revises: g0123d8
Create Date: 2026-12-09 00:00:00.000000

The RADIUS Policies page used to insert ``Description := 'Created via UI'``
into radgroupreply so a new policy existed (a policy only exists while it has
rows in radgroupreply or radgroupcheck). The UI no longer writes it.

Only exact placeholder rows are removed, and only from policies that have at
least one other attribute. A policy whose only row is the placeholder keeps
it, so it does not disappear from the policy list while users may still be
assigned to it in radusergroup.

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "i0123da"
down_revision: Union[str, None] = "g0123d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_IS_PLACEHOLDER = (
    "attribute = 'Description' AND op = ':=' AND value = 'Created via UI'"
)

# The derived table (``AS keep``) lets MySQL/MariaDB read radgroupreply while
# deleting from it.
CLEANUP_SQL = f"""
DELETE FROM radgroupreply
WHERE {_IS_PLACEHOLDER}
  AND groupname IN (
    SELECT groupname FROM (
      SELECT groupname FROM radgroupreply WHERE NOT ({_IS_PLACEHOLDER})
      UNION
      SELECT groupname FROM radgroupcheck
    ) AS keep
  )
"""


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if not {"radgroupreply", "radgroupcheck"} <= tables:
        return
    op.execute(CLEANUP_SQL)


def downgrade() -> None:
    # The removed rows carried no RADIUS meaning; nothing to restore.
    pass
