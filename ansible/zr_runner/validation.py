"""Request validation for POST /runs. Error details never echo supplied values."""
import ipaddress
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List

from .inventory import PLATFORMS

# Built-in playbook catalog: only these names are accepted.
PLAYBOOKS = {
    "zr_show_version": "zr_show_version.yml",
    "zr_local_account": "zr_local_account.yml",
    "zr_radius_secret": "zr_radius_secret.yml",
}
LOCAL_ACCOUNT = "zr_local_account"
ACTIONS = ("check", "create", "delete")
RADIUS_SECRET = "zr_radius_secret"
RADIUS_ACTIONS = ("check", "set")
MAX_RADIUS_SERVERS = 4

DEFAULT_TIMEOUT = 600
MAX_TIMEOUT = 3600
MAX_HOSTS = 500

_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_HOST_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_ACCOUNT_USER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
# No "?" (Moxa inline help), quotes or spaces: the password goes into CLI lines.
_ACCOUNT_PASSWORD = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_ACCOUNT_KEYS = ("new_username", "new_password", "old_username")
_RADIUS_SECRET = re.compile(r"^[A-Za-z0-9]{16,64}$")
_RADIUS_KEYS = ("new_secret",)
_ADDRESS = re.compile(r"^[A-Za-z0-9_.:-]{1,255}$")
_KEY_TYPE = re.compile(r"^[A-Za-z0-9@._-]{1,64}$")
_PUBLIC_KEY = re.compile(r"^[A-Za-z0-9+/]{16,8192}={0,2}$")


