# -*- coding: utf-8 -*-
"""Netmiko session for Moxa EDS switches (based on the moxa_nos driver)."""
from __future__ import absolute_import, division, print_function

__metaclass__ = type

from ansible_collections.zr.moxa.plugins.module_utils.moxa_ansi import (
    CONFIRM_RE,
    ERROR_RE,
    PROMPT_RE,
    clean_output,
    normalize_ansi,
)

SAVE_COMMAND = "save config"  # verified on EDS-G516E; "copy running-config startup-config" is a parse error
_EXPECT = r"(?:\(y/n\)|\[y/N\]|\[Y/n\]|[\w.\-]+(?:\([\w\-]+\))?#\s?$)"


def make_driver_class():
    """Build the Netmiko class lazily so tests of the pure helpers need no Netmiko."""
    from netmiko.moxa.moxa_nos import MoxaNosSSH

    class MoxaEdsSSH(MoxaNosSSH):
        """moxa_nos with ANSI cursor moves turned into line breaks before prompt matching."""

        def strip_ansi_escape_codes(self, string_buffer):
            return normalize_ansi(string_buffer)

        def session_preparation(self):
            self.ansi_escape_codes = True
            self._test_channel_read(pattern=r"[#>]")
            self.set_base_prompt()
            self.disable_paging(command="terminal length 0")

    return MoxaEdsSSH


def connect(host, port, username, password, timeout=30):
    """Open a session. Raises Netmiko exceptions on failure."""
    import paramiko

    # The runner installs the check in every process of a run (#389).
    if not getattr(paramiko.Transport.start_client, "zr_host_key_check", False):
        raise RuntimeError("The SSH host key check is not active: not connected")
    driver = make_driver_class()
    return driver(
        host=host,
        port=port,
        username=username,
        password=password,
        device_type="moxa_nos",
        conn_timeout=timeout,
        auth_timeout=timeout,
        banner_timeout=timeout,
        fast_cli=False,
        # The switch accepts one SSH session at a time and refuses new ones for a
        # while after a failed login: never retry on our own.
        allow_agent=False,
        use_keys=False,
    )


def run_cli(conn, command, read_timeout=30):
    """Send one CLI command, answer (y/n) questions with y, return cleaned output."""
    out = conn.send_command(
        command,
        expect_string=_EXPECT,
        read_timeout=read_timeout,
        strip_prompt=False,
        strip_command=False,
    )
    for _ in range(3):
        tail = normalize_ansi(out).rstrip().split("\n")[-1] if out.strip() else ""
        if not CONFIRM_RE.search(tail):
            break
        conn.write_channel("y\n")
        out += conn.read_until_pattern(pattern=_EXPECT, read_timeout=read_timeout)
    text = clean_output(out)
    # Drop the echoed command (first line).
    lines = text.split("\n")
    if lines and lines[0].strip().endswith(command.strip()):
        lines = lines[1:]
    return "\n".join(lines)


def has_error(output):
    return bool(ERROR_RE.search(output))


__all__ = ["PROMPT_RE", "SAVE_COMMAND", "connect", "has_error", "make_driver_class", "run_cli"]
