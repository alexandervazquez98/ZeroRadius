"""Fake `docker` CLI for the HA shell script tests (#155).

The HA scripts talk to MariaDB only through `docker exec` into the local
database container. This fake records every call (arguments and stdin) and
answers from a list of rules, so a test can describe a node and its primary
without Docker.

A rule is ``(pattern, outputs, exit_code)``: the first rule whose regular
expression matches ``" ".join(args) + "\\n" + stdin`` answers. ``outputs`` is
a string or a list; a list is consumed one entry per matching call and its
last entry repeats, which models state changing over time (for example
replication that is not configured before the script and running after).
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
HA_DIR = REPO_ROOT / "scripts" / "ha"

# Matches the call that reads the node settings from the container.
ENV_CALL = r"printf 'NODE_ROLE="
# Matches SQL sent to the local database / to a remote one.
LOCAL = r"^(?!.*ZR_HOST=)"
REMOTE = r"ZR_HOST="

_FAKE = """#!{python}
import json, re, sys
rules = json.load(open({rules!r}))
state_path = {state!r}
try:
    state = json.load(open(state_path))
except (OSError, ValueError):
    state = {{}}
args = sys.argv[1:]
data = "" if "-i" not in args else sys.stdin.read()
with open({calls!r}, "a") as fh:
    fh.write(json.dumps({{"args": args, "stdin": data}}) + "\\n")
text = " ".join(args) + "\\n" + data
for index, (pattern, outputs, code) in enumerate(rules):
    if re.search(pattern, text, re.S):
        if isinstance(outputs, list):
            used = state.get(str(index), 0)
            out = outputs[min(used, len(outputs) - 1)]
            state[str(index)] = used + 1
            json.dump(state, open(state_path, "w"))
        else:
            out = outputs
        sys.stdout.write(out)
        sys.exit(code)
sys.stderr.write("fake docker: no rule for: " + text[:300] + "\\n")
sys.exit(97)
"""


def node_env(**values: str) -> str:
    """Output of the settings call, e.g. node_env(NODE_ROLE="replica")."""
    keys = [
        "NODE_ROLE",
        "NODE_NAME",
        "DB_PRIMARY_HOST",
        "DB_PRIMARY_PORT",
        "MYSQL_DATABASE",
        "DB_REPLICATION_USER",
        "DB_REPLICATION_PASSWORD",
    ]
    return "".join(f"{key}={values.get(key, '')}\n" for key in keys)


def slave_status(
    host: str = "db-primary.example.net",
    io: str = "Yes",
    sql: str = "Yes",
    server_id: str = "11",
    io_error: str = "",
    sql_error: str = "",
    io_pos: str = "0-11-42",
    port: str = "3306",
) -> str:
    return f"""*************************** 1. row ***************************
               Master_Host: {host}
               Master_Port: {port}
          Slave_IO_Running: {io}
         Slave_SQL_Running: {sql}
             Last_IO_Error: {io_error}
            Last_SQL_Error: {sql_error}
     Seconds_Behind_Master: 0
          Master_Server_Id: {server_id}
               Gtid_IO_Pos: {io_pos}
"""


@dataclass
class Run:
    returncode: int
    stdout: str
    stderr: str
    calls: list = field(default_factory=list)

    @property
    def sql(self) -> list[str]:
        """Stdin of every call, in order (the SQL each call sent)."""
        return [call["stdin"] for call in self.calls]

    def local_sql(self) -> str:
        return "\n".join(
            c["stdin"] for c in self.calls if "ZR_HOST" not in " ".join(c["args"])
        )

    def remote_sql(self) -> str:
        return "\n".join(
            c["stdin"] for c in self.calls if "ZR_HOST" in " ".join(c["args"])
        )


def run_script(
    tmp_path: Path,
    script: str,
    rules: list,
    *args: str,
    env_file: Path | None = None,
    script_dir: Path = HA_DIR,
    extra_env: dict | None = None,
) -> Run:
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules))
    calls_path = tmp_path / "calls.jsonl"
    fake = tmp_path / "docker"
    fake.write_text(
        _FAKE.format(
            python=sys.executable,
            rules=str(rules_path),
            state=str(tmp_path / "state.json"),
            calls=str(calls_path),
        )
    )
    fake.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "ZR_WAIT_SECONDS": "3",
        "ZR_POLL_INTERVAL": "0",
        "ZR_ENV_FILE": str(env_file or tmp_path / "missing.env"),
        **(extra_env or {}),
    }
    result = subprocess.run(
        ["bash", str(script_dir / script), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    calls = []
    if calls_path.exists():
        calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
    return Run(result.returncode, result.stdout, result.stderr, calls)
