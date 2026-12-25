"""SSH host keys (#389): the stored key is checked inside the connection, before authentication."""
import os
import subprocess
import sys

import pytest

paramiko = pytest.importorskip("paramiko")

from conftest import FakeResult, make_body, make_host, post  # noqa: E402
from fake_sshd import FakeSSHD, host_key, stored  # noqa: E402

from zr_runner import hostkeys, runner  # noqa: E402
from zr_runner.validation import ValidationError, parse_request  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# One connection in its own interpreter, set up as the runner sets up ansible.
CLIENT = """
import sys, paramiko
client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    client.connect("127.0.0.1", port=int(sys.argv[1]), username="u", password="p",
                   allow_agent=False, look_for_keys=False, timeout=10)
except paramiko.SSHException as exc:
    print("REFUSED", exc)
else:
    print("CONNECTED", client.get_transport().get_remote_server_key().get_base64())
    client.close()
"""


@pytest.fixture
def sshd():
    servers = []

    def start(*keys, **kwargs):
        servers.append(FakeSSHD(*keys, **kwargs))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


@pytest.fixture
def run_dir(tmp_path):
    os.mkdir(tmp_path / "hostkeys")
    return str(tmp_path / "hostkeys")


def expect(run_dir, port, key=None, name="nas-1"):
    hostkeys.write_expected(run_dir, [{"name": name, "host": "127.0.0.1", "port": port,
                                       "host_key": stored(key) if key else None}])


