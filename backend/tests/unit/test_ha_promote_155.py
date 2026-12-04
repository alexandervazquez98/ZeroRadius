"""HA #155: `scripts/ha/promote.sh` turns a replica into the primary.

Run on the replica being promoted. It refuses while the current primary still
answers and accepts writes (two writable primaries would diverge), applies
what the replica already received, stops replication, makes the database
writable, makes sure the replication user exists, and sets NODE_ROLE=primary
in .env so the next ./scripts/start.sh runs the whole stack.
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
    NODE_NAME="site-b",
    DB_PRIMARY_HOST="db-primary.example.net",
    MYSQL_DATABASE="radius",
    DB_REPLICATION_PASSWORD="s3cret",
)

ENV_FILE = """MYSQL_DATABASE=radius
NODE_ROLE=replica
NODE_NAME=site-b
DB_PRIMARY_HOST=db-primary.example.net
DB_PRIMARY_PORT=3306
DB_REPLICATION_PASSWORD=s3cret
"""

UNREACHABLE = ("", 1)


def rules(
    env=REPLICA,
    status=None,
    local_read_only="1",
    old_primary=UNREACHABLE,
    gtid_wait="0",
):
    status = slave_status(io="Connecting") if status is None else status
    return [
        [ENV_CALL, env, 0],
        [REMOTE + r".*SELECT @@read_only", old_primary[0], old_primary[1]],
        [LOCAL + r".*MASTER_GTID_WAIT", gtid_wait + "\n", 0],
        [LOCAL + r".*SELECT @@read_only", local_read_only + "\n", 0],
        [LOCAL + r".*SHOW SLAVE STATUS", status, 0],
        [LOCAL, "", 0],
    ]


def env_file(tmp_path, text=ENV_FILE):
    path = tmp_path / ".env"
    path.write_text(text)
    return path


def backups(tmp_path):
    return sorted(tmp_path.glob(".env.bak-*"))


def test_promotes_a_replica_whose_primary_is_down(tmp_path):
    path = env_file(tmp_path)
    run = run_script(tmp_path, "promote.sh", rules(), env_file=path)

    assert run.returncode == 0, run.stdout + run.stderr
    local = run.local_sql()
    steps = [
        "STOP SLAVE IO_THREAD",
        "MASTER_GTID_WAIT('0-11-42'",
        "STOP SLAVE;",
        "RESET SLAVE ALL",
        "SET GLOBAL read_only=OFF",
    ]
    positions = [local.index(step) for step in steps]
    assert positions == sorted(positions)
    assert "CREATE USER IF NOT EXISTS 'zr_repl'@'%' IDENTIFIED BY 's3cret'" in local
    assert "GRANT REPLICATION SLAVE ON *.* TO 'zr_repl'@'%'" in local

    text = path.read_text()
    assert "NODE_ROLE=primary\n" in text
    assert "NODE_ROLE=replica" not in text
    assert "\nDB_PRIMARY_HOST=" not in text
    assert "# DB_PRIMARY_HOST=db-primary.example.net" in text
    assert "MYSQL_DATABASE=radius\n" in text
    assert [b.read_text() for b in backups(tmp_path)] == [ENV_FILE]

    assert "Promoted site-b to primary" in run.stdout
    assert "./scripts/start.sh" in run.stdout
    assert "repoint.sh" in run.stdout


def test_refuses_while_the_primary_accepts_writes(tmp_path):
    path = env_file(tmp_path)
    run = run_script(tmp_path, "promote.sh", rules(old_primary=("0\n", 0)), env_file=path)

    assert run.returncode == 1
    assert "db-primary.example.net:3306 still answers and accepts writes" in run.stderr
    assert "--force" in run.stderr
    assert "STOP SLAVE" not in run.local_sql()
    assert path.read_text() == ENV_FILE
    assert backups(tmp_path) == []


def test_force_promotes_even_if_the_primary_answers(tmp_path):
    path = env_file(tmp_path)
    run = run_script(
        tmp_path, "promote.sh", rules(old_primary=("0\n", 0)), "--force", env_file=path
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert "SET GLOBAL read_only=OFF" in run.local_sql()


def test_demoted_old_primary_does_not_block(tmp_path):
    path = env_file(tmp_path)
    run = run_script(tmp_path, "promote.sh", rules(old_primary=("1\n", 0)), env_file=path)

    assert run.returncode == 0, run.stdout + run.stderr


def test_refuses_when_received_changes_are_not_applied(tmp_path):
    path = env_file(tmp_path)
    stuck = slave_status(io="Connecting", sql="No", sql_error="Duplicate entry")
    run = run_script(tmp_path, "promote.sh", rules(status=stuck, gtid_wait="-1"), env_file=path)

    assert run.returncode == 1
    assert "not applied" in run.stderr
    assert "Duplicate entry" in run.stdout + run.stderr
    assert "RESET SLAVE ALL" not in run.local_sql()
    assert path.read_text() == ENV_FILE


def test_already_primary_is_a_no_op(tmp_path):
    path = env_file(tmp_path, ENV_FILE.replace("NODE_ROLE=replica", "NODE_ROLE=primary"))
    env = REPLICA.replace("NODE_ROLE=replica", "NODE_ROLE=primary")
    run = run_script(
        tmp_path, "promote.sh", rules(env=env, status="", local_read_only="0"), env_file=path
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert "already the primary" in run.stdout
    assert "read_only=OFF" not in run.local_sql()
    assert backups(tmp_path) == []


def test_rerun_after_promotion_only_finishes_env(tmp_path):
    path = env_file(tmp_path)
    run = run_script(
        tmp_path, "promote.sh", rules(status="", local_read_only="0"), env_file=path
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert "already promoted" in run.stdout
    assert "STOP SLAVE" not in run.local_sql()
    assert "NODE_ROLE=primary\n" in path.read_text()

    again = run_script(
        tmp_path, "promote.sh", rules(status="", local_read_only="0"), env_file=path
    )
    assert again.returncode == 0
    assert len(backups(tmp_path)) == 1


def test_refuses_a_replica_that_never_replicated(tmp_path):
    path = env_file(tmp_path)
    run = run_script(tmp_path, "promote.sh", rules(status=""), env_file=path)

    assert run.returncode == 1
    assert "replication is not configured" in run.stderr
    assert "read_only=OFF" not in run.local_sql()


def test_refuses_without_replication_password(tmp_path):
    path = env_file(tmp_path)
    env = REPLICA.replace("DB_REPLICATION_PASSWORD=s3cret", "DB_REPLICATION_PASSWORD=")
    run = run_script(tmp_path, "promote.sh", rules(env=env), env_file=path)

    assert run.returncode == 1
    assert "DB_REPLICATION_PASSWORD" in run.stderr
    assert run.sql == [""]


def test_refuses_without_env_file(tmp_path):
    run = run_script(tmp_path, "promote.sh", rules())

    assert run.returncode == 1
    assert "missing.env" in run.stderr
    assert run.sql == [""]


def test_rerun_after_failed_user_creation_creates_the_user(tmp_path):
    # First run fails at CREATE USER, after read_only is already OFF.
    first_dir = tmp_path / "first"
    first_dir.mkdir()
    path = env_file(tmp_path)
    failing = [[LOCAL + r".*CREATE USER", "", 1]] + rules()
    assert run_script(first_dir, "promote.sh", failing, env_file=path).returncode == 1

    # The re-run sees no replication and read_only 0: it must still create the user.
    again_dir = tmp_path / "again"
    again_dir.mkdir()
    run = run_script(
        again_dir, "promote.sh", rules(status="", local_read_only="0"), env_file=path
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert "CREATE USER IF NOT EXISTS 'zr_repl'@'%'" in run.local_sql()
    assert "NODE_ROLE=primary\n" in path.read_text()


def test_waits_for_what_arrived_before_the_io_thread_stopped(tmp_path):
    # Events keep arriving until STOP SLAVE IO_THREAD: the wait target must be
    # read after it, not before.
    path = env_file(tmp_path)
    before = slave_status(io="Yes", io_pos="0-11-42")
    after = slave_status(io="No", io_pos="0-11-45")
    run = run_script(tmp_path, "promote.sh", rules(status=[before, after]), env_file=path)

    assert run.returncode == 0, run.stdout + run.stderr
    local = run.local_sql()
    assert "MASTER_GTID_WAIT('0-11-45'" in local
    assert local.index("STOP SLAVE IO_THREAD") < local.index("MASTER_GTID_WAIT")
