"""Which syslog messages report a device restart (#362)."""

from __future__ import annotations

from datetime import datetime

import pytest

from app.routers.syslog import SyslogEventIn
from app.services import device_restarts

detect = device_restarts.detect


@pytest.mark.parametrize(("program", "message", "user"), [
    ("%SYS-5-RELOAD", "Reload requested by jdoe on vty0 (192.0.2.1). Reload Reason: Reload Command.", "jdoe"),
    (None, "%SYS-5-RELOAD: Reload requested by jdoe. Reload Reason: Reload Command.", "jdoe"),
    (None, "Reload requested by jdoe", "jdoe"),
    (None, "%SYS-5-RELOAD: Reload requested by console. Reload Reason: Reload Command.", None),
    (None, "%SYS-5-RELOAD: Reload requested Reload Reason: snmp shutdown request", None),
    ("system,info", "router rebooted by ssh-cmd:admin@192.0.2.10/reboot", "admin"),
    ("system,info", "router rebooted by ssh-cmd:admin@192.0.2.10/script:rb/reboot", "admin"),
    ("system", "Operator cold reboot from CONSOLE session.", None),
    (None, "00064 system: Operator warm reload from CLI session", None),
    (None, "System Warm Start", None),
    (None, "Warm start", None),
    ("INFO", "Warm start by Firmware Upgrade", None),
    ("INFO", "Warm start by System Restart", None),
    ("CANOPY", "File httpd.c : Line 5057 Reboot from Webpage", None),
    (None, "Administrator initiated system reboot", None),
])
def test_restarts_by_command(program, message, user):
    assert detect(program, message) == ("command", user)


@pytest.mark.parametrize(("program", "message"), [
    ("%SYS-5-RESTART", "System restarted --"),
    (None, "%SNMP-5-COLDSTART: SNMP agent on host sw is undergoing a cold start"),
    ("system,info", "router rebooted"),
    ("system,error,critical", "router was rebooted without proper shutdown, probably power outage"),
    ("system,error,critical", "router rebooted without proper shutdown"),
    ("system,info", "System rebooted because of ping watchdog timeout"),
    (None, "00061 system: System went down: 12/23/26 10:00:00"),
    (None, "System reboot due to Power Failure"),
    (None, "Cold start"),
    (None, "System Cold Start"),
    ("INFO", "Cold start"),
    ("PTP700", "event; sys_reboot; System Reboot, reason=Registration Timeout;"),
    ("PTP700", "event; cold_start; The unit's wireless bridge has reinitialized, reason=Registration Timeout;"),
    ("CANOPY", "System Reset Exception -- External Hard Reset Watchdog"),
    ("CANOPY", "SYSTEM STARTUP"),
    (None, "System rebooted due to watchdog reset"),
    (None, "Restarting system, free memory 1024 lower than threshold"),
])
def test_start_messages(program, message):
    assert detect(program, message) == ("cold_start", None)


@pytest.mark.parametrize(("program", "message"), [
    ("%SYS-5-CONFIG_I", "Configured from console by jdoe on vty0"),
    ("%SYS-5-SCHEDULED_RELOAD", "Reload requested for 23:45:00 by jdoe"),
    ("%SNMP-5-WARMSTART", "SNMP agent on host sw is undergoing a warm start"),
    ("%PARSER-5-CFGLOG_LOGGEDCMD", "User:jdoe logged command: banner Reload requested by nobody"),
    ("system,info", "new script added by admin"),
    ("system,info,account", "user router rebooted logged in from 192.0.2.1 via ssh"),
    ("%LINK-3-UPDOWN", "Interface Gi1/0/1, changed state to up"),
    (None, "Restarting unresponsive process snmpd"),
    (None, "fan warm start delay"),
    ("PTP700", "event; link_up; reason=Registration Timeout;"),
    ("PTP700", "note: event; sys_reboot; System Reboot"),
])
def test_other_messages_are_not_restarts(program, message):
    assert detect(program, message) is None


async def test_a_batch_without_restarts_does_not_touch_the_database():
    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"database used: {name}")

    event = SyslogEventIn(received_at=datetime(2026, 12, 23), device_ip="192.0.2.1", message="link up")

    await device_restarts.handle_ingested(Untouchable(), [event] * 100)
