"""Static checks for the monitoring host stack in ``monitoring/`` (issue #159).

promtool/amtool/Grafana are not run here; these tests pin the config contract
(S3 metric names, alert thresholds, secrets handling, pinned images).
"""
import json
import os
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
MON = ROOT / "monitoring"
DOC = ROOT / "docs" / "monitoring.md"

S3_METRICS = {
    "zr_node_heartbeat_age_seconds",
    "zr_node_replication_lag_seconds",
    "zr_node_queue_backlog",
    "zr_node_status_server_up",
    "zr_backup_last_success_timestamp_seconds",
    "zr_backup_last_run_ok",
    "zr_backup_recorded",
}
NETDEVOPS_METRICS = {  # #281, the ones the rules use
    "zr_device_backup_stale",
    "zr_device_compliance_drift",
    "zr_device_credential_rotation_failed",
    "zr_netdevops_metrics_up",
}
EXPORTER_METRICS = {
    "up", "mysql_up", "mysql_global_status_threads_connected",
    "mysql_slave_status_seconds_behind_master",
    "mysql_slave_status_slave_io_running", "mysql_slave_status_slave_sql_running",
    "freeradius_total_access_requests", "freeradius_total_access_accepts",
    "freeradius_total_access_rejects",
}
PROMQL_FUNCS = {"time", "rate", "increase", "label_replace", "on", "by", "or", "and",
                "sum", "count", "max", "min", "avg", "without", "ignoring", "group_left", "unless"}


def _yaml(p):
    return yaml.safe_load(p.read_text())


def _rules():
    return [r for g in _yaml(MON / "prometheus/rules/zeroradius.yml")["groups"] for r in g["rules"]]


def _idents(expr):
    expr = re.sub(r'"[^"]*"', "", expr)
    expr = re.sub(r"\{[^}]*\}", "", expr)
    return {w for w in re.findall(r"[a-zA-Z_:][a-zA-Z0-9_:]*", expr)
            if w not in PROMQL_FUNCS and not w.isdigit()}


def test_all_yaml_and_json_parse():
    files = [p for p in MON.rglob("*") if p.suffix in {".yml", ".yaml", ".json"}]
    assert files
    for p in files:
        if p.suffix == ".json":
            json.loads(p.read_text())
        else:
            yaml.safe_load(p.read_text())


def test_prometheus_references_rules_alertmanager_and_file_sd():
    cfg = _yaml(MON / "prometheus/prometheus.yml")
    assert cfg["global"]["scrape_interval"] == "15s"
    assert any("zeroradius.yml" in f or "rules" in f for f in cfg["rule_files"])
    assert cfg["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"] == ["alertmanager:9093"]
    jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
    assert {"zr_panel", "zr_mysqld", "zr_radius"} <= set(jobs)
    for j in jobs.values():
        assert any("/etc/prometheus/targets/" in f for sd in j["file_sd_configs"] for f in sd["files"])
    panel = jobs["zr_panel"]
    assert panel["scheme"] == "https" and panel["metrics_path"] == "/api/metrics"
    assert panel["authorization"]["credentials_file"]
    assert "insecure_skip_verify" in panel["tls_config"]
    for ex in (MON / "targets").glob("*.example.yml"):
        yaml.safe_load(ex.read_text())
    for n in ("panel", "mysqld", "radius"):
        assert (MON / f"targets/{n}.example.yml").exists()


def test_rules_use_only_contract_or_exporter_metrics():
    allowed = S3_METRICS | NETDEVOPS_METRICS | EXPORTER_METRICS
    for r in _rules():
        assert _idents(r["expr"]) <= allowed, (r["alert"], _idents(r["expr"]) - allowed)
        assert r["labels"]["severity"]
        assert r["annotations"]["summary"] and r["annotations"]["description"]
        assert "node" in r["annotations"]["summary"] + r["annotations"]["description"] and "$labels.node" in (
            r["annotations"]["summary"] + r["annotations"]["description"])


def test_s3_alerts_and_thresholds():
    by = {r["alert"]: r for r in _rules()}
    assert {"NodeDown", "ReplicationLagHigh", "QueueGrowing", "BackupFailed",
            "MySQLDown", "PanelMetricsDown"} <= set(by)
    assert "zr_node_heartbeat_age_seconds > 180" in by["NodeDown"]["expr"]
    assert 'up{job="zr_panel"} == 0' in by["NodeDown"]["expr"]
    assert by["NodeDown"]["for"] == "2m"
    assert "zr_node_replication_lag_seconds > 60" in by["ReplicationLagHigh"]["expr"]
    assert by["ReplicationLagHigh"]["for"] == "5m"
    assert "zr_node_queue_backlog > 100" in by["QueueGrowing"]["expr"]
    assert by["QueueGrowing"]["for"] == "10m"
    e = by["BackupFailed"]["expr"]
    assert "zr_backup_last_run_ok == 0" in e
    assert 'time() - zr_backup_last_success_timestamp_seconds{kind="full"} > 26*3600' in e
    assert "zr_backup_recorded == 0" in e
    assert "mysql_up == 0" in by["MySQLDown"]["expr"]
    assert 'up{job="zr_panel"} == 0' in by["PanelMetricsDown"]["expr"]


