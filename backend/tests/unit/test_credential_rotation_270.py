"""Credential rotation (#270): generators, summary parsing, worker registration and the engine entry point."""

from __future__ import annotations

import io
import json
import re
import urllib.error

import pytest

from app.services import ansible_engine, credential_rotation, modules


def test_generated_accounts_fit_the_runner_contract_and_differ():
    users = {credential_rotation.new_username() for _ in range(50)}
    passwords = {credential_rotation.new_password() for _ in range(50)}

    assert len(users) > 40 and len(passwords) == 50
    assert all(re.fullmatch(r"zr[a-z0-9]{6}", u) for u in users)
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{16}", p) for p in passwords)


@pytest.mark.parametrize("entry,expected", [
    ({"status": "ok", "msg": '{"action":"create","ok":true}'}, {"action": "create", "ok": True}),
    ({"status": "changed", "msg": '{"action":"check","ok":true}'}, {"action": "check", "ok": True}),
    ({"status": "failed", "msg": '{"action":"create","ok":true}'}, None),
    ({"status": "ok", "msg": "not json"}, None),
    ({"status": "ok", "msg": '{"no":"action"}'}, None),
    ({"status": "ok", "msg": "[1]"}, None),
    (None, None),
])
def test_parse_summary(entry, expected):
    assert credential_rotation.parse_summary(entry) == expected


def test_the_workers_belong_to_credential_rotation_next_to_the_engine():
    assert credential_rotation._job_worker in modules.WORKERS["credential_rotation"]
    assert credential_rotation._scan_worker in modules.WORKERS["credential_rotation"]
    assert ansible_engine._run_worker in modules.WORKERS["credential_rotation"]


def test_the_local_account_playbook_is_allowed_next_to_the_existing_one():
    assert {"zr_show_version", "zr_local_account"} <= ansible_engine.PLAYBOOKS


async def test_run_playbook_refuses_an_unknown_playbook(test_db):
    with pytest.raises(ValueError):
        await ansible_engine.run_playbook(test_db, playbook="rm_rf", nas_ids=[1], purpose="x", requested_by="t")


def busy(code=409):
    return urllib.error.HTTPError("http://ansible/runs", code, "busy", {}, io.BytesIO(b""))


async def test_a_busy_runner_is_waited_for_and_retried(monkeypatch):
    monkeypatch.setattr(ansible_engine, "BUSY_RETRY_SECONDS", 0.001)
    attempts = []

    def runner(payload, timeout):
        attempts.append(1)
        if len(attempts) < 3:
            raise busy()
        return {"status": "successful"}

    assert await ansible_engine._post_when_free(runner, {}, 1) == {"status": "successful"}
    assert len(attempts) == 3


async def test_any_other_runner_error_is_not_retried(monkeypatch):
    monkeypatch.setattr(ansible_engine, "BUSY_RETRY_SECONDS", 0.001)
    attempts = []

    def runner(payload, timeout):
        attempts.append(1)
        raise busy(500)

    with pytest.raises(urllib.error.HTTPError):
        await ansible_engine._post_when_free(runner, {}, 1)
    assert len(attempts) == 1


async def test_a_runner_busy_for_too_long_ends_in_the_error(monkeypatch):
    monkeypatch.setattr(ansible_engine, "BUSY_RETRY_SECONDS", 0.001)
    monkeypatch.setattr(ansible_engine, "BUSY_MAX_WAIT_SECONDS", 0.003)

    def runner(payload, timeout):
        raise busy()

    with pytest.raises(urllib.error.HTTPError):
        await ansible_engine._post_when_free(runner, {}, 1)
