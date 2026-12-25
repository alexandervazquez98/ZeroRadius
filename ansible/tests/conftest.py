import io
import json
import os
import sys
import threading
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "collections"))

from zr_runner import runner  # noqa: E402
from zr_runner.config import Config  # noqa: E402
from zr_runner.server import Service, make_handler  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

TOKEN = "t0ken-for-tests"
PASSWORD = "p@ss w/rd&1+\"x"  # exercises URL and JSON encodings
ENABLE = "en4ble!secret"


def make_host(**over):
    host = {
        "name": "nas-1",
        "host": "10.0.0.5",
        "port": 22,
        "platform": "ios",
        "username": "admin",
        "password": PASSWORD,
        "enable_secret": ENABLE,
        "host_key": None,
    }
    host.update(over)
    return host


def make_body(**over):
    body = {
        "run_id": "run-abc123",
        "playbook": "zr_show_version",
        "extravars": {},
        "timeout_seconds": 60,
        "hosts": [make_host()],
    }
    body.update(over)
    return body


class FakeResult:
    def __init__(self, status="successful", rc=0, stats=None, events=None, stdout=""):
        self.status = status
        self.rc = rc
        self.stats = stats if stats is not None else {"ok": {"nas-1": 3}, "processed": {"nas-1": 1}}
        self.events = events if events is not None else []
        self.stdout = io.StringIO(stdout)


class FakeAnsible:
    """Replaces runner._ansible_run: records what the runner prepared on disk."""

    def __init__(self, result=None, raises=None, block=None):
        self.result = result or FakeResult()
        self.raises = raises
        self.block = block  # (started_event, release_event)
        self.calls = []
        self.seen = {}

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        run_dir = kwargs["private_data_dir"]
        self.seen["run_dir"] = run_dir
        self.seen["mode"] = os.stat(run_dir).st_mode & 0o777
        with open(kwargs["inventory"]) as fh:
            self.seen["inventory"] = fh.read()
        if self.block:
            started, release = self.block
            started.set()
            release.wait(10)
        if self.raises:
            raise self.raises
        return self.result


@pytest.fixture
def run_base(tmp_path):
    return str(tmp_path / "zr-ansible")


@pytest.fixture
def cfg(run_base):
    return Config(token=TOKEN, run_base=run_base, playbook_dir="/opt/zr/playbooks",
                  resolver=lambda host: ["127.0.0.1"])


@pytest.fixture
def fake(monkeypatch):
    fake = FakeAnsible()
    monkeypatch.setattr(runner, "_ansible_run", fake)
    return fake


@pytest.fixture
def server(cfg):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Service(cfg)))
    srv.daemon_threads = True
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def post(server, body, token=TOKEN, raw=None, path="/v2/runs"):
    data = raw if raw is not None else json.dumps(body).encode()
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (server.server_port, path), data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if token is not None:
        req.add_header("X-ZR-Ansible-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def get(server, path):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (server.server_port, path), timeout=5) as resp:
        return resp.status, json.loads(resp.read())
