"""Primary deploy runner (#250): scripts/deploy/deploy.sh.

The script is run with bash against a throwaway git repository (a bare origin
with tags v1.0.0 and v1.1.0, and a clone the script deploys) and a fake
`docker` first on PATH. The fake models one primary node: `compose up` swaps
the running code to the checked-out release (and applies its migration),
`compose up --no-build` brings back the retagged rollback images, and each
health probe answers from that state. A test can make one probe fail on the
new release, or make a build, dump or downgrade fail.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "deploy" / "deploy.sh"

CONTAINERS = ["radius-backend", "radius-frontend", "radius-server", "radius-syslog"]

FAKE_DOCKER = r'''#!{python}
import json, sys
cfg_path, state_path, calls_path = {cfg!r}, {state!r}, {calls!r}
cfg = json.load(open(cfg_path))
try:
    st = json.load(open(state_path))
except (OSError, ValueError):
    st = {{"deployed": "old", "rev": cfg["old_rev"]}}
args = sys.argv[1:]
data = sys.stdin.read() if "-i" in args else ""
with open(calls_path, "a") as fh:
    fh.write(json.dumps({{"args": args, "stdin": data}}) + "\n")
text = " ".join(args) + "\n" + data
new = st["deployed"] == "new"
# True once `up --no-build` brought the previous release back.
rolled = st.get("rolled_back", False)
fail = set(cfg.get("fail_on_new" if new else "fail_on_rollback", [])) if new or rolled else set()
version = cfg["new"] if new else cfg["old"]
head = cfg["new_rev"] if new else cfg["old_rev"]
out, code = "", 0

def save():
    json.dump(st, open(state_path, "w"))

if args[0] == "compose":
    if "downgrade" in args:
        code = 1 if cfg.get("downgrade_fails") else 0
    elif "build" in args and cfg.get("build_sleep"):
        import time
        time.sleep(cfg["build_sleep"])
    elif "build" in args and cfg.get("build_fails"):
        code = 1
    elif "build" in args and "ansible" in args and cfg.get("runner_build_fails"):
        code = 1
    elif "config" in args:
        if cfg.get("services_fails"):
            code = 1
        else:
            # The banner scripts/start.sh prints before running compose.
            out = "Linux detected - using host networking\n" + "\n".join(cfg.get("services", [])) + "\n"
    elif "up" in args:
        named = [a for a in args if a in cfg.get("services", [])]
        started = named or cfg.get("services", [])
        if "--no-build" in args:
            st["deployed"] = "old"
            st["rolled_back"] = True
            if cfg.get("rollback_up_fails"):
                code = 1
        else:
            st["deployed"] = "new"
            st["rev"] = cfg["new_rev"]
            if cfg.get("core_up_fails") and "frontend" in started:
                code = 1
        # The backend stops the container of a disabled module while compose
        # still waits for it (#313).
        if cfg.get("module_disabled") and "--wait" in args and {{"ansible", "oxidized"}} & set(started):
            sys.stderr.write("container radius-ansible exited (143)\n")
            code = 1
        save()
elif args[0] == "tag":
    if args[1] == "sha256:id-radius-ansible" and cfg.get("runner_image_gone"):
        sys.stderr.write("No such image: " + args[1] + "\n")
        code = 1
elif args[0] == "ps":
    if cfg.get("ps_fails"):
        code = 1
    elif cfg.get("runner"):
        out = "radius-ansible\n"
elif args[:2] == ["image", "inspect"]:
    code = 1 if cfg.get("runner_image_gone") else 0
elif args[0] == "inspect":
    name = args[-1]
    if "Config.Labels" in text:
        # "<state>|<compose files label>", only for the containers in cfg.
        labels = cfg.get("labels", {{}})
        if name in labels:
            out = "running|" + labels[name] + "\n"
        else:
            code = 1
    elif rolled and name in cfg.get("down_after_rollback", []):
        out = "exited \n"
    elif "Config.Image" in text:
        out = "zeroradius-" + {{"radius-backend": "backend", "radius-frontend": "frontend",
                               "radius-server": "radius", "radius-syslog": "syslog",
                               "radius-ansible": "ansible"}}[name] + "\n"
    elif "{{{{.Image}}}}" in text:
        out = "sha256:id-" + name + "\n"
    elif "containers" in fail:
        out = "running unhealthy\n"
    else:
        out = "running healthy\n" if name in ("radius-backend", "radius-db") else "running \n"
elif args[0] == "exec":
    if "main.py" in text:
        out = version + "\n"
    elif "alembic current" in text:
        rev = cfg["old_rev"] if "alembic" in fail else st["rev"]
        out = rev + (" (head)" if rev == head else "") + "\n"
    elif "alembic heads" in text:
        out = head + " (head)\n"
    elif "alembic downgrade" in text:
        if cfg.get("downgrade_fails"):
            code = 1
        else:
            st["rev"] = args[-1]
            save()
    elif "/health" in text:
        if not new and cfg.get("old_health_without_version"):
            out = "ok None\n"
        else:
            out = ("degraded" if "health" in fail else "ok") + " " + (cfg["old"] if "version" in fail else version) + "\n"
    elif "radclient" in text:
        out = ("failed" if "status_server" in fail else cfg.get("status_server", "ok")) + "\n"
    elif "mariadb-dump" in text:
        if cfg.get("dump_fails"):
            code = 2
        else:
            out = "-- MariaDB dump\nCREATE TABLE nas (id int);\n-- Dump completed on 2026-12-19 12:00:00\n"
    elif "INSERT INTO deployments" in text:
        code = 1 if cfg.get("deployments_insert_fails") else 0
    elif "node_heartbeats" in text:
        out = (cfg["old"] if "heartbeat" in fail else version) + "\n"
    else:
        sys.stderr.write("fake docker: no answer for: " + text[:300] + "\n")
        code = 97
else:
    sys.stderr.write("fake docker: unknown command " + args[0] + "\n")
    code = 97
sys.stdout.write(out)
sys.exit(code)
'''


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
        env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.net",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.net"},
    ).stdout.strip()


def _write_release(repo: Path, version: str, migrations: list[str]) -> None:
    (repo / "backend" / "app").mkdir(parents=True, exist_ok=True)
    (repo / "backend" / "app" / "main.py").write_text(
        f'app = FastAPI(\n    title="x",\n    version="{version}",\n)\n'
    )
    versions = repo / "backend" / "alembic" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    for name in migrations:
        (versions / f"{name}_rev.py").write_text(f'revision = "{name}"\n')


class Node:
    def __init__(self, tmp: Path, migration: bool = False, role: str | None = None,
                 changelog: str | None = None, **cfg):
        self.tmp = tmp
        origin = tmp / "origin.git"
        seed = tmp / "seed"
        self.repo = tmp / "zeroradius"
        self.backups = tmp / "backups"
        _git(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        _git(tmp, "init", "-q", "-b", "main", str(seed))
        _write_release(seed, "1.0.0", ["a1"])
        _git(seed, "add", "-A")
        _git(seed, "commit", "-q", "-m", "v1.0.0")
        _git(seed, "tag", "v1.0.0")
        _write_release(seed, "1.1.0", ["a1", "b2"] if migration else ["a1"])
        (seed / "CHANGES").write_text("1.1.0\n")
        if changelog is not None:
            (seed / "CHANGELOG.md").write_text(changelog)
        _git(seed, "add", "-A")
        _git(seed, "commit", "-q", "-m", "v1.1.0")
        _git(seed, "tag", "v1.1.0")
        _git(seed, "remote", "add", "origin", str(origin))
        _git(seed, "push", "-q", "origin", "main", "--tags")
        _git(tmp, "clone", "-q", str(origin), str(self.repo))
        _git(self.repo, "checkout", "-q", "--detach", "v1.0.0")
        if role:
            (self.repo / ".env").write_text(f"NODE_ROLE={role}\nNODE_NAME=site-a\nHEARTBEAT_INTERVAL=1\n")
        else:
            (self.repo / ".env").write_text("NODE_NAME=site-a\nHEARTBEAT_INTERVAL=1\n")
        self.old_commit = _git(self.repo, "rev-parse", "HEAD")
        self.new_commit = _git(self.repo, "rev-parse", "v1.1.0^{commit}")
        self.cfg = {
            "old": "1.0.0", "new": "1.1.0", "old_rev": "a1",
            "new_rev": "b2" if migration else "a1", **cfg,
        }
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.calls_path = tmp / "calls.jsonl"
        (tmp / "cfg.json").write_text(json.dumps(self.cfg))
        fake = self.bin / "docker"
        fake.write_text(FAKE_DOCKER.format(
            python=sys.executable, cfg=str(tmp / "cfg.json"),
            state=str(tmp / "state.json"), calls=str(self.calls_path),
        ))
        fake.chmod(0o755)

    def run(self, *args: str, stdin: str | None = None, **env) -> subprocess.CompletedProcess:
        base = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "DEPLOY_ROOT": str(self.repo),
            "DEPLOY_COMPOSE": "docker compose",
            "DEPLOY_BACKUP_DIR": str(self.backups),
            "DEPLOY_HEALTH_TIMEOUT": "2",
            "DEPLOY_POLL_INTERVAL": "0",
            "DEPLOY_HEARTBEAT_MARGIN": "0",
        }
        base.update(env)
        return subprocess.run(
            ["bash", str(SCRIPT), *args], env=base, input=stdin,
            capture_output=True, text=True, timeout=60,
        )

    @property
    def deployment_inserts(self) -> list[str]:
        """Standard input of every `INSERT INTO deployments` sent to the database."""
        if not self.calls_path.exists():
            return []
        entries = [json.loads(line) for line in self.calls_path.read_text().splitlines()]
        return [e["stdin"] for e in entries if "INSERT INTO deployments" in e["stdin"]]

    @property
    def calls(self) -> list[list[str]]:
        if not self.calls_path.exists():
            return []
        return [json.loads(line)["args"] for line in self.calls_path.read_text().splitlines()]

    def calls_with(self, *words: str) -> list[list[str]]:
        return [c for c in self.calls if all(w in c for w in words)]

    def index(self, *words: str) -> int:
        for i, c in enumerate(self.calls):
            if all(w in c for w in words):
                return i
        raise AssertionError(f"no call with {words}: {self.calls}")

    @property
    def head(self) -> str:
        return _git(self.repo, "rev-parse", "HEAD")


def _result(proc: subprocess.CompletedProcess) -> str:
    lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT:")]
    assert len(lines) == 1, proc.stdout + proc.stderr
    return lines[0]


# ------------------------------------------------------------- deployed ---


def test_deploys_a_release_without_migration(tmp_path):
    node = Node(tmp_path)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    assert node.head == node.new_commit
    for c in CONTAINERS:
        image = "zeroradius-" + {"radius-backend": "backend", "radius-frontend": "frontend",
                                 "radius-server": "radius", "radius-syslog": "syslog"}[c]
        # The image the container runs (its ID), not whatever :latest is now.
        assert ["tag", f"sha256:id-{c}", f"{image}:rollback-v1.0.0"] in node.calls
    assert node.index("tag") < node.index("compose", "build") < node.index("compose", "up")
    assert not node.calls_with("compose", "--no-build")
    assert not any("mariadb-dump" in " ".join(c) for c in node.calls)
    assert not node.backups.exists() or not list(node.backups.iterdir())


def test_deploys_a_release_with_migration_after_a_database_dump(tmp_path):
    node = Node(tmp_path, migration=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    (dump,) = list(node.backups.iterdir())
    assert dump.name.startswith("db-pre-v1.1.0-") and dump.name.endswith(".sql.gz")
    assert dump.stat().st_mode & 0o777 == 0o600
    assert subprocess.run(["gzip", "-dc", str(dump)], capture_output=True, text=True).stdout.endswith(
        "-- Dump completed on 2026-12-19 12:00:00\n"
    )
    dump_call = next(c for c in node.calls if "mariadb-dump" in " ".join(c))
    assert "--ignore-table" in " ".join(dump_call)
    # The backend (migrations) starts before the rest of the stack.
    first_up = node.index("compose", "up")
    assert node.calls[first_up][-1] == "backend"
    assert node.index("compose", "build") > node.calls.index(dump_call)
    assert str(dump) in proc.stdout


def test_dump_can_include_syslog(tmp_path):
    node = Node(tmp_path, migration=True)
    proc = node.run("--yes", "v1.1.0", DEPLOY_BACKUP_SYSLOG="yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    dump_call = next(c for c in node.calls if "mariadb-dump" in " ".join(c))
    assert "--ignore-table" not in " ".join(dump_call)


def test_disabled_status_server_does_not_block(tmp_path):
    node = Node(tmp_path, status_server="disabled")
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr


# ------------------------------------------------- deployments record (#251) ---


def test_a_successful_deploy_records_the_release_for_update_orders(tmp_path):
    node = Node(tmp_path)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert sql.startswith("INSERT INTO deployments (node_name, version, tag, commit_sha, deployed_at, result, replica_incompatible) VALUES (")
    assert f"('site-a', '1.1.0', 'v1.1.0', '{node.new_commit}', UTC_TIMESTAMP(6), 'deployed', NULL);" in sql
    # Written after the health gate passed, and the result is still the last line.
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    assert proc.stdout.strip().splitlines()[-1] == _result(proc)


def test_a_failed_record_only_warns_and_does_not_change_the_result(tmp_path):
    node = Node(tmp_path, deployments_insert_fails=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    assert "WARNING" in proc.stdout + proc.stderr
    assert "deployments" in proc.stdout + proc.stderr
    assert len(node.deployment_inserts) == 1


@pytest.mark.parametrize("fail", [["heartbeat"], ["health"]])
def test_a_rolled_back_deploy_records_nothing(tmp_path, fail):
    node = Node(tmp_path, fail_on_new=fail)
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert node.deployment_inserts == []


def test_a_failed_build_records_nothing(tmp_path):
    node = Node(tmp_path, build_fails=True)
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert node.deployment_inserts == []


def test_a_dry_run_records_nothing(tmp_path):
    node = Node(tmp_path)
    proc = node.run("--dry-run", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert node.deployment_inserts == []


def test_the_node_name_is_quoted_in_the_record(tmp_path):
    node = Node(tmp_path)
    (node.repo / ".env").write_text("NODE_NAME=o'brien\nHEARTBEAT_INTERVAL=1\n")
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert "('o''brien', '1.1.0'" in sql


# ---------------------------------------- replica-incompatible marker (#253) ---

MARKER = "**Replica-incompatible:** drops nodes.legacy_flag, which v1.0.0 still reads."


def _changelog(section_1_1_0: str = "", section_1_0_0: str = "") -> str:
    return (
        "# Changelog\n\n## [Unreleased]\n\n- next\n\n"
        f"## [v1.1.0] - 2026-12-20\n\n### Added\n\n- thing\n{section_1_1_0}\n"
        f"## [v1.0.0] - 2026-12-01\n\n- first\n{section_1_0_0}\n"
    )


def test_a_marker_in_the_release_section_is_recorded_and_printed(tmp_path):
    node = Node(tmp_path, changelog=_changelog(f"\n{MARKER}\n"))

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert "replica_incompatible) VALUES (" in sql
    assert "'drops nodes.legacy_flag, which v1.0.0 still reads.');" in sql
    assert "replicas: manual update required: drops nodes.legacy_flag" in proc.stdout
    # Printed in the plan (before anything changes) and again at the end.
    assert proc.stdout.count("replicas: manual update required") >= 2
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    assert proc.stdout.strip().splitlines()[-1] == _result(proc)


def test_the_plan_shows_the_marker_on_a_dry_run(tmp_path):
    node = Node(tmp_path, changelog=_changelog(f"\n{MARKER}\n"))
    proc = node.run("--dry-run", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "replicas: manual update required: drops nodes.legacy_flag" in proc.stdout


def test_a_release_without_a_marker_records_null(tmp_path):
    node = Node(tmp_path, changelog=_changelog())

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert "'deployed', NULL);" in sql
    assert "manual update required" not in proc.stdout


def test_a_missing_changelog_records_null(tmp_path):
    node = Node(tmp_path)
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert "'deployed', NULL);" in sql


def test_a_marker_in_another_versions_section_is_ignored(tmp_path):
    node = Node(tmp_path, changelog=_changelog(section_1_0_0=f"\n{MARKER}\n"))
    changelog_unreleased = (node.repo / "CHANGELOG.md")
    assert not changelog_unreleased.exists()  # still on v1.0.0, which has none

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert "'deployed', NULL);" in sql
    assert "manual update required" not in proc.stdout


def test_a_marker_in_the_unreleased_section_is_ignored(tmp_path):
    changelog = _changelog().replace("- next\n", f"- next\n\n{MARKER}\n")
    node = Node(tmp_path, changelog=changelog)
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert "'deployed', NULL);" in sql


def test_the_marker_needs_a_reason(tmp_path):
    node = Node(tmp_path, changelog=_changelog("\n**Replica-incompatible:**   \n"))
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert "'deployed', NULL);" in sql


def test_the_reason_is_quoted_and_truncated_to_255(tmp_path):
    long_reason = "it's " + "x" * 300
    node = Node(tmp_path, changelog=_changelog(f"\n**Replica-incompatible:** {long_reason}\n"))

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    assert "'it''s " + "x" * 250 + "');" in sql
    assert "x" * 251 not in sql


def test_a_multibyte_reason_is_cut_to_valid_utf8_in_the_c_locale(tmp_path):
    # Under LC_ALL=C bash cuts bytes: the cut must not leave half a character,
    # or MariaDB rejects the INSERT and the release is silently not flagged.
    node = Node(tmp_path, changelog=_changelog("\n**Replica-incompatible:** " + "\u00e9" * 200 + "\n"))

    proc = node.run("--yes", "v1.1.0", LC_ALL="C")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    (sql,) = node.deployment_inserts
    reason = sql.split("', '")[-1].rsplit("');", 1)[0]
    reason.encode("utf-8")  # no lone surrogates from undecodable bytes
    assert reason and set(reason) == {"\u00e9"}
    assert len(reason.encode("utf-8")) <= 255


# ----------------------------------------------------------- rolled back ---


@pytest.mark.parametrize(
    "check, reason",
    [
        ("containers", "containers"),
        ("health", "backend /health"),
        ("version", "app version"),
        ("status_server", "Status-Server"),
        ("heartbeat", "heartbeat"),
    ],
)
def test_failed_health_gate_rolls_back_the_images(tmp_path, check, reason):
    node = Node(tmp_path, fail_on_new=[check])

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 3, proc.stdout + proc.stderr
    result = _result(proc)
    assert result.startswith("RESULT: rolled_back to v1.0.0: health check failed: "), result
    assert reason in result
    assert node.head == node.old_commit
    assert ["tag", "zeroradius-backend:rollback-v1.0.0", "zeroradius-backend:latest"] in node.calls
    assert node.index("tag", "zeroradius-backend:latest") < node.index("compose", "--no-build")
    assert not any("downgrade" in c for c in node.calls)


def test_failed_gate_after_a_migration_downgrades_before_restoring_images(tmp_path):
    node = Node(tmp_path, migration=True, fail_on_new=["heartbeat"])

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert _result(proc).startswith("RESULT: rolled_back to v1.0.0: health check failed: heartbeat")
    downgrade = node.index("downgrade", "a1")
    assert downgrade < node.index("tag", "zeroradius-backend:latest")
    assert node.head == node.old_commit


def test_alembic_not_at_head_fails_the_gate(tmp_path):
    node = Node(tmp_path, migration=True, fail_on_new=["alembic"])
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "Alembic" in _result(proc)


# ---------------------------------------------------------------- failed ---


def test_failed_downgrade_stops_and_points_to_the_dump(tmp_path):
    node = Node(tmp_path, migration=True, fail_on_new=["heartbeat"], downgrade_fails=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = _result(proc)
    assert result.startswith("RESULT: failed: health check failed: heartbeat"), result
    (dump,) = list(node.backups.iterdir())
    assert str(dump) in proc.stdout
    # Images are not swapped back: the old backend would not start on the new schema.
    assert not node.calls_with("tag", "zeroradius-backend:latest")
    assert not node.calls_with("compose", "--no-build")


def test_failed_rollback_start_is_reported_as_failed(tmp_path):
    node = Node(tmp_path, fail_on_new=["heartbeat"], rollback_up_fails=True)
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _result(proc).startswith("RESULT: failed: ")


# ---------------------------------------------- module containers (#313) ---

CORE_SERVICES = ["backend", "backup", "db", "frontend", "radius", "syslog"]
NETDEVOPS_SERVICES = ["ansible", *CORE_SERVICES, "oxidized"]


def _ups(node: Node) -> list[list[str]]:
    return node.calls_with("compose", "up")


def test_a_disabled_module_does_not_fail_a_good_deploy(tmp_path):
    node = Node(tmp_path, services=NETDEVOPS_SERVICES, module_disabled=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    waited, rest = _ups(node)
    assert waited == ["compose", "up", "-d", "--wait", *CORE_SERVICES]
    # The module containers still start on the new release.
    assert rest == ["compose", "up", "-d"]


def test_a_disabled_module_does_not_turn_a_rollback_into_a_failure(tmp_path):
    node = Node(tmp_path, services=NETDEVOPS_SERVICES, module_disabled=True,
                fail_on_new=["heartbeat"])

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert _result(proc).startswith("RESULT: rolled_back to v1.0.0: health check failed")
    assert _ups(node)[-2:] == [
        ["compose", "up", "-d", "--no-build", "--wait", *CORE_SERVICES],
        ["compose", "up", "-d", "--no-build"],
    ]
    assert node.head == node.old_commit


def test_a_core_service_that_does_not_start_still_rolls_back(tmp_path):
    node = Node(tmp_path, services=NETDEVOPS_SERVICES, core_up_fails=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert _result(proc) == (
        "RESULT: rolled_back to v1.0.0: start failed: docker compose up returned an error"
    )
    assert node.head == node.old_commit


@pytest.mark.parametrize("cfg", [{"services": CORE_SERVICES}, {"services_fails": True}])
def test_without_module_services_the_whole_stack_is_waited_for(tmp_path, cfg):
    node = Node(tmp_path, **cfg)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _ups(node) == [["compose", "up", "-d", "--wait"]]
    assert ("could not list the compose services" in proc.stdout) == ("services_fails" in cfg)


# ------------------------------------------- automation runner image (#315) ---

RUNNER_TAG = ["tag", "sha256:id-radius-ansible", "zeroradius-ansible:rollback-v1.0.0"]
RUNNER_RESTORE = ["tag", "zeroradius-ansible:rollback-v1.0.0", "zeroradius-ansible:latest"]


def test_the_runner_is_updated_when_its_profile_is_not_active(tmp_path):
    node = Node(tmp_path, services=CORE_SERVICES, runner=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    assert node.calls_with("compose", "build") == [["compose", "build"], ["compose", "build", "ansible"]]
    assert _ups(node) == [
        ["compose", "up", "-d", "--wait"],
        # Never waited for: the backend stops it while its module is disabled.
        ["compose", "up", "-d", "--no-deps", "ansible"],
    ]
    assert node.calls.index(RUNNER_TAG) < node.index("compose", "build")
    assert RUNNER_RESTORE not in node.calls


@pytest.mark.parametrize("services", [CORE_SERVICES, NETDEVOPS_SERVICES])
def test_a_rollback_restores_the_runner_image(tmp_path, services):
    node = Node(tmp_path, services=services, runner=True, module_disabled=True,
                fail_on_new=["heartbeat"])

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert _result(proc).startswith("RESULT: rolled_back to v1.0.0: health check failed")
    assert RUNNER_TAG in node.calls
    last = _ups(node)[-1]
    assert node.calls.index(RUNNER_RESTORE) < node.calls.index(last)
    assert last == (
        ["compose", "up", "-d", "--no-build", "--no-deps", "ansible"]
        if services is CORE_SERVICES else ["compose", "up", "-d", "--no-build"]
    )


def test_a_runner_whose_image_is_gone_keeps_the_latest_one_for_the_rollback(tmp_path):
    # A rebuild moves :latest and the containerd image store then drops the
    # image of a runner that was not recreated.
    node = Node(tmp_path, services=CORE_SERVICES, runner=True, runner_image_gone=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
    assert "WARNING: the image radius-ansible runs no longer exists" in proc.stderr
    assert ["tag", "zeroradius-ansible:latest", "zeroradius-ansible:rollback-v1.0.0"] in node.calls


def test_a_failed_runner_build_leaves_the_running_version(tmp_path):
    node = Node(tmp_path, services=CORE_SERVICES, runner=True, runner_build_fails=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 1
    assert _result(proc) == "RESULT: failed: build failed; v1.0.0 is still running"
    assert not _ups(node)
    assert RUNNER_RESTORE in node.calls
    assert node.head == node.old_commit


def test_a_server_without_the_runner_does_not_get_one(tmp_path):
    node = Node(tmp_path, services=CORE_SERVICES)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not node.calls_with("ansible")
    assert not any("zeroradius-ansible" in " ".join(c) for c in node.calls)


def test_refuses_when_the_containers_cannot_be_listed(tmp_path):
    node = Node(tmp_path, ps_fails=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 2
    assert "cannot list the containers" in proc.stderr
    assert not node.calls_with("tag") and not node.calls_with("compose")
    assert node.head == node.old_commit


def test_failed_build_leaves_the_running_version(tmp_path):
    node = Node(tmp_path, build_fails=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: failed: build failed; v1.0.0 is still running"
    assert node.head == node.old_commit
    assert not node.calls_with("compose", "up")
    # A partial build may have moved :latest: point it back at the running images.
    assert ["tag", "zeroradius-backend:rollback-v1.0.0", "zeroradius-backend:latest"] in node.calls


def test_failed_dump_stops_before_any_change(tmp_path):
    node = Node(tmp_path, migration=True, dump_fails=True)

    proc = node.run("--yes", "v1.1.0")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: failed: database dump failed; v1.0.0 is still running"
    assert node.head == node.old_commit
    assert not node.calls_with("compose")
    assert not node.calls_with("tag")
    assert not node.backups.exists() or not list(node.backups.iterdir())


# --------------------------------------------------------------- refused ---


def test_dry_run_prints_the_plan_and_changes_nothing(tmp_path):
    node = Node(tmp_path, migration=True)

    proc = node.run("--dry-run", "v1.1.0")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "v1.0.0 -> v1.1.0" in proc.stdout
    assert "migration: yes (database at a1)" in proc.stdout
    assert "dry run: nothing was changed" in proc.stdout
    assert node.head == node.old_commit
    assert not node.calls_with("compose")
    assert not node.calls_with("tag")
    assert not any("mariadb-dump" in " ".join(c) for c in node.calls)


@pytest.mark.parametrize(
    "args, message",
    [
        (["v9.9.9"], "tag v9.9.9 not found"),
        (["v1.0.0"], "v1.0.0 is already running"),
        (["1.1.0"], "use a release tag like v1.2.3"),
        ([], "usage:"),
    ],
)
def test_refuses_bad_targets(tmp_path, args, message):
    node = Node(tmp_path)
    proc = node.run("--yes", *args)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert message in proc.stderr
    assert not node.calls_with("compose")


def test_refuses_an_older_release(tmp_path):
    node = Node(tmp_path)
    _git(node.repo, "checkout", "-q", "--detach", "v1.1.0")
    (tmp_path / "state.json").write_text(json.dumps({"deployed": "new", "rev": "a1"}))
    proc = node.run("--yes", "v1.0.0")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "older than the running v1.1.0" in proc.stderr


def test_refuses_on_a_replica(tmp_path):
    node = Node(tmp_path, role="replica")
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 2
    assert "replica" in proc.stderr
    assert not node.calls_with("compose")


def test_refuses_a_dirty_worktree(tmp_path):
    node = Node(tmp_path)
    (node.repo / "backend" / "app" / "main.py").write_text("edited\n")
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 2
    assert "uncommitted changes" in proc.stderr
    assert not node.calls_with("compose")


def test_refuses_while_another_deploy_runs(tmp_path):
    node = Node(tmp_path)
    (node.repo / ".deploy.lock").mkdir()
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 2
    assert "another deploy is running" in proc.stderr
    assert (node.repo / ".deploy.lock").exists()


def test_asks_for_confirmation_without_yes(tmp_path):
    node = Node(tmp_path)
    proc = node.run("v1.1.0", stdin="n\n")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "Deploy v1.1.0" in proc.stdout
    assert node.head == node.old_commit
    assert not node.calls_with("compose")

    proc = node.run("v1.1.0", stdin="y\n")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_lock_is_released_after_a_run(tmp_path):
    node = Node(tmp_path, build_fails=True)
    node.run("--yes", "v1.1.0")
    assert not (node.repo / ".deploy.lock").exists()


def test_script_is_executable_and_passes_bash_syntax_check():
    assert os.access(SCRIPT, os.X_OK)
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


# -------------------------------------------- verifier findings (#250) ---


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_interrupt_during_the_build_rolls_back(tmp_path, sig):
    import signal
    import time

    node = Node(tmp_path, build_sleep=20)
    env = {
        "PATH": f"{node.bin}:/usr/bin:/bin", "HOME": str(tmp_path),
        "DEPLOY_ROOT": str(node.repo), "DEPLOY_COMPOSE": "docker compose",
        "DEPLOY_BACKUP_DIR": str(node.backups), "DEPLOY_HEALTH_TIMEOUT": "2",
        "DEPLOY_POLL_INTERVAL": "0", "DEPLOY_HEARTBEAT_MARGIN": "0",
    }
    proc = subprocess.Popen(
        ["bash", str(SCRIPT), "--yes", "v1.1.0"], env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.time() + 20
    while not node.calls_with("compose", "build"):
        assert time.time() < deadline, "build never started"
        time.sleep(0.1)
    started = time.time()
    proc.send_signal(getattr(signal, sig))
    out, err = proc.communicate(timeout=30)

    assert time.time() - started < 15, "the script waited for the build to finish"
    assert proc.returncode == 3, out + err
    assert _result(subprocess.CompletedProcess([], 3, out, err)) == (
        f"RESULT: rolled_back to v1.0.0: interrupted ({sig})"
    )
    assert node.head == node.old_commit
    assert ["tag", "zeroradius-backend:rollback-v1.0.0", "zeroradius-backend:latest"] in node.calls
    assert not (node.repo / ".deploy.lock").exists()


def test_refuses_a_gate_shorter_than_the_heartbeat_interval(tmp_path):
    node = Node(tmp_path)
    (node.repo / ".env").write_text("NODE_NAME=site-a\nHEARTBEAT_INTERVAL=600\n")
    proc = node.run("--yes", "v1.1.0", DEPLOY_HEARTBEAT_MARGIN="60", DEPLOY_HEALTH_TIMEOUT="300")
    assert proc.returncode == 2
    assert "DEPLOY_HEALTH_TIMEOUT (300 s) must be at least HEARTBEAT_INTERVAL + 60 s (660 s)" in proc.stderr
    assert not node.calls_with("compose")


@pytest.mark.parametrize("line", ["NODE_ROLE='primary'", 'NODE_ROLE="primary"', "NODE_ROLE=primary\r"])
def test_quoted_or_crlf_role_is_read_as_primary(tmp_path, line):
    node = Node(tmp_path)
    (node.repo / ".env").write_text(f"{line}\nNODE_NAME=site-a\nHEARTBEAT_INTERVAL=1\n")
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_role_from_the_environment_wins_like_start_sh(tmp_path):
    node = Node(tmp_path)
    proc = node.run("--yes", "v1.1.0", NODE_ROLE="replica")
    assert proc.returncode == 2
    assert "replica" in proc.stderr


def test_running_release_without_version_in_health_is_read_from_its_files(tmp_path):
    # Releases before #250 return no version in /health; before the deploy
    # the bind-mounted main.py is the running code.
    node = Node(tmp_path, old_health_without_version=True)
    proc = node.run("--yes", "v1.1.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _result(proc) == "RESULT: deployed v1.1.0 (was v1.0.0)"
