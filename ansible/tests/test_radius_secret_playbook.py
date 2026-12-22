"""zr_radius_secret.yml end to end against a stub zr.moxa collection (no device is contacted),
plus an offline check of parsing and the per-platform CLI lines with real Ansible templating."""
import json
import os
import shutil
import subprocess
import tempfile

import pytest
import yaml
from conftest import make_host

from zr_runner import runner
from zr_runner.config import Config
from zr_runner.validation import parse_request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAYBOOK = os.path.join(ROOT, "playbooks", "zr_radius_secret.yml")
EXTRA_COLLECTIONS = [p for p in os.environ.get("ANSIBLE_COLLECTIONS_PATH", "").split(os.pathsep) if p]
pytestmark = pytest.mark.skipif(
    not shutil.which("ansible-playbook") or not EXTRA_COLLECTIONS,
    reason="needs ansible-playbook and ANSIBLE_COLLECTIONS_PATH with the pinned collections")
SECRET = "Ab3dEf6hIj9kLm2Nop5Qr8StUv1WxYz0"
SERVERS = ["10.0.0.1", "10.0.0.2"]

STUB_COMMAND = '''
from ansible.module_utils.basic import AnsibleModule
import json, os


def main():
    m = AnsibleModule(argument_spec=dict(host=dict(), port=dict(type="int"), username=dict(),
                      password=dict(no_log=True), commands=dict(type="list", elements="str")))
    # Each task is its own SSH session: once the device key changed, RADIUS rejects the login.
    if "shared-key" in open(os.environ["ZR_STUB_LOG"]).read():
        m.fail_json(msg="Moxa session failed: NetmikoAuthenticationException", applied=0)
    assert all(c.startswith("show") for c in m.params["commands"])
    slots = json.load(open(os.environ["ZR_STUB_STATE"]))
    out = "hostname X\\n"
    for slot, ip in slots.items():
        out += "authentication radius login %s server-ip %s\\n" % (slot, ip)
        out += "authentication radius login %s server-port 1812\\n" % slot
        out += "authentication radius login %s shared-key %s\\n" % (slot, "a" * 44)
    m.exit_json(changed=False, stdout=[out], stdout_lines=[out.split("\\n")])


main()
'''

