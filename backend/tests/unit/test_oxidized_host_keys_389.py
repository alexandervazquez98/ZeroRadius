"""Oxidized checks the SSH host keys (#389): runs the Ruby tests and pins the settings."""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
TEST = pathlib.Path(__file__).with_name("host_keys_input_test.rb")


@pytest.mark.skipif(shutil.which("ruby") is None and not os.getenv("CI"), reason="Ruby is not installed")
def test_host_keys_input():
    result = subprocess.run(["ruby", str(TEST)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert " 0 skips" in result.stdout


def test_oxidized_ships_the_input_and_refuses_unknown_keys_without_it():
    entrypoint = (ROOT / "scripts/oxidized/entrypoint.sh").read_text()
    assert "secure: true" in entrypoint and "secure: false" not in entrypoint
    assert "zr-oxidized/input/ssh.rb" in entrypoint
    assert "./scripts/oxidized/input:/usr/local/share/zr-oxidized/input:ro" in (ROOT / "docker-compose.yml").read_text()
