"""Oxidized 1.0.0's real SSH input against a real SSH server (#389).

Optional: needs ZR_OXIDIZED_RUBY, a command line that runs Ruby with the
``oxidized`` library loadable (for example ``ruby -I <oxidized>/lib``). The
backend is faked here; its decisions are tested with the backend.
"""
import json
import os
import shlex
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

paramiko = pytest.importorskip("paramiko")

from fake_sshd import FakeSSHD, host_key, stored  # noqa: E402

RUBY = os.environ.get("ZR_OXIDIZED_RUBY")
pytestmark = pytest.mark.skipif(not RUBY, reason="needs ZR_OXIDIZED_RUBY")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
INPUT = os.path.join(ROOT, "scripts", "oxidized", "input", "ssh.rb")

DRIVER = """
require 'oxidized'
Oxidized::Config.load(home_dir: ENV['OXIDIZED_HOME'])
Oxidized.mgr = Oxidized::Manager.new
node = Oxidized::Node.new(name: 'nas-1', ip: '127.0.0.1', model: 'ios', input: 'ssh',
                          username: 'u', password: 'p', vars: { 'ssh_port' => ARGV[0].to_i })
status, = node.run
puts({ status: status, type: node.err_type, reason: node.err_reason }.to_json)
"""


class Backend:
    """The two host key endpoints: trusts the first key, refuses another one."""

    def __init__(self, key=None):
        self.key, self.offered, self.down = key, [], False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, data):
                body = json.dumps(data).encode()
                self.send_response(500 if owner.down else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                assert urlparse(self.path).path == "/internal/oxidized/host-keys"
                assert self.headers["X-ZR-Oxidized-Token"] == "tok"
                self.answer({"key_type": owner.key and owner.key["key_type"]})

            def do_POST(self):
                form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                offered = {k: form[k][0] for k in ("key_type", "public_key")}
                owner.offered.append(offered)
                owner.key = owner.key or offered
                trusted = owner.key == offered
                self.answer({"trusted": trusted, "reason": None if trusted else "SSH host key changed: test"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def backup(tmp_path):
    started = []

    def run(backend, *keys, algorithms=None, override=True):
        server = FakeSSHD(*keys, algorithms=algorithms)
        started.extend([server.close, backend.server.shutdown])
        home = tmp_path / str(len(started))
        (home / "input").mkdir(parents=True)
        if override:
            (home / "input" / "ssh.rb").write_text(open(INPUT).read())
        header = home / "zr-token-header"
        header.write_text("X-ZR-Oxidized-Token: tok\n")
        # The settings entrypoint.sh writes that matter here.
        (home / "config").write_text(
            "---\nresolve_dns: false\ntimeout: 10\nretries: 0\nvars:\n  remove_secret: true\n"
            "input:\n  default: ssh\n  ssh:\n    secure: true\noutput:\n  default: file\n"
            "  file:\n    directory: %s\n" % (home / "out")
        )
        env = dict(os.environ, HOME=str(home), OXIDIZED_HOME=str(home),
                   ZR_TOKEN_HEADER_FILE=str(header),
                   ZR_BACKEND_URL="http://127.0.0.1:%d" % backend.server.server_port)
        out = subprocess.run(shlex.split(RUBY) + ["-e", DRIVER, str(server.port)], env=env,
                             capture_output=True, text=True, timeout=90)
        assert out.returncode == 0, out.stdout + out.stderr
        return json.loads(out.stdout.strip().splitlines()[-1]), server

    yield run
    for stop in started:
        stop()


@pytest.mark.parametrize("kind", ["rsa", "ecdsa"])
def test_the_stored_key_is_negotiated_and_backed_up(backup, kind):
    backend = Backend(stored(host_key(kind)))
    result, server = backup(backend, host_key("rsa"), host_key("ecdsa"))
    assert result["status"] == "success", result
    assert backend.offered == [stored(host_key(kind))]
    assert "password" in server.auth_attempts


def test_the_first_key_is_reported(backup):
    backend = Backend()
    result, _ = backup(backend, host_key("rsa"))
    assert result["status"] == "success", result
    assert backend.offered == [stored(host_key("rsa"))]


@pytest.mark.parametrize("keys, expected", [
    ((("rsa", 1),), ("rsa", 0)),  # another key
    ((("rsa", 0),), ("ecdsa", 0)),  # the stored type is not offered any more
])
def test_a_changed_key_sends_no_authentication(backup, keys, expected):
    result, server = backup(Backend(stored(host_key(*expected))), *[host_key(*k) for k in keys])
    assert result["status"] == "no_connection", result
    assert result["type"] == "Net::SSH::HostKeyError"
    assert result["reason"].startswith("SSH host key changed")
    assert server.auth_attempts == []


def test_a_device_with_only_ssh_rsa_keeps_working(backup):
    result, server = backup(Backend(stored(host_key("rsa"))), host_key("rsa"), algorithms=["ssh-rsa"])
    assert result["status"] == "success", result
    assert server.transports[0].host_key_type == "ssh-rsa"


def test_an_unreadable_store_sends_no_authentication(backup):
    backend = Backend()
    backend.down = True
    result, server = backup(backend, host_key("rsa"))
    assert result["status"] == "no_connection" and "cannot be read" in result["reason"], result
    assert server.auth_attempts == []


def test_without_the_override_nothing_is_sent_either(backup):
    result, server = backup(Backend(), host_key("rsa"), override=False)
    assert result["status"] == "no_connection", result
    assert server.auth_attempts == []
