"""Runner configuration, read once from the environment at startup."""
import os
import socket
from dataclasses import dataclass, field
from typing import Callable, List

DEFAULT_RUN_BASE = "/run/zr-ansible"
DEFAULT_PLAYBOOK_DIR = "/opt/zr/playbooks"
DEFAULT_COLLECTIONS_PATH = "/opt/zr/collections:/usr/share/ansible/collections"


def resolve_host(name: str) -> List[str]:
    """All addresses a host name resolves to (empty when it does not resolve)."""
    try:
        infos = socket.getaddrinfo(name, None)
    except OSError:
        return []
    return sorted({info[4][0] for info in infos})


@dataclass
class Config:
    token: str
    backend_host: str = "backend"
    run_base: str = DEFAULT_RUN_BASE
    playbook_dir: str = DEFAULT_PLAYBOOK_DIR
    collections_path: str = DEFAULT_COLLECTIONS_PATH
    bind: str = "0.0.0.0"
    port: int = 8890
    resolver: Callable[[str], List[str]] = field(default=resolve_host)


def load_config() -> Config:
    """Read the settings and remove the token from the process environment so
    that ansible and its modules never inherit it."""
    token = os.environ.pop("ANSIBLE_API_TOKEN", "")
    return Config(
        token=token,
        backend_host=os.environ.get("ANSIBLE_BACKEND_HOST", "backend") or "backend",
        run_base=os.environ.get("ZR_RUN_BASE", DEFAULT_RUN_BASE),
        playbook_dir=os.environ.get("ZR_PLAYBOOK_DIR", DEFAULT_PLAYBOOK_DIR),
        collections_path=os.environ.get("ZR_COLLECTIONS_PATH", DEFAULT_COLLECTIONS_PATH),
        port=int(os.environ.get("ZR_PORT", "8890")),
    )
