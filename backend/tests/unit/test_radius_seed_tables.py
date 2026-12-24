"""The RADIUS test seeds must match the current schema.

CI does not run ``radius-tests/``, so a renamed table broke two seeds without
any failure: ``user_nas_privilege_map`` became ``access_policy_assignments``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SEEDS = sorted((REPO_ROOT / "radius-tests" / "fixtures").glob("*.sql")) + [
    REPO_ROOT / "seed_cambium_proxy_baseline.sql"
]
SCHEMA = (REPO_ROOT / "database" / "init.sql").read_text(encoding="utf-8")
TABLES = {
    name.lower()
    for name in re.findall(r"CREATE TABLE IF NOT EXISTS\s+`?(\w+)`?", SCHEMA, re.I)
}
WRITES = re.compile(
    r"\b(?:INSERT INTO|DELETE FROM|ALTER TABLE|(?<!KEY )UPDATE)\s+`?(\w+)`?", re.I
)


def _sql(path: Path) -> str:
    return re.sub(r"--.*", "", path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("seed", SEEDS, ids=lambda path: path.name)
def test_regression_seed_only_uses_tables_of_the_schema(seed: Path):
    used = {name.lower() for name in WRITES.findall(_sql(seed))}
    assert used, f"{seed.name} writes nothing"
    assert used <= TABLES, f"{seed.name} uses unknown tables: {sorted(used - TABLES)}"


@pytest.mark.parametrize("seed", SEEDS, ids=lambda path: path.name)
def test_regression_policy_inserts_set_the_required_target_key(seed: Path):
    inserts = re.findall(
        r"INSERT INTO access_policy_assignments\s*\(([^)]*)\)", _sql(seed), re.I
    )
    for columns in inserts:
        assert "target_key" in columns, f"{seed.name}: target_key has no default"
