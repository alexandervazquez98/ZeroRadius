"""Per-run inventory: one YAML file in the run directory (tmpfs, deleted afterwards)."""
import json
from typing import Any, Dict, List

# platform -> ansible_network_os (None: not a network_cli platform)
PLATFORMS: Dict[str, Any] = {
    "ios": "cisco.ios.ios",
    "nxos": "cisco.nxos.nxos",
    "aoscx": "arubanetworks.aoscx.aoscx",
    "routeros": "community.routeros.routeros",
    "moxa": None,
}

# Variables that carry a secret are written as !unsafe so that a password with
# "{{" or "{%" is never templated.
_SECRET_KEYS = {"ansible_password", "ansible_become_password", "zr_new_password", "zr_new_secret"}


def host_vars(host: Dict[str, Any]) -> Dict[str, Any]:
    """Inventory variables of one host (the contract of the runner)."""
    platform = host["platform"]
    variables: Dict[str, Any] = {
        "ansible_host": host["host"],
        "ansible_port": host["port"],
        "ansible_user": host["username"],
        "ansible_password": host["password"],
        "zr_platform": platform,
    }
    account = host.get("account") or {}
    for var, key in (("zr_new_user", "new_username"), ("zr_new_password", "new_password"),
                     ("zr_old_user", "old_username")):
        if account.get(key):
            variables[var] = account[key]
    if (host.get("radius") or {}).get("new_secret"):
        variables["zr_new_secret"] = host["radius"]["new_secret"]
    if platform == "moxa":
        variables["ansible_connection"] = "local"
        variables["ansible_python_interpreter"] = "{{ ansible_playbook_python }}"
        return variables
    variables["ansible_connection"] = "ansible.netcommon.network_cli"
    variables["ansible_network_os"] = PLATFORMS[platform]
    variables["ansible_command_timeout"] = 60
    variables["ansible_connect_timeout"] = 30
    if host.get("enable_secret"):
        variables["ansible_become"] = True
        variables["ansible_become_method"] = "enable"
        variables["ansible_become_password"] = host["enable_secret"]
    return variables


def _scalar(key: str, value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = json.dumps(str(value), ensure_ascii=False)  # JSON string = valid YAML scalar
    if key in _SECRET_KEYS:
        return "!unsafe " + text
    return text


def render_inventory(hosts: List[Dict[str, Any]]) -> str:
    """YAML inventory: every host under `all`, plus one group per platform."""
    lines = ["all:", "  hosts:"]
    for host in hosts:
        lines.append("    %s:" % json.dumps(host["name"]))
        for key, value in host_vars(host).items():
            lines.append("      %s: %s" % (key, _scalar(key, value)))
    lines.append("  children:")
    for platform in PLATFORMS:
        members = [h["name"] for h in hosts if h["platform"] == platform]
        if not members:
            continue
        lines.append("    %s:" % platform)
        lines.append("      hosts:")
        for name in members:
            lines.append("        %s: {}" % json.dumps(name))
    return "\n".join(lines) + "\n"
