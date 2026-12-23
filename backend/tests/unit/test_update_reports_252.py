"""Update agent reports (#252): heartbeat.sh sends the agent's report and
sites/heartbeat validates and stores it."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "radius" / "heartbeat.sh"
SITE = REPO_ROOT / "radius" / "sites" / "heartbeat"

FAKE_RADCLIENT = """#!/bin/sh
cat > "$FAKE_DIR/acct.stdin"
exit 0
"""


@pytest.fixture
def send(tmp_path: Path):
    fake = tmp_path / "fake"
    bin_dir = tmp_path / "bin"
    fake.mkdir()
    bin_dir.mkdir()
    (bin_dir / "radclient").write_text(FAKE_RADCLIENT)
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)

    def run(content=None, **env):
        report = fake / "report"
        if content is not None:
            report.write_bytes(content)
        base = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "FAKE_DIR": str(fake),
            "HEARTBEAT_BUFFER_DIR": str(tmp_path / "buffer"),
            "HEARTBEAT_SECRET": "s",
            "HEARTBEAT_ITERATIONS": "1",
            "HEARTBEAT_START_DELAY": "0",
            "HEARTBEAT_VERSION_FILE": str(fake / "VERSION"),
            "HEARTBEAT_UPDATE_FILE": str(report),
        }
        base.update(env)
        done = subprocess.run(
            ["bash", str(SCRIPT)], env=base, capture_output=True, text=True, timeout=30
        )
        assert done.returncode == 0, done.stderr
        return (fake / "acct.stdin").read_text()

    return run


@pytest.mark.parametrize(
    "line", ["7:claim", "12:succeeded", "7:rolled_back", "1234567890:failed"]
)
def test_valid_report_is_sent(send, line):
    packet = send(f"{line}\n".encode())
    assert f'Called-Station-Id = "{line}"' in packet


def test_only_the_first_line_is_read_and_cr_is_stripped(send):
    packet = send(b"7:claim\r\nnoise\n")
    assert 'Called-Station-Id = "7:claim"' in packet


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\n",
        b"claim",
        b"7:",
        b"7:other",
        b"x7:claim",
        b"7:claim ",
        b"7: claim",
        b"12345678901:claim",
        b':claim',
        b'7:claim" x',
        b"-1:claim",
        b"7:claim:failed",
        b"\n7:claim",
    ],
)
def test_malformed_report_is_not_sent(send, content):
    assert "Called-Station-Id" not in send(content)


def test_missing_file_sends_no_attribute(send):
    assert "Called-Station-Id" not in send(None)


def _block():
    text = SITE.read_text()
    return text[text.index("server buffered-heartbeat") :]


def _upsert():
    return re.search(r'%\{sql_primary:(.*)\}"', _block(), re.S).group(1)


def test_site_validates_the_report_pattern():
    block = _block()
    assert (
        "&Called-Station-Id =~ /^([0-9]{1,10}):(claim|succeeded|rolled_back|failed)$/"
        in block
    )
    assert 'Tmp-String-6 := "NULL"' in block
    assert 'Tmp-String-7 := ""' in block
    assert "Called-Station-Id" not in _upsert()


def test_site_stores_the_report_with_the_sent_at_guard():
    q = _upsert()
    insert_part, update_part = q.split("ON DUPLICATE KEY UPDATE")
    assert "update_order_id" in insert_part and "update_state" in insert_part
    assert "%{control:Tmp-String-6}" in insert_part
    assert "NULLIF('%{control:Tmp-String-7}', '')" in insert_part
    assert (
        "update_order_id = IF(VALUES(sent_at) >= sent_at, VALUES(update_order_id), update_order_id)"
        in update_part
    )
    assert (
        "update_state = IF(VALUES(sent_at) >= sent_at, VALUES(update_state), update_state)"
        in update_part
    )
    assert update_part.index("update_state") < update_part.index("sent_at = IF(")


def test_replica_compose_mounts_the_report_directory_read_only():
    class Loader(yaml.SafeLoader):
        pass

    Loader.add_constructor("!reset", lambda loader, node: None)
    Loader.add_constructor("!override", lambda loader, node: loader.construct_sequence(node))
    compose = yaml.load((REPO_ROOT / "docker-compose.replica.yml").read_text(), Loader)
    assert "./.update-agent:/var/lib/zr-update:ro" in compose["services"]["radius"]["volumes"]
