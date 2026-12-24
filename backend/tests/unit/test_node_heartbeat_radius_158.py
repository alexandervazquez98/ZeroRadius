"""HA node heartbeat (#158), RADIUS side.

`radius/heartbeat.sh` runs in the background of the radius container and sends
a local Accounting-Request to the `heartbeat` virtual server
(radius/sites/heartbeat), which queues it in buffer/heartbeat; the
`buffered-heartbeat` listener upserts it into node_heartbeats on the primary.

Static checks cover the FreeRADIUS config (it is only exercised live); the
sender script is run with bash, a fake `radclient` and `sleep` first on PATH
and temporary buffer directories.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
RADIUS = REPO_ROOT / "radius"
SCRIPT = RADIUS / "heartbeat.sh"
SITE = RADIUS / "sites" / "heartbeat"
BUFFER_MOD = RADIUS / "mods" / "buffer"
BUFFERED_SQL = RADIUS / "sites" / "buffered-sql"
SQL_MODULE = RADIUS / "sql"
DEFAULT_SITE = RADIUS / "default.conf"
ENTRYPOINT = RADIUS / "docker-entrypoint.sh"
DOCKERFILE = RADIUS / "Dockerfile"
COMPOSE = REPO_ROOT / "docker-compose.yml"

FAKE_RADCLIENT = """#!/bin/sh
# args: [-t N] [-r N] host:port kind secret
kind=""
for a in "$@"; do
    case "$a" in status|acct) kind="$a" ;; esac
done
printf '%s\\n' "$*" >> "$FAKE_DIR/$kind.args"
cat > "$FAKE_DIR/$kind.stdin.tmp"
cat "$FAKE_DIR/$kind.stdin.tmp" >> "$FAKE_DIR/$kind.stdin"
echo "----" >> "$FAKE_DIR/$kind.stdin"
rm -f "$FAKE_DIR/$kind.stdin.tmp"
if [ "$kind" = status ] && [ -f "$FAKE_DIR/status_fail" ]; then
    exit 1
fi
if [ "$kind" = acct ] && [ -f "$FAKE_DIR/fail_sends" ]; then
    left=$(cat "$FAKE_DIR/fail_sends")
    if [ "$left" -gt 0 ]; then
        echo $((left - 1)) > "$FAKE_DIR/fail_sends"
        exit 1
    fi
