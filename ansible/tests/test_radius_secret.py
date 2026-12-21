"""zr_radius_secret contract (#271, S5): validation, inventory hostvars, masking."""
import json

import pytest
from conftest import make_body, make_host, post

from zr_runner.inventory import host_vars, render_inventory
from zr_runner.validation import PLAYBOOKS, ValidationError, parse_request

NEW_SECRET = "Ab3dEf6hIj9kLm2Nop5Qr8StUv1WxYz0"
SERVERS = ["10.0.0.1", "2001:db8::1"]


def body(action="set", secret=NEW_SECRET, extravars=None, radius="default"):
    if extravars is None:
        extravars = {"zr_action": action, "zr_radius_servers": list(SERVERS)}
    host = make_host()
    if radius == "default":
        radius = {"new_secret": secret} if action == "set" else {"new_secret": None}
    if radius is not None:
        host["radius"] = radius
    return make_body(playbook="zr_radius_secret", extravars=extravars, hosts=[host])


def parse(b):
    return parse_request(json.dumps(b).encode())


def test_playbook_is_in_the_allowlist():
    assert PLAYBOOKS["zr_radius_secret"] == "zr_radius_secret.yml"


@pytest.mark.parametrize("extravars", [
    {}, {"zr_radius_servers": ["10.0.0.1"]}, {"zr_action": "set"},
    {"zr_action": "drop", "zr_radius_servers": ["10.0.0.1"]},
    {"zr_action": "set", "zr_radius_servers": ["10.0.0.1"], "x": 1},
])
def test_extravars_are_required_and_unknown_keys_refused(extravars):
    with pytest.raises(ValidationError):
        parse(body(extravars=extravars))


@pytest.mark.parametrize("servers", [
    [], "10.0.0.1", ["10.0.0.1"] * 2, ["a.example.com"], ["10.0.0.1/24"], ["10.0.0.256"],
    [1], ["fe80::1%eth0"], ["10.0.0.%d" % i for i in range(1, 6)],
])
def test_servers_must_be_1_to_4_distinct_ip_literals(servers):
    with pytest.raises(ValidationError):
        parse(body(extravars={"zr_action": "set", "zr_radius_servers": servers}))


@pytest.mark.parametrize("secret", ["short", "a" * 15, "a" * 65, "has space 1234567890", "bad?char12345678", 'q"uote12345678a'])
def test_new_secret_format(secret):
    with pytest.raises(ValidationError):
        parse(body(secret=secret))


def test_radius_must_be_an_object_with_known_keys():
    for radius in ("x", {"new_secret": NEW_SECRET, "extra": 1}):
        with pytest.raises(ValidationError):
            parse(body(radius=radius))


def test_set_requires_the_secret_on_every_host():
    for radius in (None, {"new_secret": None}):
        with pytest.raises(ValidationError):
            parse(body("set", radius=radius))


def test_check_forbids_the_secret_and_needs_none():
    with pytest.raises(ValidationError):
        parse(body("check", radius={"new_secret": NEW_SECRET}))
    assert parse(body("check", radius=None)).playbook == "zr_radius_secret"
    assert parse(body("check")).hosts[0]["radius"] == {"new_secret": None}


def test_radius_object_is_refused_for_other_playbooks():
    for playbook, extra in (("zr_show_version", {}), ("zr_local_account", {"zr_action": "check"})):
        b = make_body(playbook=playbook, extravars=extra, hosts=[make_host(radius={"new_secret": NEW_SECRET})])
        with pytest.raises(ValidationError):
            parse(b)


def test_valid_set_request_parses_and_the_secret_is_a_run_secret():
    req = parse(body("set"))
    assert req.hosts[0]["radius"] == {"new_secret": NEW_SECRET}
    assert req.extravars["zr_radius_servers"] == SERVERS
    assert NEW_SECRET in req.secrets


def test_error_detail_never_echoes_the_secret():
    with pytest.raises(ValidationError) as exc:
        parse(body(secret="bad secret with spaces 123"))
    assert "bad secret" not in exc.value.detail


def test_inventory_hostvar_carries_the_secret_as_unsafe():
    host = parse(body("set")).hosts[0]
    assert host_vars(host)["zr_new_secret"] == NEW_SECRET
    assert "!unsafe" in render_inventory([host]).split("zr_new_secret:")[1].split("\n")[0]


def test_inventory_without_radius_has_no_secret_var():
    assert "zr_new_secret" not in host_vars(make_host())
    assert "zr_new_secret" not in host_vars(parse(body("check")).hosts[0])


def test_other_playbooks_validate_as_before():
    assert parse(make_body()).playbook == "zr_show_version"
    acct = {"new_username": "zrab12cd", "new_password": "Zr-n3w_pass-0123", "old_username": "zrold"}
    req = parse(make_body(playbook="zr_local_account", extravars={"zr_action": "create"},
                          hosts=[make_host(account=acct)]))
    assert req.secrets[-1] == "Zr-n3w_pass-0123" and "radius" not in req.hosts[0]
    with pytest.raises(ValidationError):
        parse(make_body(playbook="zr_local_account", extravars={"zr_action": "check", "zr_radius_servers": []}))


def test_secret_never_appears_in_run_output(server, fake):
    from conftest import FakeResult
    fake.result = FakeResult(stdout="TASK x\nfailed: key=%s\n" % NEW_SECRET, events=[
        {"event": "runner_on_ok", "event_data": {"host": "nas-1", "task": "ZR summary",
                                                  "res": {"msg": "leak %s" % NEW_SECRET}}}])
    status, resp = post(server, body("set"))
    assert status == 200
    assert NEW_SECRET not in json.dumps(resp)
    assert "********" in resp["hosts"]["nas-1"]["msg"]
