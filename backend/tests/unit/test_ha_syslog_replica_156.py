"""HA #156: replica sites forward their syslog to the primary.

A replica runs the syslog forwarder (not the backend): NAS at that site keep
sending to their local node, and the forwarder posts to the primary's ingest
(`SYSLOG_FORWARD_URL`), keeping events in its disk queue while the primary is
unreachable. Every node's forwarder uses the disk queue, on a volume.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


class _ComposeLoader(yaml.SafeLoader):
    """safe_load plus Compose's merge tags (!reset, !override): keeps the value."""


def _tagged(loader, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_scalar(node)


for _tag in ("!reset", "!override"):
    _ComposeLoader.add_constructor(_tag, _tagged)


def _compose(name: str) -> dict:
    with (REPO_ROOT / name).open() as fh:
        return yaml.load(fh, Loader=_ComposeLoader)


def test_every_forwarder_keeps_its_queue_on_a_volume():
    compose = _compose("docker-compose.yml")
    syslog = compose["services"]["syslog"]
    assert syslog["environment"]["SPOOL_PATH"] == "/var/spool/zr-syslog/queue.db"
    assert "syslog_spool:/var/spool/zr-syslog" in syslog["volumes"]
    assert "syslog_spool" in compose["volumes"]


def test_primary_forwarder_still_posts_to_the_local_backend():
    syslog = _compose("docker-compose.yml")["services"]["syslog"]
    assert syslog["environment"]["BACKEND_URL"] == "http://backend:8000/syslog/ingest"


def test_replica_runs_the_forwarder_without_a_backend():
    replica = _compose("docker-compose.replica.yml")["services"]
    syslog = replica["syslog"]
    assert "profiles" not in syslog
    assert syslog["depends_on"] == {}  # the base file waits for the backend
    for name in ("backend", "frontend"):
        assert replica[name]["profiles"] == ["primary-only"], name


def test_replica_forwards_to_the_primary():
    env = _compose("docker-compose.replica.yml")["services"]["syslog"]["environment"]
    assert env["BACKEND_URL"].startswith("${SYSLOG_FORWARD_URL:?")
    assert env["TLS_VERIFY"] == "${SYSLOG_FORWARD_TLS_VERIFY:-true}"
    # A long link cut must fit in the queue: larger default bound than the primary.
    assert env["MAX_BUFFER"] == "${SYSLOG_MAX_BUFFER:-1000000}"


def test_replica_forwarder_can_read_the_primary_certificate():
    volumes = _compose("docker-compose.replica.yml")["services"]["syslog"]["volumes"]
    assert "./certs:/etc/zr-certs:ro" in volumes