def test_alertmanager_template_has_no_literal_secrets_and_documented_env():
    text = (MON / "alertmanager/alertmanager.tmpl.yml").read_text()
    cfg = yaml.safe_load(text)
    assert cfg["route"]["group_by"] == ["alertname", "node"]
    assert cfg["route"]["repeat_interval"] == "4h"
    assert cfg["receivers"][0]["email_configs"][0]["send_resolved"] is True
    placeholders = set(re.findall(r"\$\{([A-Z_]+)\}", text))
    assert {"SMTP_SMARTHOST", "SMTP_FROM", "SMTP_TO"} <= placeholders
    assert "smtp_auth_password:" not in text  # password only via smtp_auth_password_file
    assert "smtp_auth_password_file" in text
    doc = DOC.read_text()
    envex = (MON / "env.example").read_text()
    compose_vars = set(re.findall(r"\$\{([A-Z_]+)(?::-|\})", (MON / "docker-compose.yml").read_text()))
    for v in placeholders | compose_vars | {"PANEL_TLS_INSECURE_SKIP_VERIFY"}:
        assert v in doc, f"{v} undocumented"
        assert v in envex, f"{v} missing in env.example"
    for line in envex.splitlines():
        if line.startswith("SMTP_AUTH_PASSWORD") or line.startswith("GRAFANA_ADMIN_PASSWORD"):
            assert line.split("=", 1)[1].strip() in ("", "change-me"), line


def test_env_and_secrets_not_committed():
    gi = (MON / ".gitignore").read_text()
    assert ".env" in gi.split() and "secrets/" in gi
    assert not (MON / ".env").exists()


def test_dashboards_use_node_variable_and_datasource_uid():
    ds = _yaml(MON / "grafana/provisioning/datasources/prometheus.yml")["datasources"][0]
    uid = ds["uid"]
    assert ds["type"] == "prometheus" and uid
    names = set()
    for p in (MON / "grafana/dashboards").glob("*.json"):
        d = json.loads(p.read_text())
        names.add(d["title"])
        assert any(v["name"] == "node" for v in d["templating"]["list"])
        blob = p.read_text()
        assert '$node' in blob or "${node}" in blob
        for pan in d["panels"]:
            for t in pan.get("targets", []):
                assert t["datasource"]["uid"] == uid
    assert names == {"ZeroRadius overview", "RADIUS", "Database", "NetDevOps"}
    assert "rate(freeradius_total_access_requests" in (MON / "grafana/dashboards/radius.json").read_text()


def test_compose_pinned_and_ui_bound_local_by_default():
    c = _yaml(MON / "docker-compose.yml")
    assert set(c["services"]) >= {"prometheus", "alertmanager", "grafana"}
    for s in c["services"].values():
        img = s["image"]
        assert ":" in img and not img.endswith(":latest")
        assert s["restart"] == "unless-stopped"
        assert s["logging"]
    for name in ("prometheus", "alertmanager"):
        port = c["services"][name]["ports"][0]
        assert "127.0.0.1" in port
    assert c["volumes"]


# --- verifier probes (#159 review) -------------------------------------------


@pytest.mark.parametrize(
    "username",
    ["DOMAIN\\user", 'a" , x: "b', "user|with&specials"],
)
def test_alertmanager_render_keeps_smtp_values_intact(tmp_path, username):
    import subprocess

    out = tmp_path / "alertmanager.yml"
    env = {
        "PATH": os.environ["PATH"],
        "SMTP_SMARTHOST": "smtp.example.net:587",
        "SMTP_FROM": "alerts@example.net",
        "SMTP_TO": "ops@example.net",
        "SMTP_AUTH_USERNAME": username,
        "SMTP_AUTH_PASSWORD": "s3cret",
        "SMTP_REQUIRE_TLS": "true",
        "ZR_AM_TEMPLATE": str(MON / "alertmanager" / "alertmanager.tmpl.yml"),
        "ZR_AM_OUTPUT": str(out),
        "ZR_AM_PASSWORD_FILE": str(tmp_path / "smtp_auth_password"),
        "ZR_AM_RENDER_ONLY": "1",
    }
    result = subprocess.run(
        ["sh", str(MON / "alertmanager" / "entrypoint.sh")],
        env=env, capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 0, result.stderr
    config = yaml.safe_load(out.read_text())
    assert config["global"]["smtp_auth_username"] == username
    assert "x" not in config["global"]
    assert "s3cret" not in out.read_text()


def test_alertmanager_render_refuses_multiline_values(tmp_path):
    import subprocess

    env = {
        "PATH": os.environ["PATH"],
        "SMTP_SMARTHOST": "smtp.example.net:587",
        "SMTP_FROM": "alerts@example.net",
        "SMTP_TO": "ops@example.net\nbcc: evil@example.net",
        "ZR_AM_TEMPLATE": str(MON / "alertmanager" / "alertmanager.tmpl.yml"),
        "ZR_AM_OUTPUT": str(tmp_path / "out.yml"),
        "ZR_AM_PASSWORD_FILE": str(tmp_path / "pw"),
        "ZR_AM_RENDER_ONLY": "1",
    }
    result = subprocess.run(
        ["sh", str(MON / "alertmanager" / "entrypoint.sh")],
        env=env, capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 1
    assert "SMTP_TO" in result.stderr


def test_grafana_admin_password_is_required():
    compose = (MON / "docker-compose.yml").read_text()

    assert "${GRAFANA_ADMIN_PASSWORD:?" in compose
    assert "change-me" not in compose
