"""Metrics exporters on every node (#159): compose profile `metrics`.

mysqld-exporter and radius-exporter are optional (COMPOSE_PROFILES=metrics),
publish on METRICS_BIND_ADDRESS, keep running on replicas, and on Linux the
radius exporter joins the host network to reach Status-Server on 127.0.0.1.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


class _Loader(yaml.SafeLoader):
    pass


def _tagged(loader, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_scalar(node)


for _tag in ("!reset", "!override"):
    _Loader.add_constructor(_tag, _tagged)


def services(name: str) -> dict:
    with (REPO_ROOT / name).open() as fh:
        return yaml.load(fh, Loader=_Loader)["services"]


BASE = services("docker-compose.yml")
EXPORTERS = ("mysqld-exporter", "radius-exporter")


def test_exporters_are_behind_the_metrics_profile():
    for name in EXPORTERS:
        assert BASE[name]["profiles"] == ["metrics"], name
    # nothing else moved into the profile
    assert "profiles" not in BASE["db"] and "profiles" not in BASE["radius"]


def test_container_names_follow_the_stack():
    assert BASE["mysqld-exporter"]["container_name"] == "radius-mysqld-exporter"
    assert BASE["radius-exporter"]["container_name"] == "radius-radius-exporter"


def test_ports_bind_metrics_bind_address_defaulting_to_loopback():
    assert BASE["mysqld-exporter"]["ports"] == ["${METRICS_BIND_ADDRESS:-127.0.0.1}:9104:9104"]
    assert BASE["radius-exporter"]["ports"] == ["${METRICS_BIND_ADDRESS:-127.0.0.1}:9812:9812"]


def test_mysqld_exporter_uses_the_monitoring_account_without_password_on_argv():
    svc = BASE["mysqld-exporter"]
    assert svc["image"].startswith("prom/mysqld-exporter:v0.")
    command = " ".join(svc["command"])
    assert "--mysqld.address=db:3306" in command
    assert "--mysqld.username=${METRICS_DB_USER:-zr_metrics}" in command
    assert "METRICS_DB_PASSWORD" not in command
    assert svc["environment"]["MYSQLD_EXPORTER_PASSWORD"] == "${METRICS_DB_PASSWORD:-}"


def test_radius_exporter_queries_status_server_without_secret_on_argv():
    svc = BASE["radius-exporter"]
    command = " ".join(svc["command"])
    assert "--radius.address=radius:${RADIUS_STATUS_PORT:-18121}" in command
    assert "RADIUS_STATUS_SECRET" not in command
    assert svc["environment"]["RADIUS_SECRET"] == "${RADIUS_STATUS_SECRET:-}"


def test_radius_exporter_download_is_pinned_and_checksummed():
    dockerfile = BASE["radius-exporter"]["build"]["dockerfile_inline"]
    assert "EXPORTER_VERSION=0.2.0" in dockerfile
    assert "sha256sum -c" in dockerfile
    assert "latest" not in dockerfile


def test_replica_override_keeps_the_exporters():
    replica = services("docker-compose.replica.yml")
    for name in EXPORTERS:
        assert name not in replica, name


def test_linux_radius_exporter_uses_host_network_and_binds_the_metrics_address():
    svc = services("docker-compose.linux.yml")["radius-exporter"]
    assert svc["network_mode"] == "host"
    command = " ".join(svc["command"])
    assert "--radius.address=127.0.0.1:${RADIUS_STATUS_PORT:-18121}" in command
    assert "--web.listen-address=${METRICS_BIND_ADDRESS:-127.0.0.1}:9812" in command
    # host networking ignores published ports
    assert svc["ports"] in ([], None, "")


def test_linux_override_leaves_mysqld_exporter_on_the_bridge():
    assert "mysqld-exporter" not in services("docker-compose.linux.yml")
