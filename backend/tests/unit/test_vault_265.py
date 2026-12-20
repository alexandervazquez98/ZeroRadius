"""Credential vault (#265): encryption with keys from ZR_VAULT_KEY."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app.services.vault import VaultKeyError, get_vault, vault_key_problem


def test_round_trip_and_ciphertext_hides_the_secret(monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    vault = get_vault()

    token = vault.encrypt("S3cret-Pass!")

    assert "S3cret-Pass!" not in token
    assert vault.decrypt(token) == "S3cret-Pass!"


def test_same_secret_encrypts_differently_each_time(monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    vault = get_vault()

    assert vault.encrypt("x") != vault.encrypt("x")


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_key_is_refused(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ZR_VAULT_KEY", raising=False)
    else:
        monkeypatch.setenv("ZR_VAULT_KEY", value)

    assert vault_key_problem() == "ZR_VAULT_KEY is not set"
    with pytest.raises(VaultKeyError):
        get_vault()


def test_invalid_key_is_refused_without_echoing_it(monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", "not-a-fernet-key")

    problem = vault_key_problem()

    assert problem == "ZR_VAULT_KEY is not a valid key"
    assert "not-a-fernet-key" not in problem
    with pytest.raises(VaultKeyError):
        get_vault()


def test_rotation_new_key_first_still_decrypts_old_tokens(monkeypatch):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("ZR_VAULT_KEY", old)
    token = get_vault().encrypt("legacy")

    monkeypatch.setenv("ZR_VAULT_KEY", f"{new}, {old}")
    vault = get_vault()

    assert vault.decrypt(token) == "legacy"
    # New secrets use the first key: decryptable with it alone.
    fresh = vault.encrypt("fresh")
    monkeypatch.setenv("ZR_VAULT_KEY", new)
    assert get_vault().decrypt(fresh) == "fresh"


def test_wrong_key_cannot_decrypt(monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    token = get_vault().encrypt("secret")
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())

    with pytest.raises(VaultKeyError):
        get_vault().decrypt(token)
