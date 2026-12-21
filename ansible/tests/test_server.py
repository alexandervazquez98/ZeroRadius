import json
import os
import threading

from conftest import ENABLE, PASSWORD, FakeResult, get, make_body, make_host, post

from zr_runner import runner


def test_health_needs_no_auth(server):
    assert get(server, "/health") == (200, {"status": "ok"})


def test_missing_token_is_401(server, fake):
    status, body = post(server, make_body(), token=None)
    assert status == 401 and body == {"detail": "unauthorized"}
    assert fake.calls == []


def test_wrong_token_is_401(server, fake):
    status, _ = post(server, make_body(), token="nope")
    assert status == 401
    assert fake.calls == []


def test_empty_configured_token_refuses_everything(server, cfg, fake):
    cfg.token = ""
    status, _ = post(server, make_body(), token="")
    assert status == 401


def test_wrong_caller_ip_is_403_even_with_valid_token(server, cfg, fake):
    cfg.resolver = lambda host: ["10.9.9.9"]
    status, body = post(server, make_body())
    assert status == 403 and body == {"detail": "forbidden"}
    assert fake.calls == []


def test_unresolvable_backend_host_refuses(server, cfg, fake):
    cfg.resolver = lambda host: []
    assert post(server, make_body())[0] == 403


def test_caller_ip_check_resolves_on_each_request(server, cfg, fake):
    cfg.resolver = lambda host: ["10.9.9.9"]
    assert post(server, make_body())[0] == 403
    cfg.resolver = lambda host: ["127.0.0.1"]
    assert post(server, make_body())[0] == 200


def test_unknown_playbook_is_422(server, fake):
    status, body = post(server, make_body(playbook="rm_rf"))
    assert status == 422 and body == {"detail": "unknown playbook"}
    assert fake.calls == []


def test_unknown_platform_is_422(server, fake):
    status, body = post(server, make_body(hosts=[make_host(platform="juniper")]))
    assert status == 422 and body == {"detail": "unknown platform"}


def test_bad_timeouts_are_422(server, fake):
    for value in (0, -5, 3601, "60", True, 1.5):
        assert post(server, make_body(timeout_seconds=value))[0] == 422, value
    assert fake.calls == []


def test_timeout_defaults_to_600_and_max_is_accepted(server, fake):
    body = make_body()
    del body["timeout_seconds"]
    assert post(server, body)[0] == 200
    assert fake.calls[-1]["timeout"] == 600
    assert post(server, make_body(timeout_seconds=3600))[0] == 200


def test_invalid_json_and_bad_hosts_are_422(server, fake):
    assert post(server, None, raw=b"{not json")[0] == 422
    assert post(server, make_body(hosts=[]))[0] == 422
    assert post(server, make_body(hosts=[make_host(port=0)]))[0] == 422
    assert post(server, make_body(run_id="../etc"))[0] == 422


def test_422_never_echoes_secrets(server, fake):
    _, body = post(server, make_body(hosts=[make_host(port="22")]))
    assert PASSWORD not in json.dumps(body)


def test_busy_returns_409_while_a_run_is_in_progress(server, fake):
    started, release = threading.Event(), threading.Event()
    fake.block = (started, release)
    first = {}
    t = threading.Thread(target=lambda: first.update(r=post(server, make_body())))
    t.start()
    assert started.wait(10)
    status, body = post(server, make_body(run_id="run-second"))
    assert status == 409 and body == {"detail": "busy"}
    release.set()
    t.join(10)
    assert first["r"][0] == 200
    # the lock was released: a new run is accepted
    assert post(server, make_body(run_id="run-third"))[0] == 200


def test_success_response_shape(server, fake):
    fake.result = FakeResult(
        stats={"ok": {"nas-1": 4}, "processed": {"nas-1": 1}},
        events=[{"event": "runner_on_ok", "event_data": {"host": "nas-1", "task": "ZR summary",
                                                          "res": {"msg": "Cisco IOS\nline2"}}}],
        stdout="PLAY RECAP",
    )
    status, body = post(server, make_body())
    assert status == 200
    assert body == {"run_id": "run-abc123", "status": "successful", "rc": 0,
                    "hosts": {"nas-1": {"status": "ok", "msg": "Cisco IOS\nline2"}}, "output": "PLAY RECAP"}


