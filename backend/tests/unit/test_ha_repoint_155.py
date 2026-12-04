"""HA #155: `scripts/ha/repoint.sh` makes a replica follow a new primary.

Run on each remaining replica after a promotion. It checks the target is a
writable primary, then reconnects replication to it by GTID
(`MASTER_USE_GTID=slave_pos`), so the replica continues from what it already
applied. It refuses on a primary and on a node that never replicated, and does
nothing when the replica already follows that primary.
"""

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
    NODE_NAME="site-c",
    DB_PRIMARY_HOST="db-primary.example.net",
    MYSQL_DATABASE="radius",
    DB_REPLICATION_PASSWORD="s3cret",
)

# Following the old primary (server_id 11), which is gone.
OLD = slave_status(io="Connecting", server_id="11", io_error="error reconnecting to master")
# Following the new primary (server_id 22).
NEW = slave_status(server_id="22")


def rules(env=REPLICA, before=OLD, after=NEW, read_only=("0\n", 0)):
    return [
        [ENV_CALL, env, 0],
        [REMOTE + r".*@@server_id", "22\n", 0],
        [REMOTE + r".*SELECT @@read_only", read_only[0], read_only[1]],
        [LOCAL + r".*SHOW SLAVE STATUS", [before, after], 0],
        [LOCAL, "", 0],
    ]


def test_follows_the_promoted_primary(tmp_path):
    run = run_script(tmp_path, "repoint.sh", rules())

    assert run.returncode == 0, run.stdout + run.stderr
    local = run.local_sql()
    stop = local.index("STOP SLAVE")
    change = local.index("CHANGE MASTER TO")
    assert stop < change < local.index("START SLAVE")
    assert "MASTER_HOST='db-primary.example.net'" in local
    assert "MASTER_USE_GTID=slave_pos" in local
    assert "MASTER_PASSWORD='s3cret'" in local
    assert "MASTER_CONNECT_RETRY=10" in local
    assert "RESET" not in local  # keeps what the replica already applied
    assert "now follows db-primary.example.net" in run.stdout
    assert "Update DB_PRIMARY_HOST" not in run.stdout


def test_explicit_host_and_port(tmp_path):
    run = run_script(
        tmp_path, "repoint.sh", rules(), "--host", "site-b.example.net", "--port", "3307"
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert "ZR_HOST=site-b.example.net" in " ".join(run.calls[1]["args"])
    local = run.local_sql()
    assert "MASTER_HOST='site-b.example.net', MASTER_PORT=3307" in local
    assert "Update DB_PRIMARY_HOST in .env to site-b.example.net" in run.stdout


def test_already_following_is_a_no_op(tmp_path):
    run = run_script(tmp_path, "repoint.sh", rules(before=NEW))

    assert run.returncode == 0, run.stdout + run.stderr
    assert "Already following db-primary.example.net" in run.stdout
    assert "CHANGE MASTER" not in run.local_sql()


def test_refuses_on_a_primary(tmp_path):
    env = REPLICA.replace("NODE_ROLE=replica", "NODE_ROLE=primary")
    run = run_script(tmp_path, "repoint.sh", rules(env=env))

    assert run.returncode == 1
    assert "runs only on a replica" in run.stderr
    assert run.sql == [""]


def test_refuses_a_read_only_target(tmp_path):
    run = run_script(tmp_path, "repoint.sh", rules(read_only=("1\n", 0)))

    assert run.returncode == 1
    assert "is read-only: it is not a primary" in run.stderr
    assert "promote.sh" in run.stderr
    assert "CHANGE MASTER" not in run.local_sql()


def test_unreachable_target_changes_nothing(tmp_path):
    run = run_script(tmp_path, "repoint.sh", rules(read_only=("", 1)))

    assert run.returncode == 2
    assert "cannot connect to db-primary.example.net:3306" in run.stderr
    assert "STOP SLAVE" not in run.local_sql()


def test_refuses_a_node_that_never_replicated(tmp_path):
    run = run_script(tmp_path, "repoint.sh", rules(before=""))

    assert run.returncode == 1
    assert "replication is not configured" in run.stderr
    assert "join-replica.sh" in run.stderr
    assert "CHANGE MASTER" not in run.local_sql()


def test_diverged_replica_is_told_to_reseed(tmp_path):
    diverged = slave_status(
        io="No",
        server_id="22",
        io_error="Got fatal error 1236 from master: Error: connecting slave requested to start from GTID 0-11-50, which is not in the master's binlog",
    )
    run = run_script(tmp_path, "repoint.sh", rules(after=diverged))

    assert run.returncode == 1
    assert "1236" in run.stdout + run.stderr
    assert "join-replica.sh --reseed" in run.stderr
