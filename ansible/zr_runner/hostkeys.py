"""SSH host key check of every connection of a run (#389).

Ansible network_cli and Netmiko both connect with paramiko, whose
``Transport.start_client`` does the key exchange. The check wraps it, so it runs
inside the connection that would send the credentials, after the server has
proved it holds the key and before any authentication.

The run directory holds what is expected (``keys.json``, one entry per host) and
receives what each host offered. It is used by several processes of one run.
``install`` is called at interpreter start by ``hook/sitecustomize.py``.
"""
import ipaddress
import json
import os
import socket
import tempfile
from typing import Any, Dict, List, Optional, Tuple

ENV = "ZR_HOST_KEYS_DIR"
CHANGED = "SSH host key changed: no credentials were sent"
_HERE = os.path.dirname(os.path.abspath(__file__))


def environment(run_dir: str) -> Dict[str, str]:
    """Variables that make every Python process of a run check host keys."""
    paths = [os.path.join(_HERE, "hook"), os.path.dirname(_HERE), os.environ.get("PYTHONPATH", "")]
    return {ENV: run_dir, "PYTHONPATH": os.pathsep.join(p for p in paths if p)}


def _write(path: str, data: Any, replace: bool = True) -> None:
    """Write a whole file at once; with ``replace=False`` the first writer wins."""
    fd, temp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    try:
        if replace:
            os.replace(temp, path)
        else:
            try:
                os.link(temp, path)
            except FileExistsError:
                pass
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _read(path: str) -> Any:
    try:
        with open(path) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def write_expected(run_dir: str, entries: List[Dict[str, Any]]) -> None:
    """``entries``: {name, host, port, host_key: {key_type, public_key} or None}."""
    _write(os.path.join(run_dir, "keys.json"), entries)


def record(run_dir: str, name: str, offered: Dict[str, str], *, changed: bool) -> None:
    _write(os.path.join(run_dir, "%s.%s.json" % ("changed" if changed else "ok", name)), offered)


def reported(run_dir: str, name: str) -> Tuple[Optional[Dict[str, str]], bool]:
    """(offered key, whether it was refused) of one host; (None, False) if it never connected."""
    refused = _read(os.path.join(run_dir, "changed.%s.json" % name))
    if refused:
        return refused, True
    return _read(os.path.join(run_dir, "ok.%s.json" % name)), False


def _address(value: str) -> str:
    ip = ipaddress.ip_address(value.split("%")[0])
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def _expected(run_dir: str, peer: Tuple[str, int]) -> List[Dict[str, Any]]:
    """Entries of the address this connection really reached."""
    out = []
    for entry in _read(os.path.join(run_dir, "keys.json")) or []:
        if entry["port"] != peer[1]:
            continue
        try:
            found = {_address(i[4][0]) for i in socket.getaddrinfo(entry["host"], entry["port"])}
        except socket.gaierror:  # not this host: it could not be connected to by name
            continue
        if _address(peer[0]) in found:
            out.append(entry)
    return out


def _pin(run_dir: str, name: str) -> str:
    return os.path.join(run_dir, "pin.%s.json" % name)


def _prefer(transport: Any, key_types: List[str]) -> None:
    """Ask first for the stored key type; a device without it offers another key,
    which does not match."""
    wanted: List[str] = []
    for key_type in key_types:
        wanted += ["rsa-sha2-512", "rsa-sha2-256", "ssh-rsa"] if key_type == "ssh-rsa" else [key_type]
    options = transport.get_security_options()
    first = [t for t in dict.fromkeys(wanted) if t in options.key_types]
    options.key_types = first + [t for t in options.key_types if t not in first]


def install() -> None:
    import paramiko

    original = paramiko.Transport.start_client
    if getattr(original, "zr_host_key_check", False):
        return

    def refuse(transport: Any, reason: str) -> None:
        transport.close()
        raise paramiko.SSHException(reason)

    def start_client(self, event=None, timeout=None):
        if event is not None:  # would return before there is a key to check
            refuse(self, "SSH host key cannot be checked: not connected")
        try:
            run_dir = os.environ[ENV]
            entries = _expected(run_dir, self.sock.getpeername()[:2])
            known = {e["name"]: e["host_key"] or _read(_pin(run_dir, e["name"])) for e in entries}
        except Exception as exc:
            refuse(self, "SSH host key store cannot be read: not connected (%s)" % type(exc).__name__)
        if not entries:
            refuse(self, "No stored SSH host key entry for this connection: not connected")
        _prefer(self, [k["key_type"] for k in known.values() if k])

        original(self, timeout=timeout)

        key = self.get_remote_server_key()
        offered = {"key_type": key.get_name(), "public_key": key.get_base64()}
        changed = []
        for name, expected in known.items():
            if expected is None:  # first key: the rest of the run must see the same one
                _write(_pin(run_dir, name), offered, replace=False)
                expected = _read(_pin(run_dir, name))
            if expected["public_key"] != offered["public_key"]:
                changed.append(name)
        for name in known:
            record(run_dir, name, offered, changed=name in changed)
        if changed:
            refuse(self, CHANGED)

    start_client.zr_host_key_check = True
    paramiko.Transport.start_client = start_client
