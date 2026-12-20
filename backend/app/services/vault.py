"""
Credential vault (#265): encrypts device credentials at rest.

The key comes from the environment, never from the database:
``ZR_VAULT_KEY`` holds one or more comma-separated Fernet keys (generate one
with ``python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"``).
The first key encrypts; every key decrypts, so a key is rotated by putting
the new key first and re-saving the credentials.

Without a valid key nothing is encrypted or decrypted: callers get
``VaultKeyError`` and nothing is ever stored in clear text.
"""

from __future__ import annotations

import os
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

ENV_VAR = "ZR_VAULT_KEY"


class VaultKeyError(RuntimeError):
    """The vault key is missing, invalid, or does not match a stored secret."""


def _keys() -> list[str]:
    raw = os.getenv(ENV_VAR, "")
    return [k.strip() for k in raw.split(",") if k.strip()]


def vault_key_problem() -> Optional[str]:
    """Why the vault cannot be used, or None when the key is usable.
    Never includes the key itself."""
    keys = _keys()
    if not keys:
        return f"{ENV_VAR} is not set"
    try:
        for key in keys:
            Fernet(key.encode())
    except (ValueError, TypeError):
        return f"{ENV_VAR} is not a valid key"
    return None


class Vault:
    def __init__(self, keys: list[str]) -> None:
        self._fernet = MultiFernet([Fernet(k.encode()) for k in keys])

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken:
            raise VaultKeyError(
                f"Stored credential cannot be decrypted with {ENV_VAR}"
            ) from None


def get_vault() -> Vault:
    """The vault for the current key; raises VaultKeyError when unusable."""
    problem = vault_key_problem()
    if problem:
        raise VaultKeyError(problem)
    return Vault(_keys())
