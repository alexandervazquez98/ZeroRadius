"""Migration that removes the 'Created via UI' placeholder policies got (#151).

The UI used to insert `Description := 'Created via UI'` into radgroupreply so a
new policy existed. The placeholder is removed only where the policy has other
attributes; a policy whose only row is the placeholder keeps it, so it does not
vanish from the policy list while users may still be assigned to it.
"""

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "i0123da_remove_policy_placeholder.py"
)

PLACEHOLDER = ("Description", ":=", "Created via UI")


def _load_migration():
    spec = importlib.util.spec_from_file_location("remove_policy_placeholder", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_db():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        for table in ("radgroupreply", "radgroupcheck"):
            conn.exec_driver_sql(
                f"CREATE TABLE {table} (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "groupname VARCHAR(64), attribute VARCHAR(64), op CHAR(2), value VARCHAR(253))"
            )
    return engine


def _insert(conn, table, groupname, attribute, op, value):
    conn.exec_driver_sql(
        f"INSERT INTO {table} (groupname, attribute, op, value) VALUES (?, ?, ?, ?)",
        (groupname, attribute, op, value),
    )


def _rows(conn, table):
    return sorted(
        conn.exec_driver_sql(f"SELECT groupname, attribute, op, value FROM {table}").fetchall()
    )


def _upgrade(engine):
    m = _load_migration()
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            m.upgrade()


def test_migration_follows_current_head():
    assert _load_migration().down_revision == "g0123d8"


def test_regression_placeholder_removed_where_the_policy_has_other_attributes():
    engine = _make_db()
    with engine.begin() as conn:
        # Policy with a real reply attribute.
        _insert(conn, "radgroupreply", "net_admins", *PLACEHOLDER)
        _insert(conn, "radgroupreply", "net_admins", "Service-Type", ":=", "Administrative-User")
        # Policy whose only other row is a check attribute.
        _insert(conn, "radgroupreply", "lab", *PLACEHOLDER)
        _insert(conn, "radgroupcheck", "lab", "Auth-Type", ":=", "Accept")

    _upgrade(engine)

    with engine.connect() as conn:
        assert _rows(conn, "radgroupreply") == [
            ("net_admins", "Service-Type", ":=", "Administrative-User"),
        ]
        assert _rows(conn, "radgroupcheck") == [("lab", "Auth-Type", ":=", "Accept")]


def test_regression_placeholder_kept_when_it_is_the_only_row_of_the_policy():
    engine = _make_db()
    with engine.begin() as conn:
        _insert(conn, "radgroupreply", "empty_policy", *PLACEHOLDER)

    _upgrade(engine)

    with engine.connect() as conn:
        assert _rows(conn, "radgroupreply") == [("empty_policy", *PLACEHOLDER)]


def test_rows_that_only_look_like_the_placeholder_are_untouched():
    engine = _make_db()
    with engine.begin() as conn:
        _insert(conn, "radgroupreply", "docs", "Description", ":=", "Core switches")
        _insert(conn, "radgroupreply", "docs", "Description", "=", "Created via UI")
        _insert(conn, "radgroupreply", "docs", "Service-Type", ":=", "Login-User")

    _upgrade(engine)

    with engine.connect() as conn:
        assert len(_rows(conn, "radgroupreply")) == 3


def test_upgrade_is_idempotent():
    engine = _make_db()
    with engine.begin() as conn:
        _insert(conn, "radgroupreply", "net_admins", *PLACEHOLDER)
        _insert(conn, "radgroupreply", "net_admins", "Service-Type", ":=", "Login-User")

    _upgrade(engine)
    _upgrade(engine)

    with engine.connect() as conn:
        assert _rows(conn, "radgroupreply") == [("net_admins", "Service-Type", ":=", "Login-User")]
