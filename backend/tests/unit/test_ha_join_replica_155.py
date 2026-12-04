"""HA #155: `scripts/ha/join-replica.sh` seeds a replica and starts replication.

Run on the new replica node: it creates the replication user on the primary,
copies the database with `mariadb-dump` (consistent snapshot with its GTID
position), imports it without writing the local binlog, and starts GTID
replication. It refuses on a primary, does nothing on a replica that already
replicates, and only discards an existing replica's data with `--reseed`.
"""

import pytest

from tests.unit.ha_fake_docker import (
    ENV_CALL,
    LOCAL,
    REMOTE,
    node_env,
    run_script,
    slave_status,
)

REPLICA = node_env(
    NODE_ROLE="replica",
    NODE_NAME="site-b",
    DB_PRIMARY_HOST="db-primary.example.net",
    MYSQL_DATABASE="radius",
    DB_REPLICATION_PASSWORD="s3cret",
)


def rules(
    env=REPLICA,
    before="",
    after=None,
    primary_read_only="0",
    primary_code=0,
    seed_out="0-11-42\n",
    seed_code=0,
):
    after = slave_status() if after is None else after
    return [
        [ENV_CALL, env, 0],
        [r"mariadb-dump", seed_out, seed_code],
        [REMOTE + r".*SELECT @@read_only", primary_read_only + "\n", primary_code],
        [REMOTE, "", 0],
        [LOCAL + r".*SHOW SLAVE STATUS", [before, after], 0],
        [LOCAL, "", 0],
    ]


def test_new_replica_joins_with_one_run(tmp_path):
    run = run_script(tmp_path, "join-replica.sh", rules())

    assert run.returncode == 0, run.stdout + run.stderr
    assert "Replica joined: replicating from db-primary.example.net" in run.stdout

    remote = run.remote_sql()
    assert "CREATE USER IF NOT EXISTS 'zr_repl'@'%' IDENTIFIED BY 's3cret'" in remote
    assert "ALTER USER 'zr_repl'@'%' IDENTIFIED BY 's3cret'" in remote
    assert "GRANT REPLICATION SLAVE ON *.* TO 'zr_repl'@'%'" in remote

    seed = next(c for c in run.calls if "mariadb-dump" in " ".join(c["args"]))
    seed_cmd = " ".join(seed["args"])
    assert "--single-transaction" in seed_cmd
    assert "--master-data=2" in seed_cmd and "--gtid" in seed_cmd
    assert "sql_log_bin=0" in seed_cmd
    assert "ZR_HOST=db-primary.example.net" in seed_cmd

    local = run.local_sql()
    reset = local.index("RESET MASTER")
    position = local.index("SET GLOBAL gtid_slave_pos='0-11-42'")
    change = local.index("CHANGE MASTER TO")
    assert reset < position < change < local.index("START SLAVE")
    assert "MASTER_HOST='db-primary.example.net'" in local
    assert "MASTER_PORT=3306" in local
    assert "MASTER_USER='zr_repl'" in local
    assert "MASTER_PASSWORD='s3cret'" in local
    assert "MASTER_USE_GTID=slave_pos" in local
    assert "MASTER_CONNECT_RETRY=10" in local


def test_secrets_never_reach_the_docker_command_line(tmp_path):
    run = run_script(tmp_path, "join-replica.sh", rules())

    assert run.returncode == 0, run.stdout + run.stderr
    for call in run.calls:
        assert "s3cret" not in " ".join(call["args"])


def test_password_quotes_are_escaped(tmp_path):
    env = REPLICA.replace("DB_REPLICATION_PASSWORD=s3cret", "DB_REPLICATION_PASSWORD=pa'ss")
    run = run_script(tmp_path, "join-replica.sh", rules(env=env))

    assert run.returncode == 0, run.stdout + run.stderr
    assert "IDENTIFIED BY 'pa''ss'" in run.remote_sql()
    assert "MASTER_PASSWORD='pa''ss'" in run.local_sql()


