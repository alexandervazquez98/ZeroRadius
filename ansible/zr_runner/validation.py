"""Request validation for POST /runs. Error details never echo supplied values."""
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List

from .inventory import PLATFORMS

# Built-in playbook catalog: only these names are accepted.
PLAYBOOKS = {"zr_show_version": "zr_show_version.yml"}

DEFAULT_TIMEOUT = 600
MAX_TIMEOUT = 3600
MAX_HOSTS = 500

_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_HOST_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_ADDRESS = re.compile(r"^[A-Za-z0-9_.:-]{1,255}$")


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
        return out


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value: Any, field: str, max_len: int = 512, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not value and not allow_empty) or len(value) > max_len:
        raise ValidationError("invalid %s" % field)
    return value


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
    return {
        "name": name,
        "host": address,
        "port": port,
        "platform": platform,
        "username": _text(raw.get("username"), "username"),
        "password": _text(raw.get("password"), "password", allow_empty=True),
        "enable_secret": enable or None,
    }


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
    if len({h["name"] for h in hosts}) != len(hosts):
        raise ValidationError("duplicate host name")
    return RunRequest(run_id, playbook, extravars, timeout, hosts)
