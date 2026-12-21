"""RADIUS secret rotation (#271): generator, configuration, eligibility and engine entry point."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from app.services import ansible_engine, radius_secret_rotation as rsr


def test_generated_secrets_are_32_alphanumeric_characters_and_differ():
    secrets = {rsr.new_secret() for _ in range(50)}

    assert len(secrets) == 50 and all(re.fullmatch(r"[A-Za-z0-9]{32}", s) for s in secrets)


@pytest.mark.parametrize("value,expected", [
    (None, 90), ("", 90), ("60", 90), ("120", 150), ("0", 30), ("abc", 90),
])
def test_the_wait_is_the_client_lifetime_plus_30_seconds(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("RADIUS_CLIENT_LIFETIME", raising=False)
    else:
        monkeypatch.setenv("RADIUS_CLIENT_LIFETIME", value)

    assert rsr.wait_seconds() == expected


@pytest.mark.parametrize("value,servers,problem", [
    (None, [], "RADIUS_SERVER_ADDRESSES is not set"),
    ("  ", [], "RADIUS_SERVER_ADDRESSES is not set"),
    ("198.51.100.1", ["198.51.100.1"], None),
    ("198.51.100.1, 2001:db8::1 ,198.51.100.1", ["198.51.100.1", "2001:db8::1"], None),
    ("198.51.100.1,not-an-ip", [], "RADIUS_SERVER_ADDRESSES holds an invalid address"),
    ("10.0.0.1,10.0.0.2,10.0.0.3,10.0.0.4,10.0.0.5", [], "RADIUS_SERVER_ADDRESSES must hold 1 to 4 addresses"),
])
def test_the_servers_are_read_from_the_environment_at_use_time(monkeypatch, value, servers, problem):
    if value is None:
        monkeypatch.delenv("RADIUS_SERVER_ADDRESSES", raising=False)
    else:
        monkeypatch.setenv("RADIUS_SERVER_ADDRESSES", value)

    assert rsr.radius_servers() == (servers, problem)


@pytest.mark.parametrize("nasname,single", [
    ("192.0.2.1", True), ("2001:db8::1", True), ("192.0.2.0/24", False), ("sw.example.com", False), ("", False),
])
def test_only_a_single_ip_literal_is_eligible(nasname, single):
    assert rsr.is_single_ip(nasname) is single


def test_the_playbook_is_allowed_but_not_startable_from_the_generic_page():
    assert "zr_radius_secret" in ansible_engine.PLAYBOOKS
    assert "zr_radius_secret" not in ansible_engine.GENERIC_PLAYBOOKS


def test_eligibility_reasons_in_order():
    nas = SimpleNamespace(nasname="192.0.2.1")
    mgmt = SimpleNamespace(credential_profile_id=1, model="ios")

    assert rsr.ineligible_reason(nas, mgmt, None) is None
    assert rsr.ineligible_reason(SimpleNamespace(nasname="10.0.0.0/8"), mgmt, None)
    assert rsr.ineligible_reason(nas, None, None)
    assert rsr.ineligible_reason(nas, SimpleNamespace(credential_profile_id=None, model="ios"), None)
    assert rsr.ineligible_reason(nas, SimpleNamespace(credential_profile_id=1, model="other"), None)
    assert rsr.ineligible_reason(nas, mgmt, "RADIUS_SERVER_ADDRESSES is not set") == "RADIUS_SERVER_ADDRESSES is not set"
