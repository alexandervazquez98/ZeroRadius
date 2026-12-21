"""zr_local_account contract (#270, S10): validation, inventory hostvars, masking."""
import pytest
import yaml
from conftest import make_body, make_host, post

from zr_runner.inventory import host_vars, render_inventory
from zr_runner.validation import PLAYBOOKS, ValidationError, parse_request
import json

NEW_PASSWORD = "Zr-n3w_pass-0123"


def body(action="create", account=None, extravars=None):
    acct = {"new_username": "zrab12cd", "new_password": NEW_PASSWORD, "old_username": "zrold"}
    acct.update(account or {})
    return make_body(playbook="zr_local_account", extravars=extravars if extravars is not None else {"zr_action": action},
                     hosts=[make_host(account=acct)])


def parse(b):
    return parse_request(json.dumps(b).encode())


def test_playbook_is_in_the_allowlist():
    assert PLAYBOOKS["zr_local_account"] == "zr_local_account.yml"


@pytest.mark.parametrize("extravars", [{}, {"zr_action": "drop"}, {"zr_action": 1}, {"zr_action": "check", "x": 1}])
def test_zr_action_is_required_and_validated(extravars):
    with pytest.raises(ValidationError):
        parse(body(extravars=extravars))


@pytest.mark.parametrize("field,value", [
    ("new_username", "-bad"), ("new_username", "a" * 33), ("new_username", "has space"),
    ("old_username", "x;y"), ("new_password", "short"), ("new_password", "has?mark1234"),
    ("new_password", "has space1234"), ("new_password", 'q"uote1234'), ("new_password", "a" * 65),
])
def test_account_fields_are_validated(field, value):
    with pytest.raises(ValidationError):
        parse(body(account={field: value}))


def test_account_must_be_an_object_with_known_keys():
    for acct in ("x", {"new_username": "ok", "extra": 1}):
        b = body()
        b["hosts"][0]["account"] = acct
        with pytest.raises(ValidationError):
            parse(b)


def test_create_needs_new_username_and_password():
    for missing in ("new_username", "new_password"):
        with pytest.raises(ValidationError):
            parse(body("create", account={missing: None}))


def test_delete_needs_old_username():
    with pytest.raises(ValidationError):
        parse(body("delete", account={"old_username": None}))


def test_check_needs_no_account_and_valid_requests_parse():
    b = body("check")
    del b["hosts"][0]["account"]
    assert parse(b).playbook == "zr_local_account"
    req = parse(body("create"))
    assert req.hosts[0]["account"]["new_username"] == "zrab12cd"


def test_new_password_is_a_run_secret():
    req = parse(body("create"))
    assert NEW_PASSWORD in req.secrets


def test_inventory_hostvars_carry_the_account_with_unsafe_password():
    host = parse(body("create")).hosts[0]
    v = host_vars(host)
    assert (v["zr_new_user"], v["zr_new_password"], v["zr_old_user"]) == ("zrab12cd", NEW_PASSWORD, "zrold")
    assert "!unsafe" in render_inventory([host]).split("zr_new_password:")[1].split("\n")[0]


def test_inventory_without_account_has_no_zr_account_vars():
    assert not any(k.startswith(("zr_new", "zr_old")) for k in host_vars(make_host()))


def test_show_version_requests_validate_as_before():
    req = parse(make_body())
    assert req.playbook == "zr_show_version" and req.extravars == {}
    assert "account" not in req.hosts[0]
    assert req.secrets == [make_host()["password"], make_host()["enable_secret"]]


def test_new_password_never_appears_in_run_output(server, fake):
    from conftest import FakeResult
    fake.result = FakeResult(stdout="TASK x\nfailed: pw=%s\n" % NEW_PASSWORD, events=[
        {"event": "runner_on_ok", "event_data": {"host": "nas-1", "task": "ZR summary",
                                                  "res": {"msg": "leak %s" % NEW_PASSWORD}}}])
    status, resp = post(server, body("create"))
    assert status == 200
    assert NEW_PASSWORD not in json.dumps(resp)
    assert "********" in resp["hosts"]["nas-1"]["msg"]
