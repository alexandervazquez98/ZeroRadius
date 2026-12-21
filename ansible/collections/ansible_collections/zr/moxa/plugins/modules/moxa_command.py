#!/usr/bin/python
# -*- coding: utf-8 -*-
from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
module: moxa_command
short_description: Run read-only show commands on a Moxa EDS switch
description:
  - Connects over SSH with Netmiko (moxa_nos) and returns the output of C(show) commands.
  - "Meant for C(connection: local); host, port, username and password come from host variables."
options:
  host:
    description: Switch address.
    type: str
    required: true
  port:
    description: SSH port.
    type: int
    default: 22
  username:
    description: SSH user.
    type: str
    required: true
  password:
    description: SSH password.
    type: str
    required: true
  commands:
    description: Commands to run. Only C(show ...) commands are accepted.
    type: list
    elements: str
    required: true
  timeout:
    description: Seconds to wait for connection and for each command.
    type: int
    default: 30
author:
  - ZeroRadius
"""

EXAMPLES = r"""
- zr.moxa.moxa_command:
    host: "{{ ansible_host }}"
    port: "{{ ansible_port }}"
    username: "{{ ansible_user }}"
    password: "{{ ansible_password }}"
    commands: [show version]
"""

RETURN = r"""
stdout:
  description: Output of each command.
  returned: always
  type: list
  elements: str
stdout_lines:
  description: Output of each command split in lines.
  returned: always
  type: list
  elements: list
"""

from ansible.module_utils.basic import AnsibleModule


def build_module():
    return AnsibleModule(
        argument_spec=dict(
            host=dict(type="str", required=True),
            port=dict(type="int", default=22),
            username=dict(type="str", required=True),
            password=dict(type="str", required=True, no_log=True),
            commands=dict(type="list", elements="str", required=True),
            timeout=dict(type="int", default=30),
        ),
        supports_check_mode=True,
    )


def validate_commands(commands):
    """Return the first command that is not a show command, or None."""
    for command in commands:
        if not command.strip().lower().startswith("show"):
            return command
    return None


def main():
    module = build_module()
    p = module.params
    bad = validate_commands(p["commands"])
    if bad is not None:
        module.fail_json(msg="moxa_command only accepts show commands; use moxa_config to change the switch")

    from ansible_collections.zr.moxa.plugins.module_utils import moxa_netmiko

    conn = None
    try:
        conn = moxa_netmiko.connect(p["host"], p["port"], p["username"], p["password"], p["timeout"])
        outputs = [moxa_netmiko.run_cli(conn, c, p["timeout"]) for c in p["commands"]]
    except Exception as exc:  # Netmiko raises many unrelated exception types
        module.fail_json(msg="Moxa session failed: %s" % type(exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.disconnect()
            except Exception:
                pass
    module.exit_json(changed=False, stdout=outputs, stdout_lines=[o.split("\n") for o in outputs])


if __name__ == "__main__":
    main()