def test_per_host_statuses(server, fake):
    names = ["nas-1", "nas-2", "nas-3", "nas-4", "nas-5"]
    fake.result = FakeResult(
        status="failed", rc=2,
        stats={"ok": {"nas-1": 2, "nas-2": 1, "nas-3": 1}, "changed": {"nas-2": 1},
               "dark": {"nas-3": 1}, "failures": {"nas-4": 1}, "skipped": {"nas-5": 1}},
        events=[{"event": "runner_on_unreachable", "event_data": {"host": "nas-3", "res": {"msg": "no route"}}},
                {"event": "runner_on_failed", "event_data": {"host": "nas-4", "res": {"msg": "boom"}}}],
    )
    hosts = [make_host(name=n, host="10.0.0.%d" % i) for i, n in enumerate(names, 1)]
    status, body = post(server, make_body(hosts=hosts))
    assert body["status"] == "failed" and body["rc"] == 2
    assert {n: h["status"] for n, h in body["hosts"].items()} == {
        "nas-1": "ok", "nas-2": "changed", "nas-3": "unreachable", "nas-4": "failed", "nas-5": "skipped"}
    assert body["hosts"]["nas-3"]["msg"] == "no route"
    assert body["hosts"]["nas-4"]["msg"] == "boom"


def test_output_is_truncated_to_64_kib(server, fake):
    fake.result = FakeResult(stdout="x" * (70 * 1024))
    _, body = post(server, make_body())
    assert len(body["output"]) == 64 * 1024


def test_masks_plain_urlencoded_and_json_escaped_secrets(server, fake):
    import urllib.parse
    leak = " | ".join([PASSWORD, urllib.parse.quote(PASSWORD, safe=""), urllib.parse.quote_plus(PASSWORD),
                       json.dumps(PASSWORD)[1:-1], ENABLE])
    fake.result = FakeResult(
        stats={"failures": {"nas-1": 1}},
        events=[{"event": "runner_on_failed", "event_data": {"host": "nas-1", "res": {"msg": "bad " + leak}}}],
        stdout="out " + leak,
    )
    status, body = post(server, make_body())
    text = json.dumps(body)
    for secret in (PASSWORD, ENABLE, json.dumps(PASSWORD)[1:-1]):
        assert secret not in text
    import urllib.parse as up
    assert up.quote(PASSWORD, safe="") not in text and up.quote_plus(PASSWORD) not in text
    assert "********" in body["output"] and "********" in body["hosts"]["nas-1"]["msg"]


def test_run_dir_is_private_during_the_run_and_removed_after_success(server, fake, run_base):
    status, _ = post(server, make_body())
    assert status == 200
    assert fake.seen["mode"] == 0o700
    assert fake.seen["run_dir"] == os.path.join(run_base, "run-abc123")
    assert "!unsafe" in fake.seen["inventory"]
    assert not os.path.exists(fake.seen["run_dir"])
    assert os.listdir(run_base) == []


def test_run_dir_is_removed_after_failure(server, fake, run_base):
    fake.result = FakeResult(status="failed", rc=2, stats={"failures": {"nas-1": 1}})
    status, body = post(server, make_body())
    assert status == 200 and body["status"] == "failed"
    assert os.listdir(run_base) == []


def test_timeout_status_and_run_dir_removed(server, fake, run_base):
    fake.result = FakeResult(status="timeout", rc=None, stats={})
    status, body = post(server, make_body(timeout_seconds=5))
    assert status == 200
    assert body["status"] == "timeout" and body["rc"] is None
    assert body["hosts"]["nas-1"] == {"status": "failed", "msg": "run timed out"}
    assert fake.calls[-1]["timeout"] == 5
    assert os.listdir(run_base) == []


def test_runner_exception_is_error_status_without_leaking_and_dir_removed(server, fake, run_base):
    fake.raises = RuntimeError("boom with " + PASSWORD)
    status, body = post(server, make_body())
    assert status == 200 and body["status"] == "error"
    assert PASSWORD not in json.dumps(body)
    assert os.listdir(run_base) == []


def test_ansible_settings_keep_secrets_off_disk(server, fake):
    post(server, make_body())
    call = fake.calls[-1]
    env = call["envvars"]
    assert env["ANSIBLE_DISPLAY_ARGS_TO_STDOUT"] == "false"
    assert env["ANSIBLE_RETRY_FILES_ENABLED"] == "false"
    assert env["ANSIBLE_CACHE_PLUGIN"] == "memory"
    assert "ANSIBLE_LOG_PATH" not in env
    assert env["HOME"].startswith(fake.seen["run_dir"])
    assert call["playbook"] == "zr_show_version.yml"
    assert PASSWORD not in json.dumps({k: v for k, v in call.items() if k != "inventory"})


def test_stale_run_dirs_are_cleaned_at_startup(run_base):
    os.makedirs(os.path.join(run_base, "old-run"))
    open(os.path.join(run_base, "old-run", "x"), "w").close()
    runner.cleanup_stale(run_base)
    assert os.listdir(run_base) == []


def test_token_is_removed_from_environment(monkeypatch):
    from zr_runner.config import load_config
    monkeypatch.setenv("ANSIBLE_API_TOKEN", "abc")
    assert load_config().token == "abc"
    assert "ANSIBLE_API_TOKEN" not in os.environ