def test_refuses_on_a_primary(tmp_path):
    env = REPLICA.replace("NODE_ROLE=replica", "NODE_ROLE=primary")
    run = run_script(tmp_path, "join-replica.sh", rules(env=env))

    assert run.returncode == 1
    assert "NODE_ROLE=primary" in run.stderr
    assert "only on a replica" in run.stderr
    assert run.sql == [""]  # only the settings call


@pytest.mark.parametrize(
    "missing, message",
    [
        ("DB_PRIMARY_HOST=db-primary.example.net", "DB_PRIMARY_HOST"),
        ("DB_REPLICATION_PASSWORD=s3cret", "DB_REPLICATION_PASSWORD"),
    ],
)
def test_refuses_without_required_settings(tmp_path, missing, message):
    env = REPLICA.replace(missing, missing.split("=")[0] + "=")
    run = run_script(tmp_path, "join-replica.sh", rules(env=env))

    assert run.returncode == 1
    assert message in run.stderr
    assert run.sql == [""]


def test_already_replicating_is_a_no_op(tmp_path):
    run = run_script(tmp_path, "join-replica.sh", rules(before=slave_status()))

    assert run.returncode == 0, run.stdout + run.stderr
    assert "Already replicating from db-primary.example.net" in run.stdout
    assert not any("mariadb-dump" in " ".join(c["args"]) for c in run.calls)
    assert "CHANGE MASTER" not in run.local_sql()
    assert "CREATE USER" not in run.remote_sql()


def test_configured_replica_needs_reseed(tmp_path):
    broken = slave_status(io="No", io_error="error connecting to master")
    run = run_script(tmp_path, "join-replica.sh", rules(before=broken))

    assert run.returncode == 1
    assert "already configured" in run.stderr
    assert "--reseed" in run.stderr
    assert not any("mariadb-dump" in " ".join(c["args"]) for c in run.calls)
    assert "STOP SLAVE" not in run.local_sql()


def test_reseed_discards_and_seeds_again(tmp_path):
    broken = slave_status(io="No", io_error="error connecting to master")
    run = run_script(tmp_path, "join-replica.sh", rules(before=broken), "--reseed")

    assert run.returncode == 0, run.stdout + run.stderr
    assert any("mariadb-dump" in " ".join(c["args"]) for c in run.calls)
    local = run.local_sql()
    assert local.index("STOP SLAVE") < local.index("RESET SLAVE ALL") < local.index("CHANGE MASTER")


def test_unreachable_primary_changes_nothing(tmp_path):
    run = run_script(tmp_path, "join-replica.sh", rules(primary_read_only="", primary_code=1))

    assert run.returncode == 2
    assert "cannot connect to the primary db-primary.example.net:3306" in run.stderr
    assert "STOP SLAVE" not in run.local_sql()
    assert "CREATE USER" not in run.remote_sql()


def test_refuses_when_the_primary_is_read_only(tmp_path):
    run = run_script(tmp_path, "join-replica.sh", rules(primary_read_only="1"))

    assert run.returncode == 1
    assert "is read-only: it is not a primary" in run.stderr
    assert "STOP SLAVE" not in run.local_sql()


def test_failed_seed_does_not_start_replication(tmp_path):
    run = run_script(tmp_path, "join-replica.sh", rules(seed_out="", seed_code=1))

    assert run.returncode == 1
    assert "seeding from the primary failed" in run.stderr
    assert "CHANGE MASTER" not in run.local_sql()


def test_reports_replication_that_does_not_start(tmp_path):
    stuck = slave_status(io="Connecting", io_error="Access denied for user 'zr_repl'")
    run = run_script(tmp_path, "join-replica.sh", rules(after=stuck))

    assert run.returncode == 1
    assert "Access denied for user 'zr_repl'" in run.stdout + run.stderr
    assert "did not start" in run.stderr