def connect(run_dir, port, code=CLIENT):
    env = dict(os.environ, **hostkeys.environment(run_dir))
    out = subprocess.run([sys.executable, "-c", code, str(port)], env=env, capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout


def test_the_stored_key_connects(sshd, run_dir):
    server = sshd(host_key("rsa"))
    expect(run_dir, server.port, host_key("rsa"))
    assert connect(run_dir, server.port).startswith("CONNECTED")
    assert server.auth_attempts == ["password"]
    assert hostkeys.reported(run_dir, "nas-1") == (stored(host_key("rsa")), False)


def test_a_changed_key_sends_no_authentication(sshd, run_dir):
    server = sshd(host_key("rsa", 1))
    expect(run_dir, server.port, host_key("rsa"))
    out = connect(run_dir, server.port)
    assert out.startswith("REFUSED") and hostkeys.CHANGED in out
    assert server.auth_attempts == []
    assert hostkeys.reported(run_dir, "nas-1") == (stored(host_key("rsa", 1)), True)


@pytest.mark.parametrize("kind", ["rsa", "ecdsa"])
def test_the_stored_type_is_the_one_negotiated(sshd, run_dir, kind):
    server = sshd(host_key("rsa"), host_key("ecdsa"))
    expect(run_dir, server.port, host_key(kind))
    assert connect(run_dir, server.port).split()[1] == host_key(kind).get_base64()
    assert server.auth_attempts == ["password"]


def test_a_device_that_no_longer_offers_the_stored_type_counts_as_changed(sshd, run_dir):
    server = sshd(host_key("rsa"))
    expect(run_dir, server.port, host_key("ecdsa"))
    assert connect(run_dir, server.port).startswith("REFUSED")
    assert server.auth_attempts == []
    assert hostkeys.reported(run_dir, "nas-1") == (stored(host_key("rsa")), True)


def test_a_device_with_only_ssh_rsa_keeps_working(sshd, run_dir):
    server = sshd(host_key("rsa"), algorithms=["ssh-rsa"])
    expect(run_dir, server.port, host_key("rsa"))
    assert connect(run_dir, server.port).startswith("CONNECTED")
    assert server.transports[0].host_key_type == "ssh-rsa"


def test_the_first_key_is_pinned_for_the_rest_of_the_run(sshd, run_dir):
    server = sshd(host_key("rsa"))
    expect(run_dir, server.port)
    assert connect(run_dir, server.port).startswith("CONNECTED")
    server.keys = [host_key("rsa", 1)]
    assert connect(run_dir, server.port).startswith("REFUSED")
    assert server.auth_attempts == ["password"]
    assert hostkeys.reported(run_dir, "nas-1") == (stored(host_key("rsa", 1)), True)


def test_a_connection_to_an_address_without_an_entry_is_refused(sshd, run_dir):
    server = sshd(host_key("rsa"))
    expect(run_dir, server.port + 1)
    assert connect(run_dir, server.port).startswith("REFUSED")
    assert server.auth_attempts == []


@pytest.mark.parametrize("known, result", [("127.0.0.1", "CONNECTED"), ("other.invalid", "REFUSED")])
def test_a_host_that_does_not_resolve_only_stops_itself(sshd, run_dir, known, result):
    server = sshd(host_key("rsa"))
    hostkeys.write_expected(run_dir, [
        {"name": "nas-%d" % n, "host": host, "port": server.port, "host_key": stored(host_key("rsa"))}
        for n, host in enumerate(("no-such-host.invalid", known))])
    assert connect(run_dir, server.port).startswith(result)
    assert server.auth_attempts == (["password"] if result == "CONNECTED" else [])


def test_an_unreadable_store_refuses(sshd, run_dir):
    server = sshd(host_key("rsa"))
    assert connect(run_dir, server.port).startswith("REFUSED")
    assert server.auth_attempts == []


NETMIKO = """
import sys
from ansible_collections.zr.moxa.plugins.module_utils import moxa_netmiko
try:
    moxa_netmiko.connect("127.0.0.1", int(sys.argv[1]), "u", "p", timeout=10).disconnect()
    print("CONNECTED")
except Exception as exc:
    print("REFUSED", exc)
"""


@pytest.mark.parametrize("which, attempts", [(0, ["password"]), (1, [])])
def test_the_moxa_netmiko_path(sshd, run_dir, monkeypatch, which, attempts):
    pytest.importorskip("netmiko")
    monkeypatch.setenv("PYTHONPATH", os.path.join(ROOT, "collections"))
    server = sshd(host_key("rsa", which), algorithms=["ssh-rsa"])
    expect(run_dir, server.port, host_key("rsa"))
    out = connect(run_dir, server.port, NETMIKO)
    assert server.auth_attempts == attempts
    assert out.startswith("CONNECTED" if which == 0 else "REFUSED"), out


def test_the_moxa_path_refuses_to_connect_without_the_check(sshd):
    pytest.importorskip("netmiko")
    from ansible_collections.zr.moxa.plugins.module_utils import moxa_netmiko

    server = sshd(host_key("rsa"))
    with pytest.raises(RuntimeError, match="host key check"):
        moxa_netmiko.connect("127.0.0.1", server.port, "u", "p", timeout=5)
    assert server.auth_attempts == []


# ── the runner ────────────────────────────────────────────────────────────────


def test_every_host_must_say_which_key_it_expects():
    body = make_body()
    del body["hosts"][0]["host_key"]
    for hosts in (body["hosts"], [make_host(host_key={"key_type": "ssh-rsa"})],
                  [make_host(host_key={"key_type": "x y", "public_key": "AAAA"})]):
        with pytest.raises(ValidationError):
            parse_request(__import__("json").dumps(make_body(hosts=hosts)).encode())


def test_the_old_path_is_gone(server, fake):
    assert post(server, make_body(), path="/runs")[0] == 404
    assert fake.calls == []


def test_the_runner_reports_offered_keys_and_fails_a_changed_host(server, fake, monkeypatch):
    def ansible(**kwargs):
        run_dir = kwargs["envvars"][hostkeys.ENV]
        hostkeys.record(run_dir, "nas-1", stored(host_key("rsa", 1)), changed=True)
        hostkeys.record(run_dir, "nas-2", stored(host_key("rsa")), changed=False)
        return FakeResult(stats={"ok": {"nas-1": 1, "nas-2": 1}, "processed": {"nas-1": 1, "nas-2": 1}})

    monkeypatch.setattr(runner, "_ansible_run", ansible)
    body = make_body(hosts=[make_host(), make_host(name="nas-2", host="192.0.2.6")])
    hosts = post(server, body)[1]["hosts"]
    assert hosts["nas-1"] == {"status": "failed", "msg": hostkeys.CHANGED,
                              "host_key": stored(host_key("rsa", 1))}
    assert hosts["nas-2"]["status"] == "ok" and hosts["nas-2"]["host_key"] == stored(host_key("rsa"))


def test_nothing_runs_when_the_check_cannot_be_active(server, fake, monkeypatch):
    monkeypatch.setattr(runner, "_check_active", lambda env: False)
    result = post(server, make_body())[1]
    assert result["status"] == "error" and fake.calls == []
    assert "host key check" in result["hosts"]["nas-1"]["msg"]


def test_the_check_is_active_in_the_interpreter_the_runner_uses(run_dir):
    assert runner._check_active(hostkeys.environment(run_dir)) is True
    assert runner._check_active({}) is False


# ── ansible end to end ──────────────────────────────────────────────────────────

COLLECTIONS = os.environ.get("ANSIBLE_COLLECTIONS_PATH", "")


@pytest.mark.skipif(not COLLECTIONS, reason="needs the pinned collections")
@pytest.mark.parametrize("platform", ["ios", "moxa"])  # network_cli, and our Netmiko modules
@pytest.mark.parametrize("which, attempts, status", [(0, True, "ok"), (1, False, "failed")])
def test_ansible_checks_the_key_before_authenticating(sshd, which, attempts, status, platform):
    import tempfile

    from zr_runner.config import Config

    server = sshd(host_key("rsa", which), algorithms=["ssh-rsa"])
    base = tempfile.mkdtemp(prefix="zrk.", dir="/tmp")  # short path: ansible local RPC
    cfg = Config(token="x", run_base=os.path.join(base, "run"),
                 playbook_dir=os.path.join(ROOT, "playbooks"),
                 collections_path=os.path.join(ROOT, "collections") + os.pathsep + COLLECTIONS)
    body = make_body(hosts=[make_host(host="127.0.0.1", port=server.port, enable_secret=None, platform=platform,
                                      host_key=stored(host_key("rsa")))])
    result = runner.execute_run(parse_request(__import__("json").dumps(body).encode()), cfg)
    host = result["hosts"]["nas-1"]
    assert host["status"] == status, result["output"]
    assert bool(server.auth_attempts) is attempts
    assert host["host_key"] == stored(host_key("rsa", which))