STUB_CONFIG = '''
from ansible.module_utils.basic import AnsibleModule
import json, os


def main():
    m = AnsibleModule(argument_spec=dict(host=dict(), port=dict(type="int"), username=dict(),
                      password=dict(no_log=True), lines=dict(type="list", elements="str"),
                      save=dict(type="bool", default=False), timeout=dict(type="int", default=30),
                      show_after=dict(type="list", elements="str", default=[])))
    # Each task is its own SSH session: once the device key changed, RADIUS rejects the login.
    if "shared-key" in open(os.environ["ZR_STUB_LOG"]).read():
        m.fail_json(msg="Moxa session failed: NetmikoAuthenticationException", applied=0)
    reject = os.environ.get("ZR_STUB_REJECT")
    applied = 0
    with open(os.environ["ZR_STUB_LOG"], "a") as log:
        for line in m.params["lines"]:
            if reject and reject in line:
                m.fail_json(msg="rejected %s" % line, applied=applied)
            log.write(line + "\\n")
            if os.environ.get("ZR_STUB_NO_ANSWER"):
                m.fail_json(msg="Moxa session failed: ReadTimeout", applied=applied, unanswered=True)
            applied += 1
        if os.environ.get("ZR_STUB_SAVE_FAILS"):
            m.fail_json(msg="Moxa session failed: ReadTimeout", applied=applied)
        if m.params["save"]:
            log.write("save config\\n")
    slots = {} if os.environ.get("ZR_STUB_DROP_AFTER") else json.load(open(os.environ["ZR_STUB_STATE"]))
    out = "".join("authentication radius login %s server-ip %s\\n" % i for i in slots.items())
    m.exit_json(changed=True, applied=applied, after=[out for _ in m.params["show_after"]])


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
    json.dump({"1stserver": "10.0.0.1", "2ndserver": "10.0.0.2"}, open(state, "w"))
    open(log, "w").close()
    for key, val in (("ZR_STUB_STATE", state), ("ZR_STUB_LOG", log)):
        monkeypatch.setenv(key, val)
    cfg = Config(token="x", run_base=os.path.join(base, "run"), playbook_dir=os.path.join(ROOT, "playbooks"),
                 collections_path=os.pathsep.join([os.path.join(base, "col")] + EXTRA_COLLECTIONS))
    yield cfg, state, log
    shutil.rmtree(base, ignore_errors=True)


def run(cfg, action, servers=SERVERS):
    host = make_host(platform="moxa", enable_secret=None)
    host["radius"] = {"new_secret": SECRET if action == "set" else None}
    body = {"run_id": "r1", "playbook": "zr_radius_secret",
            "extravars": {"zr_action": action, "zr_radius_servers": servers},
            "timeout_seconds": 120, "hosts": [host]}
    resp = runner.execute_run(parse_request(json.dumps(body).encode()), cfg)
    assert SECRET not in json.dumps(resp)
    info = resp["hosts"]["nas-1"]
    assert info["status"] != "failed", resp["output"][-1500:]
    return resp, json.loads(info["msg"])


def test_check_reports_the_servers_found(stub):
    cfg, _, log = stub
    _, msg = run(cfg, "check")
    assert msg == {"action": "check", "ok": True, "servers_found": SERVERS, "reason": None}
    _, msg = run(cfg, "check", ["10.0.0.2", "10.9.9.9"])
    assert msg == {"action": "check", "ok": True, "servers_found": ["10.0.0.2"], "reason": None}
    assert open(log).read() == ""  # check never writes


def test_check_without_a_matching_entry_is_not_ok(stub):
    cfg, _, _ = stub
    _, msg = run(cfg, "check", ["10.9.9.9"])
    assert msg == {"action": "check", "ok": False, "servers_found": [],
                   "reason": "no RADIUS entry for the ZeroRadius servers"}


def test_set_changes_every_matching_slot_saves_and_masks(stub):
    cfg, _, log = stub
    resp, msg = run(cfg, "set", ["10.0.0.2", "10.0.0.1", "10.9.9.9"])
    assert msg == {"action": "set", "ok": True, "servers_changed": ["10.0.0.2", "10.0.0.1"],
                   "all_changed": True, "reason": None}
    # One session (#306): both slots, then a single save.
    assert open(log).read().splitlines() == [
        "authentication radius login 1stserver shared-key " + SECRET,
        "authentication radius login 2ndserver shared-key " + SECRET, "save config"]
    assert resp["status"] == "successful"
    assert SECRET not in resp["output"]


def test_set_only_changes_the_slot_of_the_requested_server(stub):
    cfg, _, log = stub
    _, msg = run(cfg, "set", ["10.0.0.2"])
    assert msg["servers_changed"] == ["10.0.0.2"]
    assert open(log).read().splitlines()[0] == "authentication radius login 2ndserver shared-key " + SECRET


def test_set_without_a_matching_entry_changes_nothing(stub):
    cfg, _, log = stub
    _, msg = run(cfg, "set", ["10.9.9.9"])
    assert msg == {"action": "set", "ok": False, "servers_changed": [], "all_changed": False,
                   "reason": "no RADIUS entry for the ZeroRadius servers"}
    assert open(log).read() == ""


@pytest.mark.parametrize("rejected,changed", [("1stserver", []), ("2ndserver", ["10.0.0.1"])])
def test_set_with_a_rejected_line_stops_there_and_reports_it(stub, monkeypatch, rejected, changed):
    cfg, _, log = stub
    monkeypatch.setenv("ZR_STUB_REJECT", rejected)
    resp, msg = run(cfg, "set")
    assert msg == {"action": "set", "ok": False, "servers_changed": changed, "all_changed": False,
                   "reason": "command rejected"}
    assert "save config" not in open(log).read()
    assert resp["hosts"]["nas-1"]["status"] != "failed"  # logic outcome, not a host failure


def test_set_whose_entries_vanish_is_not_confirmed(stub, monkeypatch):
    cfg, _, _ = stub
    monkeypatch.setenv("ZR_STUB_DROP_AFTER", "1")
    _, msg = run(cfg, "set")
    assert msg["ok"] is False and msg["reason"] == "RADIUS entry not confirmed in running-config"
    assert msg["all_changed"] is True


def test_set_whose_line_was_never_answered_says_the_key_is_unknown(stub, monkeypatch):
    cfg, _, _ = stub
    monkeypatch.setenv("ZR_STUB_NO_ANSWER", "1")
    _, msg = run(cfg, "set")
    assert msg == {"action": "set", "ok": False, "servers_changed": [], "all_changed": False, "unknown": True,
                   "reason": "no answer to the key change, the device may hold either secret"}


def test_set_that_fails_after_every_key_changed_says_so(stub, monkeypatch):
    cfg, _, _ = stub
    monkeypatch.setenv("ZR_STUB_SAVE_FAILS", "1")
    _, msg = run(cfg, "set")
    assert msg == {"action": "set", "ok": False, "servers_changed": SERVERS, "all_changed": True,
                   "reason": "key changed, but saving or reading the configuration failed"}


# ---- offline parsing and CLI lines per platform (real Ansible templating) -------------

IOS_CFG = """radius server RS1
 address ipv4 10.0.0.1 auth-port 1812 acct-port 1813
 key 7 0822455D0A16
radius server OTHER
 address ipv4 10.7.7.7 auth-port 1812 acct-port 1813
 key 7 0822455D0A16
radius server RS2
 description x
 address ipv4 10.0.0.2 auth-port 1645 acct-port 1646
 key 7 0822455D0A16
radius-server host 10.0.0.1 auth-port 1700 acct-port 1701 key 7 0822455D0A16
radius-server host 10.0.0.2 key 7 0822455D0A16
radius-server host 10.8.8.8 auth-port 1812 key 7 0822455D0A16
"""
HOST_CFG = "radius-server host 10.0.0.1 key 7 0822\nradius-server host 10.0.0.2 key 7 0822\nradius-server host 10.5.5.5 key 7 0822\n"
ROS_CFG = (" 0 service=login address=10.0.0.1 secret=\"x\" authentication-port=1812 src-address=10.5.5.5\n"
           " 1 service=login address=10.0.0.2 secret=\"x\" authentication-port=1812\n"
           " 2 service=login address=10.4.4.4 secret=\"x\"\n")
MOXA_CFG = ("authentication radius login 1stserver server-ip 10.0.0.1\n"
            "authentication radius login 1stserver server-port 1812\n"
            "authentication radius login 1stserver shared-key ENC\n"
            "authentication radius login 2ndserver server-ip 10.0.0.2\n"
            "authentication radius login 2ndserver shared-key ENC\n")

EXPECTED = {
    "ios": (IOS_CFG, [
        {"ip": "10.0.0.1", "parents": ["radius server RS1"], "lines": ["key " + SECRET]},
        {"ip": "10.0.0.2", "parents": ["radius server RS2"], "lines": ["key " + SECRET]},
        {"ip": "10.0.0.1", "lines": ["radius-server host 10.0.0.1 auth-port 1700 acct-port 1701 key " + SECRET]},
        {"ip": "10.0.0.2", "lines": ["radius-server host 10.0.0.2 key " + SECRET]}]),
    "nxos": (HOST_CFG, [{"ip": ip, "lines": ["radius-server host %s key %s" % (ip, SECRET)]} for ip in SERVERS]),
    "aoscx": (HOST_CFG, [{"ip": ip, "lines": ["radius-server host %s key plaintext %s" % (ip, SECRET)]}
                         for ip in SERVERS]),
    "routeros": (ROS_CFG, [{"ip": ip, "lines": ["/radius set [find address=%s] secret=%s" % (ip, SECRET)]}
                           for ip in SERVERS]),
    "moxa": (MOXA_CFG, [
        {"ip": "10.0.0.1", "lines": ["authentication radius login 1stserver shared-key " + SECRET]},
        {"ip": "10.0.0.2", "lines": ["authentication radius login 2ndserver shared-key " + SECRET]}]),
}

HARNESS = """---
- hosts: localhost
  gather_facts: false
  connection: local
  vars_files: [play_vars.json, case.json]
  tasks:
    - ansible.builtin.set_fact:
        zr_entries_pre: "{{ zr_entries_target }}"
    - ansible.builtin.copy:
        content: "{{ {'entries': zr_entries_pre, 'cmds': zr_cmds} | to_json }}"
        dest: out.json
"""


def render(platform, cfg_text, servers=SERVERS):
    base = tempfile.mkdtemp(prefix="zrr.", dir="/tmp")
    try:
        play = yaml.safe_load(open(PLAYBOOK))[0]["vars"]
        json.dump(play, open(os.path.join(base, "play_vars.json"), "w"))
        json.dump({"zr_platform": platform, "zr_cfg_text": cfg_text, "zr_radius_servers": servers,
                   "zr_new_secret": SECRET, "zr_action": "set"}, open(os.path.join(base, "case.json"), "w"))
        open(os.path.join(base, "pb.yml"), "w").write(HARNESS)
        env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_NOCOLOR="true")
        proc = subprocess.run(["ansible-playbook", "-i", "localhost,", "pb.yml"], cwd=base, env=env,
                              capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-800:]
        return json.load(open(os.path.join(base, "out.json")))
    finally:
        shutil.rmtree(base, ignore_errors=True)


@pytest.mark.parametrize("platform", sorted(EXPECTED))
def test_rendered_cli_lines_match_the_contract(platform):
    cfg_text, cmds = EXPECTED[platform]
    out = render(platform, cfg_text)
    assert out["cmds"] == cmds


def test_only_requested_servers_are_selected():
    out = render("ios", IOS_CFG, ["10.0.0.2"])
    assert [(e["ip"], e["style"]) for e in out["entries"]] == [("10.0.0.2", "block"), ("10.0.0.2", "legacy")]
    assert render("routeros", ROS_CFG, ["10.5.5.5"])["entries"] == []  # src-address is not a server


def test_every_task_with_the_secret_has_no_log():
    tasks = yaml.safe_load(open(PLAYBOOK))[0]["tasks"]
    for task in tasks:
        text = json.dumps(task)
        if "zr_cmds" in text or "item.lines" in text or "zr_new_secret" in text:
            assert task.get("no_log") is True, task["name"]
