"""Oxidized model for Cisco IOS with a banner before the prompt: runs its Ruby tests."""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

TEST = pathlib.Path(__file__).with_name("ios_model_test.rb")


@pytest.mark.skipif(shutil.which("ruby") is None and not os.getenv("CI"), reason="Ruby is not installed")
def test_ios_model():
    result = subprocess.run(["ruby", str(TEST)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert " 0 skips" in result.stdout
