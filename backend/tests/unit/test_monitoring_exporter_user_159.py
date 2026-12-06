"""#159: `scripts/monitoring/create-exporter-user.sh` creates the account of
mysqld_exporter on the primary: read-only grants, nothing on argv."""

import re

from tests.unit.ha_fake_docker import ENV_CALL, REPO_ROOT, node_env, run_script

SCRIPT_DIR = REPO_ROOT / "scripts" / "monitoring"
METRICS_CALL = r"printf 'METRICS_DB_USER="


def metrics_env(user="zr_metrics", password="m3trics-pw"):
    return f"METRICS_DB_USER={user}\nMETRICS_DB_PASSWORD={password}\n"


def rules(role="primary", env=None):
    return [
        [ENV_CALL, node_env(NODE_ROLE=role, MYSQL_DATABASE="radius"), 0],
        [METRICS_CALL, metrics_env() if env is None else env, 0],
        [r"", "", 0],
    ]


def run(tmp_path, rule_list):
    return run_script(tmp_path, "create-exporter-user.sh", rule_list, script_dir=SCRIPT_DIR)


def test_refuses_on_a_replica(tmp_path):
    result = run(tmp_path, rules(role="replica"))
    assert result.returncode == 1
    assert "replicates the account from the primary" in result.stderr
    assert result.local_sql().strip() == ""


def test_refuses_without_a_password(tmp_path):
    result = run(tmp_path, rules(env=metrics_env(password="")))
    assert result.returncode == 1
    assert "METRICS_DB_PASSWORD is empty" in result.stderr
    assert result.local_sql().strip() == ""


def test_creates_the_account_with_minimal_grants(tmp_path):
    result = run(tmp_path, rules())
    assert result.returncode == 0, result.stderr
    sql = result.local_sql()
    assert "CREATE USER IF NOT EXISTS 'zr_metrics'@'%' IDENTIFIED BY 'm3trics-pw'" in sql
    assert "ALTER USER 'zr_metrics'@'%' IDENTIFIED BY 'm3trics-pw'" in sql
    assert "GRANT PROCESS, REPLICATION CLIENT, SLAVE MONITOR ON *.* TO 'zr_metrics'@'%'" in sql
    assert "GRANT SELECT ON performance_schema.* TO 'zr_metrics'@'%'" in sql
    assert "MAX_USER_CONNECTIONS 3" in sql
    grants = [l for l in sql.splitlines() if l.startswith("GRANT")]
    assert not any(re.search(r"ALL|WITH GRANT OPTION|INSERT|UPDATE|DELETE", g) for g in grants)


def test_custom_user_and_quote_in_password_are_escaped(tmp_path):
    result = run(tmp_path, rules(env=metrics_env(user="mon", password="p'w\\x")))
    assert result.returncode == 0, result.stderr
    assert "'mon'@'%' IDENTIFIED BY 'p''w\\\\x'" in result.local_sql()


def test_password_is_never_on_a_command_line(tmp_path):
    result = run(tmp_path, rules())
    for call in result.calls:
        assert "m3trics-pw" not in " ".join(call["args"])


def test_unreachable_database_exits_2(tmp_path):
    result = run(tmp_path, [[ENV_CALL, "", 1]])
    assert result.returncode == 2
