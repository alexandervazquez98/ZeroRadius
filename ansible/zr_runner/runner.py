"""Execute one run: per-run tmpfs directory, ansible-runner, masked result."""
import os
import shutil
import stat
import subprocess
import sys
from typing import Any, Dict, Iterable, List, Optional

from . import hostkeys
from .config import Config
from .inventory import render_inventory
from .masking import mask_secrets
from .validation import PLAYBOOKS, RunRequest

OUTPUT_LIMIT = 64 * 1024
MSG_LIMIT = 4096
SUMMARY_TASK = "ZR summary"

# Ansible behaviour that keeps secrets off disk and out of the output.
ANSIBLE_ENV = {
    "ANSIBLE_DISPLAY_ARGS_TO_STDOUT": "false",
    "ANSIBLE_RETRY_FILES_ENABLED": "false",
    "ANSIBLE_GATHERING": "explicit",
    "ANSIBLE_CACHE_PLUGIN": "memory",
    # Host keys are not checked by ansible but by hostkeys.py, inside paramiko
    # (#389): network_cli must therefore never use libssh.
    "ANSIBLE_HOST_KEY_CHECKING": "false",
    "ANSIBLE_NETWORK_CLI_SSH_TYPE": "paramiko",
    "ANSIBLE_NOCOLOR": "true",
    "ANSIBLE_FORCE_COLOR": "false",
    "ANSIBLE_DEPRECATION_WARNINGS": "false",
    "ANSIBLE_LOCALHOST_WARNING": "false",
    "ANSIBLE_PERSISTENT_CONNECT_TIMEOUT": "5",
}


def _ansible_run(**kwargs):
    """Thin seam over ansible_runner.run (replaced in tests)."""
    import ansible_runner

    return ansible_runner.run(**kwargs)


def _check_active(env: Dict[str, str]) -> bool:
    """Whether a Python process with ``env`` checks SSH host keys."""
    code = ("import sys, paramiko; "
            "sys.exit(not getattr(paramiko.Transport.start_client, 'zr_host_key_check', False))")
    done = subprocess.run([sys.executable, "-c", code], env=dict(os.environ, **env),
                          capture_output=True, timeout=60)
    return done.returncode == 0


def cleanup_stale(base: str) -> None:
    """Remove leftovers of a crashed run (called at startup)."""
    if not os.path.isdir(base):
        return
    for entry in os.listdir(base):
        shutil.rmtree(os.path.join(base, entry), ignore_errors=True)


def _runner_env(cfg: Config, run_dir: str) -> Dict[str, str]:
    env = dict(ANSIBLE_ENV)
    env.update(
        {
            "HOME": os.path.join(run_dir, "home"),
            "ANSIBLE_HOME": os.path.join(run_dir, "home", ".ansible"),
            "ANSIBLE_LOCAL_TEMP": os.path.join(run_dir, "tmp"),
            "ANSIBLE_REMOTE_TEMP": os.path.join(run_dir, "tmp"),
            "ANSIBLE_PERSISTENT_CONTROL_PATH_DIR": os.path.join(run_dir, "pc"),
            "ANSIBLE_COLLECTIONS_PATH": cfg.collections_path,
            "TMPDIR": os.path.join(run_dir, "tmp"),
            # Library deprecation warnings only add noise to the job output.
            "PYTHONWARNINGS": "ignore",
        }
    )
    return env


def _read_stdout(result: Any) -> str:
    stream = getattr(result, "stdout", None)
    if stream is None:
        return ""
    try:
        data = stream.read() if hasattr(stream, "read") else str(stream)
    except Exception:
        return ""
    return data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)


def _event_msg(event: Dict[str, Any]) -> str:
    res = (event.get("event_data") or {}).get("res") or {}
    if not isinstance(res, dict):
        return str(res)
    for key in ("msg", "stdout"):
        value = res.get(key)
        if value:
            return value if isinstance(value, str) else str(value)
    return ""


