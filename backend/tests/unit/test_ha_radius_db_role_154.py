"""HA #154: FreeRADIUS reads from the local database and writes to the primary.

`radius/node-db.sh` is sourced by the radius entrypoint:

- `zr_resolve_db_role` validates NODE_ROLE and resolves DB_LOCAL_HOST (reads,
  exported as DB_HOST for the `sql` module) and DB_PRIMARY_HOST/PORT (writes).
- `zr_write_sql_primary` derives the `sql_primary` module from `sql`; the
  buffered-sql replay (the only SQL writer) uses it. Its pool opens no
  connection at startup, so a replica starts with the primary unreachable.
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
LIB = REPO_ROOT / "radius" / "node-db.sh"
SQL_MODULE = REPO_ROOT / "radius" / "sql"
BUFFERED_SQL = REPO_ROOT / "radius" / "sites" / "buffered-sql"
ENTRYPOINT = REPO_ROOT / "radius" / "docker-entrypoint.sh"
DOCKERFILE = REPO_ROOT / "radius" / "Dockerfile"
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"

RESOLVED = ("NODE_ROLE", "DB_HOST", "DB_PORT", "DB_LOCAL_HOST", "DB_PRIMARY_HOST", "DB_PRIMARY_PORT")


def _resolve(env: dict) -> subprocess.CompletedProcess:
    show = "; ".join(f'echo "{name}=${name}"' for name in RESOLVED)
    return subprocess.run(
        ["sh", "-c", f". '{LIB}' && zr_resolve_db_role && {{ {show}; }}"],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
    )


def _vars(result: subprocess.CompletedProcess) -> dict:
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def test_single_node_defaults_are_unchanged():
    v = _vars(_resolve({"DB_HOST": "127.0.0.1", "DB_PORT": "3306"}))
    assert v["NODE_ROLE"] == "primary"
    assert v["DB_HOST"] == v["DB_LOCAL_HOST"] == "127.0.0.1"
    assert v["DB_PRIMARY_HOST"] == "127.0.0.1"
    assert v["DB_PRIMARY_PORT"] == "3306"


def test_replica_reads_locally_and_writes_to_the_primary():
    v = _vars(_resolve({
        "NODE_ROLE": "replica",
        "DB_HOST": "127.0.0.1",
        "DB_PRIMARY_HOST": "db-primary.example.net",
        "DB_PRIMARY_PORT": "3307",
    }))
    assert v["DB_HOST"] == v["DB_LOCAL_HOST"] == "127.0.0.1"
    assert v["DB_PRIMARY_HOST"] == "db-primary.example.net"
    assert v["DB_PRIMARY_PORT"] == "3307"


def test_db_local_host_overrides_db_host_for_reads():
    v = _vars(_resolve({"DB_HOST": "db", "DB_LOCAL_HOST": "10.0.0.5"}))
    assert v["DB_HOST"] == v["DB_LOCAL_HOST"] == "10.0.0.5"
    assert v["DB_PRIMARY_HOST"] == "10.0.0.5"


@pytest.mark.parametrize(
    "env, message",
    [
        ({"NODE_ROLE": "master"}, "NODE_ROLE='master' is invalid"),
        ({"NODE_ROLE": "replica"}, "DB_PRIMARY_HOST is required when NODE_ROLE=replica"),
        ({"DB_PRIMARY_HOST": "bad host"}, "DB_PRIMARY_HOST='bad host' is invalid"),
        ({"DB_LOCAL_HOST": "a;b"}, "DB_LOCAL_HOST='a;b' is invalid"),
        ({"DB_PRIMARY_PORT": "70000"}, "DB_PRIMARY_PORT='70000' is invalid"),
    ],
)
def test_invalid_role_settings_fail_fast(env, message):
    result = _resolve(env)
    assert result.returncode != 0
    assert message in result.stderr


def _sql_primary(tmp_path: Path) -> str:
    dest = tmp_path / "sql_primary"
    result = subprocess.run(
        ["sh", "-c", f". '{LIB}' && zr_write_sql_primary '{SQL_MODULE}' '{dest}'"],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return dest.read_text()


def test_sql_primary_is_a_second_instance_on_the_primary(tmp_path):
    text = _sql_primary(tmp_path)
    assert re.search(r"^sql sql_primary \{", text, re.M)
    assert 'server = "$ENV{DB_PRIMARY_HOST}"' in text
    assert 'port = "$ENV{DB_PRIMARY_PORT}"' in text
    assert "$ENV{DB_HOST}" not in text


def test_sql_primary_opens_no_connection_at_startup(tmp_path):
    text = _sql_primary(tmp_path)
    pool = re.search(r"pool \{(.*?)\}", text, re.S).group(1)
    assert re.search(r"^\s*start = 0$", pool, re.M)
    assert re.search(r"^\s*min = 0$", pool, re.M)


def test_sql_primary_keeps_the_write_queries(tmp_path):
    text = _sql_primary(tmp_path)
    assert "INSERT INTO radacct" in text
    assert "INSERT INTO radpostauth" in text


def test_reads_keep_using_the_local_sql_module():
    text = SQL_MODULE.read_text()
    assert re.search(r"^sql \{", text, re.M)
    assert 'server = "$ENV{DB_HOST}"' in text
    assert re.search(r"^\s*start = 5$", text, re.M)


def test_buffered_sql_writes_only_through_sql_primary():
    text = BUFFERED_SQL.read_text()
    calls = [line.strip() for line in text.splitlines()
             if line.strip().startswith("sql")]
    assert calls == ["sql_primary", "sql_primary.post-auth"]


def test_entrypoint_resolves_role_before_waiting_for_the_local_db():
    text = ENTRYPOINT.read_text()
    source = text.index(". /usr/local/lib/zr/node-db.sh")
    resolve = text.index("zr_resolve_db_role")
    wait = text.index('nc -z -w2 "$DB_HOST" "$DB_PORT"')
    assert source < resolve < wait
    assert "zr_write_sql_primary /etc/raddb/mods-available/sql /etc/raddb/mods-enabled/sql_primary" in text


def test_dockerfile_ships_the_library():
    assert "COPY node-db.sh /usr/local/lib/zr/node-db.sh" in DOCKERFILE.read_text()


def test_compose_radius_passes_the_role_settings():
    with COMPOSE_PATH.open() as fh:
        env = yaml.safe_load(fh)["services"]["radius"]["environment"]
    assert env["NODE_ROLE"] == "${NODE_ROLE:-primary}"
    assert env["DB_LOCAL_HOST"] == "${DB_LOCAL_HOST:-}"
    assert env["DB_PRIMARY_HOST"] == "${DB_PRIMARY_HOST:-}"
    assert env["DB_PRIMARY_PORT"] == "${DB_PRIMARY_PORT:-}"
    assert env["DB_HOST"] == "db"
