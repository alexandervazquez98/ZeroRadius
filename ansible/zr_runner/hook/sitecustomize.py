"""Imported at interpreter start in every process of a run (#389): check SSH host keys.

The runner verifies that this worked before it starts ansible.
"""
import os

if os.environ.get("ZR_HOST_KEYS_DIR"):
    from zr_runner import hostkeys

    hostkeys.install()
