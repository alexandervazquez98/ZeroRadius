"""zr_local_account.yml end to end against a stub zr.moxa collection (no device is contacted),
plus an offline check of the per-platform CLI lines (S10)."""
import json
import os
import shutil
import tempfile

import pytest
import yaml
from conftest import make_host
from jinja2 import Environment

from zr_runner import runner
from zr_runner.config import Config
from zr_runner.validation import parse_request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAYBOOK = os.path.join(ROOT, "playbooks", "zr_local_account.yml")
# The stub zr.moxa goes first; the vendor collections (ansible/requirements.yml) must be
# resolvable through ANSIBLE_COLLECTIONS_PATH, otherwise the playbook cannot even load.
EXTRA_COLLECTIONS = [p for p in os.environ.get("ANSIBLE_COLLECTIONS_PATH", "").split(os.pathsep) if p]
pytestmark = pytest.mark.skipif(
    not shutil.which("ansible-playbook") or not EXTRA_COLLECTIONS,
    reason="needs ansible-playbook and ANSIBLE_COLLECTIONS_PATH with the pinned collections")
PW = "Zr-n3w_pass-0123"

STUB_COMMAND = '''
from ansible.module_utils.basic import AnsibleModule
import json, os


def main():
    m = AnsibleModule(argument_spec=dict(host=dict(), port=dict(type="int"), username=dict(),
                      password=dict(no_log=True), commands=dict(type="list", elements="str")))
    assert all(c.startswith("show") for c in m.params["commands"])
    users = json.load(open(os.environ["ZR_STUB_STATE"]))
    out = "hostname X\\n" + "".join("username %s password %s privilege %s\\n" % (u, "a" * 64, p) for u, p in users.items())
    m.exit_json(changed=False, stdout=[out], stdout_lines=[out.split("\\n")])


main()
'''

STUB_CONFIG = '''
from ansible.module_utils.basic import AnsibleModule
import json, os


def main():
    m = AnsibleModule(argument_spec=dict(host=dict(), port=dict(type="int"), username=dict(),
                      password=dict(no_log=True), lines=dict(type="list", elements="str"),
                      save=dict(type="bool", default=False), timeout=dict(type="int", default=30)))
    path = os.environ["ZR_STUB_STATE"]
    users = json.load(open(path))
    with open(os.environ["ZR_STUB_LOG"], "a") as log:
        for line in m.params["lines"]:
            log.write(line + "\\n")
            parts = line.split()
            if os.environ.get("ZR_STUB_REJECT"):
                m.fail_json(msg="rejected %s" % line)
            if parts[0] == "username" and not os.environ.get("ZR_STUB_DROP_CREATE"):
                users[parts[1]] = parts[parts.index("privilege") + 1]
            elif parts[0] == "no":
                users.pop(parts[2], None)
    assert m.params["save"] is False
    json.dump(users, open(path, "w"))
    m.exit_json(changed=True)


main()
'''


@pytest.fixture
def stub(monkeypatch):
    base = tempfile.mkdtemp(prefix="zrs.", dir="/tmp")  # short path: ansible local RPC
    mod = os.path.join(base, "col", "ansible_collections", "zr", "moxa", "plugins", "modules")
    os.makedirs(mod)
    os.makedirs(os.path.join(base, "col", "ansible_collections", "zr", "moxa", "meta"))
    for name, src in (("moxa_command", STUB_COMMAND), ("moxa_config", STUB_CONFIG)):
        with open(os.path.join(mod, name + ".py"), "w") as fh:
            fh.write(src)
    with open(os.path.join(base, "col", "ansible_collections", "zr", "moxa", "meta", "runtime.yml"), "w") as fh:
        fh.write("requires_ansible: '>=2.14'\n")
    state, log = os.path.join(base, "state.json"), os.path.join(base, "log.txt")
    json.dump({"admin": "1", "zrold": "1"}, open(state, "w"))
    open(log, "w").close()
    for key, val in (("ZR_STUB_STATE", state), ("ZR_STUB_LOG", log)):
        monkeypatch.setenv(key, val)
    cfg = Config(token="x", run_base=os.path.join(base, "run"), playbook_dir=os.path.join(ROOT, "playbooks"),
                 collections_path=os.pathsep.join([os.path.join(base, "col")] + EXTRA_COLLECTIONS))
    yield cfg, state, log
    shutil.rmtree(base, ignore_errors=True)


def run(cfg, action, account=None):
    host = make_host(platform="moxa", enable_secret=None)
    if account is not None:
        host["account"] = account
    body = {"run_id": "r1", "playbook": "zr_local_account", "extravars": {"zr_action": action},
            "timeout_seconds": 120, "hosts": [host]}
    resp = runner.execute_run(parse_request(json.dumps(body).encode()), cfg)
    assert PW not in json.dumps(resp)
    info = resp["hosts"]["nas-1"]
    assert info["status"] != "failed", resp["output"][-1500:]
    return resp, json.loads(info["msg"])