fi
exit 0
"""

RECORD = 'Sat Dec  5 12:00:00 2026\n\tAcct-Status-Type = Interim-Update\n\tTimestamp = 1796472000\n\n'


class Sender:
    def __init__(self, tmp: Path):
        self.fake = tmp / "fake"
        self.bin = tmp / "bin"
        self.buffer = tmp / "buffer"
        for d in (self.fake, self.bin, self.buffer):
            d.mkdir()
        (self.bin / "radclient").write_text(FAKE_RADCLIENT)
        (self.bin / "sleep").write_text("#!/bin/sh\nexit 0\n")
        for f in self.bin.iterdir():
            f.chmod(0o755)

    def queue(self, kind: str, records: int, name: str = "detail-2026120512") -> None:
        d = self.buffer / kind
        d.mkdir(exist_ok=True)
        with (d / name).open("a") as fh:
            fh.write(RECORD * records)

    def run(self, **env) -> subprocess.CompletedProcess:
        base = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "FAKE_DIR": str(self.fake),
            "HEARTBEAT_BUFFER_DIR": str(self.buffer),
            "HEARTBEAT_SECRET": "per-start-secret",
            "HEARTBEAT_ITERATIONS": "1",
            "HEARTBEAT_START_DELAY": "0",
            "NODE_NAME": "node-7",
            "HEARTBEAT_VERSION_FILE": str(self.fake / "VERSION"),
            "HEARTBEAT_DICTIONARY_FILE": str(self.fake / "dictionaries"),
        }
        base.update(env)
        return subprocess.run(
            ["bash", str(SCRIPT)], env=base, capture_output=True, text=True, timeout=30
        )

    def calls(self, kind: str) -> list[str]:
        f = self.fake / f"{kind}.stdin"
        if not f.exists():
            return []
        return [c for c in f.read_text().split("----\n") if c]

    def args(self, kind: str) -> list[str]:
        f = self.fake / f"{kind}.args"
        return f.read_text().splitlines() if f.exists() else []


@pytest.fixture
def sender(tmp_path: Path) -> Sender:
    return Sender(tmp_path)


def _attr(packet: str, name: str) -> str:
    m = re.search(rf"^{re.escape(name)} = (.*)$", packet, re.M)
    assert m, f"{name} missing in packet:\n{packet}"
    return m.group(1).strip()


# ---------------------------------------------------------------- sender ---


def test_backlog_counts_records_in_acct_and_postauth(sender: Sender):
    sender.queue("acct", 3)
    sender.queue("acct", 1, name="detail-2026120513")
    sender.queue("postauth", 2)
    assert sender.run().returncode == 0
    (packet,) = sender.calls("acct")
    assert _attr(packet, "Acct-Input-Packets") == "6"


def test_backlog_ignores_the_heartbeat_queue(sender: Sender):
    sender.queue("heartbeat", 4)
    sender.queue("acct", 1)
    assert sender.run().returncode == 0
    assert _attr(sender.calls("acct")[0], "Acct-Input-Packets") == "1"


def test_backlog_is_zero_without_buffer_directories(sender: Sender):
    assert sender.run().returncode == 0
    assert _attr(sender.calls("acct")[0], "Acct-Input-Packets") == "0"


def test_backlog_counts_files_being_replayed(sender: Sender):
    # The detail reader renames a file to detail-*.work while it replays it.
    sender.queue("acct", 2, name="detail-2026120512.work")
    assert sender.run().returncode == 0
    assert _attr(sender.calls("acct")[0], "Acct-Input-Packets") == "2"


def test_status_ok_when_status_server_answers(sender: Sender):
    assert sender.run(RADIUS_STATUS_SECRET="s3cret", RADIUS_STATUS_PORT="18999").returncode == 0
    assert _attr(sender.calls("acct")[0], "Connect-Info").strip('"') == "ok"
    (probe_args,) = sender.args("status")
    assert "127.0.0.1:18999" in probe_args and "s3cret" in probe_args
    assert "Message-Authenticator = 0x00" in sender.calls("status")[0]


def test_status_failed_when_status_server_does_not_answer(sender: Sender):
    (sender.fake / "status_fail").write_text("")
    assert sender.run(RADIUS_STATUS_SECRET="s3cret").returncode == 0
    assert _attr(sender.calls("acct")[0], "Connect-Info").strip('"') == "failed"


def test_status_disabled_without_secret(sender: Sender):
    assert sender.run(RADIUS_STATUS_SECRET="").returncode == 0
    assert _attr(sender.calls("acct")[0], "Connect-Info").strip('"') == "disabled"
    assert sender.calls("status") == []


def test_packet_goes_to_the_local_heartbeat_listener(sender: Sender):
    assert sender.run().returncode == 0
    (args,) = sender.args("acct")
    assert "127.0.0.1:18122" in args
    assert "per-start-secret" in args
    packet = sender.calls("acct")[0]
    assert _attr(packet, "Message-Authenticator") == "0x00"
    assert re.fullmatch(r"\d{10,}", _attr(packet, "Event-Timestamp"))
    assert "Acct-Status-Type" in packet


def test_packet_carries_the_version_from_the_version_file(sender: Sender):
    # #249: the image's radius/VERSION reaches node_heartbeats.app_version.
    (sender.fake / "VERSION").write_text("1.12.0\n")
    assert sender.run().returncode == 0
    assert _attr(sender.calls("acct")[0], "Acct-Multi-Session-Id") == '"1.12.0"'


def test_packet_has_no_version_without_a_version_file(sender: Sender):
    assert sender.run().returncode == 0
    assert "Acct-Multi-Session-Id" not in sender.calls("acct")[0]


@pytest.mark.parametrize("content", ["", "latest", '1.2.3" , x', "1.2", "1.2.3.4"])
def test_packet_has_no_version_when_the_file_is_not_x_y_z(sender: Sender, content: str):
    (sender.fake / "VERSION").write_text(content)
    assert sender.run().returncode == 0
    assert "Acct-Multi-Session-Id" not in sender.calls("acct")[0]


@pytest.mark.parametrize("state", ["ok", "kept", "failed"])
def test_packet_carries_the_dictionaries_in_use(sender: Sender, state: str):
    # #378: written by radius/dictionaries.pl, stored in dictionary_report.
    (sender.fake / "dictionaries").write_text(f"0123456789abcdef:{state}\n")
    assert sender.run().returncode == 0
    assert _attr(sender.calls("acct")[0], "Filter-Id") == f'"0123456789abcdef:{state}"'


@pytest.mark.parametrize("content", [None, "", "0123456789abcdef", "xyz:ok", '0123456789abcdef:ok" , x'])
def test_packet_has_no_dictionaries_without_a_valid_report(sender: Sender, content):
    if content is not None:
        (sender.fake / "dictionaries").write_text(content)
    assert sender.run().returncode == 0
    assert "Filter-Id" not in sender.calls("acct")[0]


def test_port_is_configurable(sender: Sender):
    assert sender.run(HEARTBEAT_PORT="19000").returncode == 0
    assert "127.0.0.1:19000" in sender.args("acct")[0]


def test_secret_is_never_logged(sender: Sender):
    result = sender.run(HEARTBEAT_SECRET="never-print-me", RADIUS_STATUS_SECRET="status-secret")
    assert "never-print-me" not in result.stdout + result.stderr
    assert "status-secret" not in result.stdout + result.stderr


def test_loop_survives_a_failed_send_and_keeps_sending(sender: Sender):
    (sender.fake / "fail_sends").write_text("1")
    result = sender.run(HEARTBEAT_ITERATIONS="3")
    assert result.returncode == 0
    assert len(sender.calls("acct")) == 3
    assert "failed" in result.stdout.lower()


def test_loop_survives_a_missing_radclient(sender: Sender):
    (sender.bin / "radclient").unlink()
    result = sender.run(HEARTBEAT_ITERATIONS="2")
    assert result.returncode == 0


@pytest.mark.parametrize("value", ["abc", "0", "-5", "1.5", "", "99999999"])
def test_invalid_interval_is_refused(sender: Sender, value: str):
    result = sender.run(HEARTBEAT_INTERVAL=value)
    assert result.returncode == 1
    assert "HEARTBEAT_INTERVAL" in result.stderr
    assert sender.calls("acct") == []


@pytest.mark.parametrize("value", ["abc", "0", "70000", ""])
def test_invalid_port_is_refused(sender: Sender, value: str):
    result = sender.run(HEARTBEAT_PORT=value)
    assert result.returncode == 1
    assert "HEARTBEAT_PORT" in result.stderr


def test_missing_secret_is_refused(sender: Sender):
    result = sender.run(HEARTBEAT_SECRET="")
    assert result.returncode == 1
    assert "HEARTBEAT_SECRET" in result.stderr


def test_validate_flag_checks_without_sending(sender: Sender):
    env = {
        "PATH": f"{sender.bin}:/usr/bin:/bin",
        "FAKE_DIR": str(sender.fake),
        "HEARTBEAT_SECRET": "x",
        "HEARTBEAT_INTERVAL": "nope",
    }
    bad = subprocess.run(["bash", str(SCRIPT), "--validate"], env=env, capture_output=True, text=True)
    assert bad.returncode == 1
    env["HEARTBEAT_INTERVAL"] = "30"
    ok = subprocess.run(["bash", str(SCRIPT), "--validate"], env=env, capture_output=True, text=True)
    assert ok.returncode == 0
    assert sender.calls("acct") == []


def test_script_is_posix_sh_and_passes_dash(sender: Sender):
    # The container runs it with /bin/sh (dash); bash is only the test shell.
    assert SCRIPT.read_text().startswith("#!/bin/sh")
    sh = subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert sh.returncode == 0, sh.stderr


# ----------------------------------------------------------- site config ---


def _site() -> str:
    return SITE.read_text()


def _server_block(text: str, name: str) -> str:
    start = text.index(f"server {name} {{")
    nxt = text.find("\nserver ", start + 1)
    return text[start:] if nxt == -1 else text[start:nxt]


def test_heartbeat_listener_is_loopback_only():
    block = _server_block(_site(), "heartbeat")
    assert re.search(r"type\s*=\s*acct", block)
    assert re.search(r"ipv4addr\s*=\s*127\.0\.0\.1", block)
    assert "$ENV{HEARTBEAT_PORT}" in block
    assert not re.search(r"ipaddr\s*=\s*\*|ipv4addr\s*=\s*\*|0\.0\.0\.0", block)
    client = re.search(r"client\s+\w+\s*\{(.*?)\n\t\}", block, re.S).group(1)
    assert re.search(r"ipaddr\s*=\s*127\.0\.0\.1", client)
    assert "$ENV{HEARTBEAT_SECRET}" in client
    assert "adminsecret" not in _site()


def test_heartbeat_server_writes_only_the_heartbeat_queue():
    block = _server_block(_site(), "heartbeat")
    assert "buffer_heartbeat" in block
    for forbidden in ("buffer_acct", "buffer_postauth", "sql_primary", "post-auth"):
        assert forbidden not in block
    assert "buffer_acct" not in _site() and "buffer_postauth" not in _site()


def test_heartbeat_lag_is_read_from_the_local_sql_on_a_replica():
    block = _server_block(_site(), "heartbeat")
    assert "$ENV{NODE_ROLE}" in block and "replica" in block
    assert "%{sql:" in block
    assert re.search(
        r"TIMESTAMPDIFF\(SECOND,\s*beat_at,\s*UTC_TIMESTAMP\(6\)\).*FROM ha_beacon WHERE id = 1", block
    )


def test_buffer_heartbeat_module_has_its_own_directory():
    text = BUFFER_MOD.read_text()
    m = re.search(r"detail buffer_heartbeat \{(.*?)\n\}", text, re.S)
    assert m, "detail buffer_heartbeat missing"
    body = m.group(1)
    assert "${radacctdir}/buffer/heartbeat/detail-%Y%m%d%H" in body
    assert "locking = yes" in body
    assert "permissions = 0600" in body
    assert 'header = "%t"' in body
    assert "Message-Authenticator" in body


def test_existing_acct_and_postauth_buffers_are_untouched():
    text = BUFFER_MOD.read_text()
    acct = re.search(r"detail buffer_acct \{(.*?)\n\}", text, re.S).group(1)
    post = re.search(r"detail buffer_postauth \{(.*?)\n\}", text, re.S).group(1)
    assert "buffer/acct/detail-%Y%m%d%H" in acct and "heartbeat" not in acct
    assert "buffer/postauth/detail-%Y%m%d%H" in post and "heartbeat" not in post
    # The heartbeat design adds no query to the sql module and no listener to
    # the acct/postauth replay servers.
    assert "heartbeat" not in SQL_MODULE.read_text()
    assert "heartbeat" not in BUFFERED_SQL.read_text()
    assert "heartbeat" not in DEFAULT_SITE.read_text()
    assert "sql_primary\n" in BUFFERED_SQL.read_text()
    assert "sql_primary.post-auth" in BUFFERED_SQL.read_text()


def test_replay_listener_reads_only_the_heartbeat_queue():
    block = _server_block(_site(), "buffered-heartbeat")
    assert "type = detail" in block
    assert "${radacctdir}/buffer/heartbeat/detail-*" in block
    assert "buffer/acct" not in block and "buffer/postauth" not in block
    assert "retry_interval" in block


def _upsert() -> str:
    block = _server_block(_site(), "buffered-heartbeat")
    m = re.search(r"%\{sql_primary:(INSERT INTO node_heartbeats.*?)\}\"", block, re.S)
    assert m, "upsert through sql_primary missing"
    return m.group(1)


def test_upsert_is_keyed_by_node_and_uses_the_node_identity():
    q = _upsert()
    assert "ON DUPLICATE KEY UPDATE" in q
    assert "'$ENV{NODE_NAME}'" in q and "$ENV{NODE_ROLE}" in q
    assert "UTC_TIMESTAMP(6)" in q


def test_upsert_sets_first_seen_only_on_insert():
    q = _upsert()
    insert_part, update_part = q.split("ON DUPLICATE KEY UPDATE")
    assert "first_seen_at" in insert_part
    assert "first_seen_at" not in update_part


def test_upsert_keeps_stored_columns_for_a_late_replay():
    q = _upsert()
    update_part = q.split("ON DUPLICATE KEY UPDATE")[1]
    assignments = [a.strip() for a in re.split(r",\s*(?=[a-z_]+\s*=)", update_part)]
    cols = [a.split("=")[0].strip() for a in assignments]
    assert cols == [
        "node_role",
        "received_at",
        "replication_lag_seconds",
        "queue_backlog",
        "status_server",
        "app_version",
        "update_order_id",
        "update_state",
        "sent_at",
    ], cols
    # MariaDB evaluates the assignments left to right and later ones see the
    # earlier results, so sent_at must be last or the comparison breaks.
    for a in assignments[:-1]:
        assert re.search(r"IF\(VALUES\(sent_at\) >= sent_at, VALUES\(\w+\), \w+\)", a), a
    assert re.search(r"IF\(VALUES\(sent_at\) >= sent_at, VALUES\(sent_at\), sent_at\)", assignments[-1])


def test_upsert_values_are_not_taken_raw_from_the_packet():
    block = _server_block(_site(), "buffered-heartbeat")
    q = _upsert()
    # Every packet value reaches SQL as an integer or as a fixed literal.
    assert "%{integer:Event-Timestamp}" in q
    assert "Connect-Info" not in q
    assert re.search(r"Connect-Info\s*==\s*\"ok\"", block)
    assert "NULL" in block  # unknown lag/backlog
    assert re.search(r"fail", block)  # a failed write stays queued


def test_upsert_stores_the_version_only_as_a_validated_literal():
    # #249: Acct-Multi-Session-Id carries the node version; only X.Y.Z
    # reaches SQL, anything else is stored as NULL.
    block = _server_block(_site(), "buffered-heartbeat")
    q = _upsert()
    insert_part = q.split("ON DUPLICATE KEY UPDATE")[0]
    assert "app_version" in insert_part
    assert "Acct-Multi-Session-Id" not in q
    pattern = r"&Acct-Multi-Session-Id =~ /^([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})$/"
    assert pattern in block, block
    # Quotes live in the template: the sql module would escape a quote
    # carried in the value.
    assert "NULLIF('%{control:Tmp-String-5}', '')" in insert_part


def test_upsert_failure_is_not_acknowledged():
    block = _server_block(_site(), "buffered-heartbeat")
    assert re.search(r"=~\s*/\^\[0-9\]\+\$/", block)
    assert re.search(r"else\s*\{[^}]*fail", block, re.S)


# ----------------------------------------------------------- deployment ---


def test_entrypoint_starts_the_sender_in_the_background_before_exec():
    text = ENTRYPOINT.read_text()
    start = text.index("heartbeat.sh")
    assert start < text.rindex('exec "$@"')
    assert re.search(r"heartbeat\.sh[^\n]*&\s*$", text, re.M), "sender must run in the background"
    assert "--validate" in text
    assert "HEARTBEAT_SECRET" in text and "/dev/urandom" in text
    assert "export HEARTBEAT_SECRET" in text or re.search(r"export [^\n]*HEARTBEAT_SECRET", text)
    assert '"$BUFFER_DIR/heartbeat"' in text
    assert re.search(r"chmod 700[^\n]*\$BUFFER_DIR/heartbeat", text)
    assert "echo \"$HEARTBEAT_SECRET\"" not in text and "echo $HEARTBEAT_SECRET" not in text


def test_dockerfile_installs_the_sender_and_enables_the_site():
    text = DOCKERFILE.read_text()
    assert "COPY sites/heartbeat /etc/raddb/sites-enabled/heartbeat" in text
    assert "heartbeat.sh /usr/local/lib/zr/heartbeat.sh" in text
    assert "chmod +x /usr/local/lib/zr/heartbeat.sh" in text
    assert "COPY mods/buffer /etc/raddb/mods-enabled/buffer" in text
    assert "COPY VERSION /usr/local/lib/zr/VERSION" in text  # #249


def test_compose_passes_the_heartbeat_settings_to_the_radius_container():
    env = yaml.safe_load(COMPOSE.read_text())["services"]["radius"]["environment"]
    assert "HEARTBEAT_INTERVAL" in env and "HEARTBEAT_PORT" in env
    assert str(env["HEARTBEAT_INTERVAL"]).endswith(":-60}\"") or "60" in str(env["HEARTBEAT_INTERVAL"])
    assert "18122" in str(env["HEARTBEAT_PORT"])
    # The heartbeat queue lives under the existing radius_buffer volume.
    volumes = yaml.safe_load(COMPOSE.read_text())["services"]["radius"]["volumes"]
    assert "radius_buffer:/var/log/freeradius/radacct/buffer" in volumes