def derive_hosts(names: List[str], stats: Optional[Dict[str, Any]], events: Iterable[Dict[str, Any]],
                 run_status: str) -> Dict[str, Dict[str, str]]:
    """Per-host status (ok/changed/failed/unreachable/skipped) from stats, msg from events."""
    stats = stats or {}
    messages: Dict[str, str] = {}
    problems: Dict[str, str] = {}
    for event in events or []:
        kind = event.get("event")
        host = (event.get("event_data") or {}).get("host")
        if not host:
            continue
        if kind in ("runner_on_failed", "runner_on_unreachable"):
            problems[host] = _event_msg(event)
        elif kind == "runner_on_ok" and (event.get("event_data") or {}).get("task") == SUMMARY_TASK:
            messages[host] = _event_msg(event)

    def count(key: str, name: str) -> int:
        return int((stats.get(key) or {}).get(name, 0) or 0)

    out: Dict[str, Dict[str, str]] = {}
    for name in names:
        if count("dark", name):
            status = "unreachable"
        elif count("failures", name):
            status = "failed"
        elif count("changed", name):
            status = "changed"
        elif count("ok", name):
            status = "ok"
        elif count("skipped", name):
            status = "skipped"
        else:
            status = "failed"
        msg = problems.get(name) or messages.get(name) or ""
        if not msg and status == "failed":
            msg = "run timed out" if run_status == "timeout" else "no result reported"
        out[name] = {"status": status, "msg": msg}
    return out


def _error_response(req: RunRequest, status: str, msg: str) -> Dict[str, Any]:
    return {
        "run_id": req.run_id,
        "status": status,
        "rc": None,
        "hosts": {h["name"]: {"status": "failed", "msg": msg} for h in req.hosts},
        "output": "",
    }


def execute_run(req: RunRequest, cfg: Config) -> Dict[str, Any]:
    """Run the playbook and return the response body. Always removes the run dir."""
    run_dir = os.path.join(cfg.run_base, req.run_id)
    try:
        os.makedirs(cfg.run_base, mode=0o700, exist_ok=True)
        os.mkdir(run_dir, 0o700)
        os.chmod(run_dir, stat.S_IRWXU)
        for sub in ("home", "tmp", "pc", "inventory", "hostkeys"):
            os.mkdir(os.path.join(run_dir, sub), 0o700)
        inventory_path = os.path.join(run_dir, "inventory", "hosts.yml")
        fd = os.open(inventory_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(render_inventory(req.hosts))

        keys_dir = os.path.join(run_dir, "hostkeys")
        hostkeys.write_expected(
            keys_dir, [{k: h[k] for k in ("name", "host", "port", "host_key")} for h in req.hosts]
        )
        env = dict(_runner_env(cfg, run_dir), **hostkeys.environment(keys_dir))

        secrets = req.secrets
        try:
            if not _check_active(env):
                return _error_response(req, "error", "runner error: the SSH host key check is not active")
            result = _ansible_run(
                private_data_dir=run_dir,
                project_dir=cfg.playbook_dir,
                playbook=PLAYBOOKS[req.playbook],
                inventory=inventory_path,
                extravars=req.extravars,
                envvars=env,
                timeout=req.timeout_seconds,
                ident="run",
                quiet=True,
                rotate_artifacts=0,
            )
            status = result.status if result.status in ("successful", "failed", "timeout") else "error"
            rc = result.rc
            hosts = derive_hosts([h["name"] for h in req.hosts], getattr(result, "stats", None),
                                 list(getattr(result, "events", []) or []), status)
            output = _read_stdout(result)
        except Exception as exc:  # never include the message: it may carry the inventory
            return _error_response(req, "error", "runner error: %s" % type(exc).__name__)

        for name, info in hosts.items():
            info["msg"] = mask_secrets(info["msg"], secrets)[:MSG_LIMIT]
            offered, refused = hostkeys.reported(keys_dir, name)
            if offered:  # the backend stores a first key and keeps a changed one
                info["host_key"] = offered
            if refused:
                info.update(status="failed", msg=hostkeys.CHANGED)
        output = mask_secrets(output, secrets)[:OUTPUT_LIMIT]
        return {"run_id": req.run_id, "status": status, "rc": rc, "hosts": hosts, "output": output}
    except OSError as exc:
        return _error_response(req, "error", "runner error: %s" % type(exc).__name__)
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
