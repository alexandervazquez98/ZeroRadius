#!/usr/bin/python
# -*- coding: utf-8 -*-
from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
module: moxa_config
short_description: Apply configuration lines on a Moxa EDS switch
description:
  - Enters configuration mode (C(configure)), sends the lines, leaves with C(end) and
    optionally runs C(save config).
  - "No idempotence check is made: when lines are sent the result is C(changed)."
  - In check mode nothing is sent to the switch (not even a connection is opened).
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
  lines:
    description: Configuration lines, in order.
    type: list
    elements: str
    required: true
  save:
    description: Run C(save config) after the lines were applied.
    type: bool
    default: false
  timeout:
    description: Seconds to wait for connection and for each command.
    type: int
    default: 30
author:
  - ZeroRadius
"""

EXAMPLES = r"""
- zr.moxa.moxa_config:
    host: "{{ ansible_host }}"
    username: "{{ ansible_user }}"
    password: "{{ ansible_password }}"
    lines: ["interface ethernet 1/12", "name GESTION"]
    save: true
"""

RETURN = r"""
commands:
  description: Lines sent (or that would be sent in check mode).
  returned: always
  type: list
  elements: str
stdout:
  description: Output of the configuration session.
  returned: when not in check mode
  type: str
"""

from ansible.module_utils.basic import AnsibleModule


def build_module():
    return AnsibleModule(
        argument_spec=dict(
            host=dict(type="str", required=True),
            port=dict(type="int", default=22),
            username=dict(type="str", required=True),
            password=dict(type="str", required=True, no_log=True),
            lines=dict(type="list", elements="str", required=True),
            save=dict(type="bool", default=False),
            timeout=dict(type="int", default=30),
        ),
        supports_check_mode=True,
    )


def plan_commands(lines, save):
    """Full command sequence for a configuration push."""
    seq = ["configure"] + [l for l in lines if l.strip()] + ["end"]
    if save:
        seq.append("save config")
    return seq


def apply_lines(conn, lines, save, timeout, run_cli, has_error):
    """Send the plan; stop at the first rejected line but always leave config mode."""
    out, error = [], None
    run_cli(conn, "configure", timeout)
    try:
        for line in lines:
            if not line.strip():
                continue
            text = run_cli(conn, line, timeout)
            out.append(text)
            if has_error(text):
                error = "switch rejected a configuration line"
                break
    finally:
        run_cli(conn, "end", timeout)
    if error is None and save:
        out.append(run_cli(conn, "save config", timeout))
    return "\n".join(o for o in out if o), error


def main():
    module = build_module()
    p = module.params
    commands = plan_commands(p["lines"], p["save"])
    if not [l for l in p["lines"] if l.strip()]:
        module.exit_json(changed=False, commands=[])
    if module.check_mode:
        module.exit_json(changed=True, commands=commands)

    from ansible_collections.zr.moxa.plugins.module_utils import moxa_netmiko

    conn = None
    try:
        conn = moxa_netmiko.connect(p["host"], p["port"], p["username"], p["password"], p["timeout"])
        stdout, error = apply_lines(
            conn, p["lines"], p["save"], p["timeout"], moxa_netmiko.run_cli, moxa_netmiko.has_error
        )
    except Exception as exc:
        module.fail_json(msg="Moxa session failed: %s" % type(exc).__name__, commands=commands)
    finally:
        if conn is not None:
            try:
                conn.disconnect()
            except Exception:
                pass
    if error:
        module.fail_json(msg=error, commands=commands, stdout=stdout)
    module.exit_json(changed=True, commands=commands, stdout=stdout)


if __name__ == "__main__":
    main()