ACCT = {"new_username": "zrab12cd", "new_password": PW, "old_username": "zrold"}


def test_check_reports_presence(stub):
    cfg, _, _ = stub
    resp, msg = run(cfg, "check", {"new_username": None, "new_password": None, "old_username": "zrold"})
    assert msg == {"action": "check", "ok": True, "old_present": True, "new_present": None}
    resp, msg = run(cfg, "check", ACCT)
    assert msg == {"action": "check", "ok": True, "old_present": True, "new_present": False}


def test_create_confirms_with_privilege_and_sends_the_s10_line(stub):
    cfg, state, log = stub
    resp, msg = run(cfg, "create", ACCT)
    assert msg == {"action": "create", "ok": True, "cleanup": "none", "reason": None}
    assert open(log).read().splitlines() == ["username zrab12cd password %s privilege 1" % PW]
    assert json.load(open(state))["zrab12cd"] == "1"
    assert PW not in resp["output"]


def test_create_not_confirmed_removes_the_account_again(stub, monkeypatch):
    cfg, state, log = stub
    monkeypatch.setenv("ZR_STUB_DROP_CREATE", "1")
    resp, msg = run(cfg, "create", ACCT)
    assert msg == {"action": "create", "ok": False, "cleanup": "removed",
                   "reason": "account not confirmed in running-config"}
    assert open(log).read().splitlines()[-1] == "no username zrab12cd"


def test_create_with_wrong_privilege_is_not_confirmed(stub, monkeypatch):
    cfg, state, _ = stub
    # A line with another privilege must not count as confirmed.
    json.dump({"admin": "1", "zrab12cd": "15"}, open(state, "w"))
    monkeypatch.setenv("ZR_STUB_DROP_CREATE", "1")
    resp, msg = run(cfg, "create", ACCT)
    assert msg["ok"] is False and msg["cleanup"] == "removed"


def test_create_rejected_reports_reason_and_cleanup(stub, monkeypatch):
    cfg, _, _ = stub
    monkeypatch.setenv("ZR_STUB_REJECT", "1")
    resp, msg = run(cfg, "create", ACCT)
    assert msg["ok"] is False and msg["reason"] == "command rejected" and msg["cleanup"] == "failed"
    assert resp["hosts"]["nas-1"]["status"] != "failed"  # logic outcome, not a host failure


def test_delete_removes_and_confirms(stub):
    cfg, state, log = stub
    resp, msg = run(cfg, "delete", ACCT)
    assert msg == {"action": "delete", "ok": True, "reason": None}
    assert open(log).read().splitlines() == ["no username zrold"]
    assert "zrold" not in json.load(open(state))


def test_delete_of_a_user_that_stays_reports_it(stub, monkeypatch):
    cfg, state, _ = stub
    json.dump({"admin": "1", "zrold": "1"}, open(state, "w"))
    monkeypatch.setenv("ZR_STUB_REJECT", "1")
    resp, msg = run(cfg, "delete", ACCT)
    assert msg == {"action": "delete", "ok": False, "reason": "command rejected"}


# ---- offline CLI lines per platform (S10) --------------------------------------------

EXPECTED = {
    "ios": ("username U privilege 15 algorithm-type scrypt secret P", "no username U"),
    "nxos": ("username U password P role network-admin", "no username U"),
    "aoscx": ("user U group administrators password plaintext P", "no user U"),
    "routeros": ("/user add name=U group=full password=P", "/user remove [find name=U]"),
    "moxa": ("username U password P privilege 1", "no username U"),
}


@pytest.mark.parametrize("platform", sorted(EXPECTED))
def test_rendered_cli_lines_match_the_contract(platform):
    play = yaml.safe_load(open(PLAYBOOK))[0]["vars"]
    env = Environment()

    def render(template):
        return env.from_string(template).render(zr_new_user="U", zr_new_password="P", zr_old_user="U")

    create, remove = EXPECTED[platform]
    assert render(play["zr_create_cmd"][platform]) == create
    assert render(play["zr_delete_cmd"][platform]) == remove
    assert render(play["zr_cleanup_cmd"][platform]) == remove


def test_every_task_with_the_password_has_no_log():
    tasks = yaml.safe_load(open(PLAYBOOK))[0]["tasks"]
    for task in tasks:
        if "zr_new_password" in json.dumps(task) or "zr_apply_cmd" in json.dumps(task) or "zr_cleanup_cmd" in json.dumps(task):
            assert task.get("no_log") is True, task["name"]