class ValidationError(Exception):
    """The request is invalid (HTTP 422)."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


@dataclass
class RunRequest:
    run_id: str
    playbook: str
    extravars: Dict[str, Any]
    timeout_seconds: int
    hosts: List[Dict[str, Any]]

    @property
    def secrets(self) -> List[str]:
        out = []
        for h in self.hosts:
            for key in ("password", "enable_secret"):
                if h.get(key):
                    out.append(h[key])
            new_password = (h.get("account") or {}).get("new_password")
            if new_password:
                out.append(new_password)
            new_secret = (h.get("radius") or {}).get("new_secret")
            if new_secret:
                out.append(new_secret)
        return out


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value: Any, field: str, max_len: int = 512, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not value and not allow_empty) or len(value) > max_len:
        raise ValidationError("invalid %s" % field)
    return value


def _parse_account(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - set(_ACCOUNT_KEYS):
        raise ValidationError("invalid account")
    out: Dict[str, Any] = {}
    for key in _ACCOUNT_KEYS:
        value = raw.get(key)
        pattern = _ACCOUNT_PASSWORD if key == "new_password" else _ACCOUNT_USER
        if value is not None and not (isinstance(value, str) and pattern.match(value)):
            raise ValidationError("invalid account %s" % key)
        out[key] = value
    return out


def _parse_radius(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - set(_RADIUS_KEYS):
        raise ValidationError("invalid radius")
    value = raw.get("new_secret")
    if value is not None and not (isinstance(value, str) and _RADIUS_SECRET.match(value)):
        raise ValidationError("invalid radius new_secret")
    return {"new_secret": value}


def _parse_host_key(raw: Dict[str, Any]) -> Any:
    """The stored SSH host key, or None to trust the first one (#389). Required:
    a request that does not say is refused."""
    if "host_key" not in raw:
        raise ValidationError("missing host_key")
    value = raw["host_key"]
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"key_type", "public_key"}:
        raise ValidationError("invalid host_key")
    for field, pattern in (("key_type", _KEY_TYPE), ("public_key", _PUBLIC_KEY)):
        if not isinstance(value[field], str) or not pattern.match(value[field]):
            raise ValidationError("invalid host_key")
    return dict(value)


def _parse_host(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValidationError("invalid hosts")
    name = _text(raw.get("name"), "host name", 64)
    if not _HOST_NAME.match(name):
        raise ValidationError("invalid host name")
    address = _text(raw.get("host"), "host address", 255)
    if not _ADDRESS.match(address):
        raise ValidationError("invalid host address")
    port = raw.get("port")
    if not _is_int(port) or not 1 <= port <= 65535:
        raise ValidationError("invalid host port")
    platform = raw.get("platform")
    if platform not in PLATFORMS:
        raise ValidationError("unknown platform")
    enable = raw.get("enable_secret")
    if enable is not None:
        enable = _text(enable, "enable_secret", allow_empty=True)
    host = {
        "name": name,
        "host": address,
        "port": port,
        "platform": platform,
        "username": _text(raw.get("username"), "username"),
        "password": _text(raw.get("password"), "password", allow_empty=True),
        "enable_secret": enable or None,
        "host_key": _parse_host_key(raw),
    }
    if raw.get("account") is not None:
        host["account"] = _parse_account(raw["account"])
    if raw.get("radius") is not None:
        host["radius"] = _parse_radius(raw["radius"])
    return host


def _check_local_account(extravars: Dict[str, Any], hosts: List[Dict[str, Any]]) -> None:
    action = extravars.get("zr_action")
    if set(extravars) != {"zr_action"} or action not in ACTIONS:
        raise ValidationError("invalid zr_action")
    needs = {"create": ("new_username", "new_password"), "delete": ("old_username",)}.get(action, ())
    for host in hosts:
        account = host.get("account") or {}
        if any(not account.get(key) for key in needs):
            raise ValidationError("account is incomplete for %s" % action)


def _check_radius_secret(extravars: Dict[str, Any], hosts: List[Dict[str, Any]]) -> None:
    action = extravars.get("zr_action")
    if set(extravars) != {"zr_action", "zr_radius_servers"} or action not in RADIUS_ACTIONS:
        raise ValidationError("invalid zr_action")
    servers = extravars["zr_radius_servers"]
    if not isinstance(servers, list) or not 1 <= len(servers) <= MAX_RADIUS_SERVERS:
        raise ValidationError("invalid zr_radius_servers")
    for server in servers:
        try:
            if not isinstance(server, str) or "%" in server:
                raise ValueError
            ipaddress.ip_address(server)
        except ValueError:
            raise ValidationError("invalid zr_radius_servers")
    if len(set(servers)) != len(servers):
        raise ValidationError("invalid zr_radius_servers")
    for host in hosts:
        has_secret = bool((host.get("radius") or {}).get("new_secret"))
        if has_secret != (action == "set"):
            raise ValidationError("radius new_secret is %s for %s" % ("required" if action == "set" else "not allowed", action))


def parse_request(body: bytes) -> RunRequest:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValidationError("body is not valid JSON")
    if not isinstance(data, dict):
        raise ValidationError("body must be an object")
    run_id = data.get("run_id")
    if not isinstance(run_id, str) or not _RUN_ID.match(run_id):
        raise ValidationError("invalid run_id")
    playbook = data.get("playbook")
    if playbook not in PLAYBOOKS:
        raise ValidationError("unknown playbook")
    extravars = data.get("extravars", {})
    if not isinstance(extravars, dict) or not all(isinstance(k, str) for k in extravars):
        raise ValidationError("invalid extravars")
    timeout = data.get("timeout_seconds", DEFAULT_TIMEOUT)
    if not _is_int(timeout) or not 1 <= timeout <= MAX_TIMEOUT:
        raise ValidationError("invalid timeout_seconds")
    hosts_raw = data.get("hosts")
    if not isinstance(hosts_raw, list) or not hosts_raw or len(hosts_raw) > MAX_HOSTS:
        raise ValidationError("invalid hosts")
    hosts = [_parse_host(h) for h in hosts_raw]
    if playbook == LOCAL_ACCOUNT:
        _check_local_account(extravars, hosts)
    if playbook == RADIUS_SECRET:
        _check_radius_secret(extravars, hosts)
    elif any("radius" in h for h in hosts):
        raise ValidationError("radius is not allowed for this playbook")
    if len({h["name"] for h in hosts}) != len(hosts):
        raise ValidationError("duplicate host name")
    return RunRequest(run_id, playbook, extravars, timeout, hosts)
