"""The user a configuration-change message names (#359)."""

from __future__ import annotations

import pytest

from app.services.change_author import extract_user


@pytest.mark.parametrize(
    "program,message,expected",
    [
        ("%SYS-5-CONFIG_I", "Configured from console by alex on vty0 (192.0.2.9)", "alex"),
        (None, "%SYS-5-CONFIG_I: Configured from console by alex on console", "alex"),
        ("%VSHD-5-VSHD_SYSLOG_CONFIG_I", "Configured from vty by admin on 192.0.2.5@pts/0", "admin"),
        ("system,info", "filter rule added by claude", "claude"),
        ("system,info,account", "item moved by admin", "admin"),
        # No user in the message.
        ("%SYS-5-CONFIG_I", "Configured from console by console", None),
        ("%SYS-5-CONFIG_I", "Configured from console by vty0 (192.0.2.9)", None),
        ("%SYS-5-CONFIG_I", "Configured from 192.0.2.9 by snmp", None),
        ("system,info", "filter rule added by ssh:admin@192.0.2.9/action:3", None),
        # Moxa: what follows "by" is not a user.
        (None, "Configuration change activated by [WEB VLAN]", None),
        (None, "Configuration change activated [by CLI]", None),
        ("dhcp,info", "lease added by server", None),
    ],
)
def test_extract_user(program, message, expected):
    assert extract_user(program, message) == expected
