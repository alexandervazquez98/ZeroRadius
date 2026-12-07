"""HA #180: a promotion does not restart FreeRADIUS at the promoted site.

`promote.sh` makes the database writable while it runs, so the running `db`,
`radius` and `syslog` containers keep working; the operator then starts only
the primary-only services (`./scripts/start.sh up -d --no-recreate`). Their
containers still say NODE_ROLE=replica, so promote.sh leaves a marker in the
database volume: `node-role.sh` starts a replica that carries it as a primary
(no read_only) until the containers are recreated with NODE_ROLE=primary,
which removes it. `join-replica.sh` removes it too and makes the node
read-only again.
"""

import subprocess
from pathlib import Path

from tests.unit.ha_fake_docker import run_script
from tests.unit.test_ha_join_replica_155 import rules as join_rules
from tests.unit.test_ha_promote_155 import env_file
from tests.unit.test_ha_promote_155 import rules as promote_rules

REPO_ROOT = Path(__file__).resolve().parents[3]
NODE_ROLE = REPO_ROOT / "database" / "node-role.sh"
MARKER = "/var/lib/mysql/zr-promoted-primary"


def _node_role(env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", str(NODE_ROLE), "--print-config"],
        env={"PATH": "/usr/bin:/bin", "NODE_NAME": "site-b", **env},
        capture_output=True,
        text=True,
    )


def _read_only(stdout: str) -> bool:
    return any(line.replace(" ", "") == "read_only=ON" for line in stdout.splitlines())


# --- node-role.sh -------------------------------------------------------------


def test_replica_with_promotion_marker_starts_writable(tmp_path):
    marker = tmp_path / "zr-promoted-primary"
    marker.write_text("")
    result = _node_role({"NODE_ROLE": "replica", "ZR_PROMOTED_MARKER": str(marker)})
    assert result.returncode == 0, result.stderr
    assert not _read_only(result.stdout)
    assert "promoted" in result.stderr
    assert marker.exists()


def test_replica_without_marker_stays_read_only(tmp_path):
    marker = tmp_path / "zr-promoted-primary"
    result = _node_role({"NODE_ROLE": "replica", "ZR_PROMOTED_MARKER": str(marker)})
    assert result.returncode == 0, result.stderr
    assert _read_only(result.stdout)


def test_primary_removes_the_marker(tmp_path):
    marker = tmp_path / "zr-promoted-primary"
    marker.write_text("")
    result = subprocess.run(
        ["sh", str(NODE_ROLE), "true"],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "NODE_ROLE": "primary",
            "NODE_NAME": "site-b",
            "ZR_PROMOTED_MARKER": str(marker),
            "ZR_NODE_ROLE_CNF": str(tmp_path / "role.cnf"),
        },
        capture_output=True,
        text=True,
    )
    # docker-entrypoint.sh is not on PATH here: the exec fails after the work.
    assert not marker.exists(), result.stderr
    assert "read_only" not in (tmp_path / "role.cnf").read_text()


def test_print_config_never_touches_the_marker(tmp_path):
    marker = tmp_path / "zr-promoted-primary"
    marker.write_text("")
    _node_role({"NODE_ROLE": "primary", "ZR_PROMOTED_MARKER": str(marker)})
    assert marker.exists()


def test_default_marker_lives_in_the_database_volume():
    assert f'ZR_PROMOTED_MARKER:-{MARKER}' in NODE_ROLE.read_text()


# --- promote.sh ---------------------------------------------------------------


def _marker_calls(run):
    return [c for c in run.calls if MARKER in " ".join(c["args"])]


def test_promote_writes_the_marker_after_making_the_database_writable(tmp_path):
    path = env_file(tmp_path)
    run = run_script(tmp_path, "promote.sh", promote_rules(), env_file=path)

    assert run.returncode == 0, run.stdout + run.stderr
    calls = run.calls
    writable = next(
        i for i, c in enumerate(calls) if "SET GLOBAL read_only=OFF" in c["stdin"]
    )
    marker = [i for i, c in enumerate(calls) if MARKER in " ".join(c["args"])]
    assert marker and marker[0] > writable
    assert "touch" in " ".join(calls[marker[0]]["args"])


def test_promote_next_steps_start_without_recreating(tmp_path):
    path = env_file(tmp_path)
    run = run_script(tmp_path, "promote.sh", promote_rules(), env_file=path)

    assert run.returncode == 0, run.stdout + run.stderr
    out = run.stdout
    assert "./scripts/start.sh up -d --no-recreate" in out
    # The full recreate (which restarts FreeRADIUS) is only a later step.
    assert out.index("--no-recreate") < out.index("Later") < out.rindex("./scripts/start.sh up -d")


def test_rerun_after_promotion_writes_the_marker_too(tmp_path):
    path = env_file(tmp_path)
    run = run_script(
        tmp_path, "promote.sh", promote_rules(status="", local_read_only="0"), env_file=path
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert "already promoted" in run.stdout
    assert _marker_calls(run)


def test_promote_warns_when_the_marker_cannot_be_written(tmp_path):
    path = env_file(tmp_path)
    rules = [[r"touch", "", 1]] + promote_rules()
    run = run_script(tmp_path, "promote.sh", rules, env_file=path)

    assert run.returncode == 0, run.stdout + run.stderr
    assert "WARNING" in run.stderr
    assert "./scripts/start.sh up -d" in run.stderr


def test_already_primary_does_not_write_the_marker(tmp_path):
    path = env_file(
        tmp_path,
        "NODE_ROLE=primary\nNODE_NAME=site-b\nDB_REPLICATION_PASSWORD=s3cret\n",
    )
    from tests.unit.test_ha_promote_155 import REPLICA

    env = REPLICA.replace("NODE_ROLE=replica", "NODE_ROLE=primary")
    run = run_script(
        tmp_path,
        "promote.sh",
        promote_rules(env=env, status="", local_read_only="0"),
        env_file=path,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert not _marker_calls(run)


# --- join-replica.sh ----------------------------------------------------------


def test_join_removes_the_marker_and_makes_the_node_read_only(tmp_path):
    run = run_script(tmp_path, "join-replica.sh", join_rules())

    assert run.returncode == 0, run.stdout + run.stderr
    removal = [c for c in run.calls if MARKER in " ".join(c["args"])]
    assert removal and "rm -f" in " ".join(removal[0]["args"])
    local = run.local_sql()
    assert "SET GLOBAL read_only=ON" in local
    assert local.index("SET GLOBAL read_only=ON") < local.index("START SLAVE")
