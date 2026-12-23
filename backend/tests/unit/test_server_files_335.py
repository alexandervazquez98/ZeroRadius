"""Encrypted copy of the server files (#335): the job and the recovery command.

The cryptography runs for real only against OpenSSL 3 (skipped elsewhere); the
other tests replace openssl with a pass-through.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import server_files
from tests.unit.test_backup_job_157 import DAY, NOON, Node, node  # noqa: F401
from tests.unit.test_node_heartbeat_radius_158 import COMPOSE
from tests.unit.test_ha_replica_deployment_154 import _services

RESTORE = Path(__file__).resolve().parents[3] / "scripts" / "backup" / "restore-files.sh"

FAKE_MARIADB = """#!/bin/sh
case "$*" in
    *server_file_keys*)
        [ -f "$FAKE_DIR/key_error" ] && { cat "$FAKE_DIR/key_error" >&2; exit 1; }
        cat "$FAKE_DIR/key" 2>/dev/null; exit 0 ;;
    *"SELECT COUNT"*) cat "$FAKE_DIR/copies" 2>/dev/null || echo 1; exit 0 ;;
    *read_only*) cat "$FAKE_DIR/read_only" 2>/dev/null || echo 0; exit 0 ;;
    *"SHOW MASTER STATUS"*) cat "$FAKE_DIR/master_status"; exit 0 ;;
    *"SHOW BINARY LOGS"*) cat "$FAKE_DIR/binary_logs"; exit 0 ;;
    *" -e "*) exit 0 ;;
esac
[ -f "$FAKE_DIR/store_error" ] && { cat >/dev/null; cat "$FAKE_DIR/store_error" >&2; exit 1; }
echo x >> "$FAKE_DIR/stored"
cat > "$FAKE_DIR/sql"
"""

FAKE_OPENSSL = """#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = -out ] && out="$2"; shift; done
cat > "$out"
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


@pytest.fixture
def files(node: Node) -> Node:  # noqa: F811
    root = node.root / "files"
    (root / "server" / "certs").mkdir(parents=True)
    (root / "server" / ".env").write_text("ZR_VAULT_KEY=vault-secret\n")
    (root / "server" / "certs" / "server.key").write_text("tls-key")
    repo = root / "oxidized" / "repo" / "configs.git"
    (repo / "refs" / "heads").mkdir(parents=True)
    (repo / "refs" / "heads" / "master").write_text("abc\n")
    (repo / "objects").mkdir()
    (repo / "HEAD").write_text("ref: refs/heads/master\n")
    (root / "radius-certs").mkdir()
    (root / "radius-certs" / "ca.pem").write_text("ca")
    _exe(node.bin / "mariadb", FAKE_MARIADB)
    _exe(node.bin / "openssl", FAKE_OPENSSL)
    (node.fake / "key").write_text("3\tQUJD\n")
    node.files_root = root
    return node


def _run(n: Node, *args: str, now: int = NOON, **env: str):
    return n.run(
        *(args or ("files",)), now=now, ZR_FILES_ROOT=str(n.files_root),
        ZR_FILES_RETRY_SECONDS="0", MYSQL_DATABASE="radius", **env,
    )


def _stored(n: Node) -> int:
    path = n.fake / "stored"
    return len(path.read_text().splitlines()) if path.exists() else 0


def _names(n: Node) -> list[str]:
    sql = (n.fake / "sql").read_text()
    data = b"".join(base64.b64decode(p) for p in re.findall(r"FROM_BASE64\('([^']*)'\)", sql))
    out = subprocess.run(["tar", "-t", "-f", "-"], input=data, capture_output=True, check=True)
    return [line.rstrip("/") for line in out.stdout.decode().splitlines()]


# --- job -----------------------------------------------------------------------


def test_the_copy_holds_what_the_database_backup_does_not(files: Node):
    result = _run(files)
    assert result.returncode == 0, result.stderr
    names = _names(files)
    for name in ("server/.env", "server/certs/server.key", "radius-certs/ca.pem",
                 "oxidized/repo/configs.git/HEAD"):
        assert name in names
    sql = (files.fake / "sql").read_text()
    # One transaction, and the oldest copies leave with it.
    assert sql.startswith("START TRANSACTION;") and sql.rstrip().endswith("COMMIT;")
    assert "LIMIT 7" in sql
    assert files.state_json("files")["ok"] is True


def test_git_references_are_read_before_the_objects(files: Node):
    assert _run(files).returncode == 0
    names = _names(files)
    repo = "oxidized/repo/configs.git"
    assert names.index(f"{repo}/refs/heads/master") < names.index(f"{repo}/objects")


def test_an_unchanged_copy_is_not_stored_again(files: Node):
    assert _run(files).returncode == 0
    assert _run(files, now=NOON + DAY).returncode == 0
    assert _stored(files) == 1
    assert files.state_json("files")["last_success"] == "2026-12-06T12:00:00Z"
    (files.files_root / "server" / ".env").write_text("ZR_VAULT_KEY=other\n")
    assert _run(files, now=NOON + 2 * DAY).returncode == 0
    assert _stored(files) == 2


def test_a_copy_that_a_restore_took_away_is_stored_again(files: Node):
    assert _run(files).returncode == 0
    (files.fake / "copies").write_text("0\n")
    assert _run(files, now=NOON + DAY).returncode == 0
    assert _stored(files) == 2


def test_the_service_copies_once_a_day_and_at_once_with_a_new_key(files: Node):
    def loop(now):
        assert _run(files, "loop", now=now, ZR_LOOP_ONCE="1", BACKUP_TIME="02:30").returncode == 0

    (files.fake / "key").unlink()
    loop(NOON)
    assert _stored(files) == 0
    assert not (files.state / "files.json").exists()
    (files.fake / "key").write_text("3\tQUJD\n")
    loop(NOON + 300)
    assert _stored(files) == 1
    (files.files_root / "server" / ".env").write_text("A=1\n")
    loop(NOON + 600)
    assert _stored(files) == 1
    (files.fake / "key").write_text("4\tQUJD\n")
    loop(NOON + 900)
    assert _stored(files) == 2
    (files.files_root / "server" / ".env").write_text("A=2\n")
    loop(NOON + DAY)
    assert _stored(files) == 3


def test_a_replica_does_not_copy(files: Node):
    (files.fake / "read_only").write_text("1\n")
    # Whatever the container was created with: an old primary that rejoined.
    assert _run(files, "loop", ZR_LOOP_ONCE="1", NODE_ROLE="primary").returncode == 0
    assert _stored(files) == 0
    assert _run(files).returncode == 1


def test_a_promoted_replica_copies_without_recreating_the_container(files: Node):
    assert _run(files, "loop", ZR_LOOP_ONCE="1", NODE_ROLE="replica").returncode == 0
    assert _stored(files) == 1


def test_a_copy_that_cannot_be_split_is_not_stored(files: Node):
    _exe(files.bin / "split", "#!/bin/sh\nexit 1\n")
    assert _run(files).returncode == 1
    assert files.state_json("files")["ok"] is False
    assert "COMMIT" not in (files.fake / "sql").read_text()
    assert not (files.state / "files.sent").exists()
    # Truncated without an error code.
    _exe(files.bin / "split", '#!/bin/sh\nhead -c 10 "$3" > "$4aa"\n')
    assert _run(files).returncode == 1
    assert "COMMIT" not in (files.fake / "sql").read_text()


def test_a_bad_size_limit_does_not_stop_the_database_backup(files: Node):
    assert _run(files, "loop", ZR_LOOP_ONCE="1", SERVER_FILES_MAX_MB="50MB").returncode == 0
    assert files.state_json("full")["ok"] is True
    assert "SERVER_FILES_MAX_MB" in files.state_json("files")["error"]


def test_a_database_outage_does_not_allow_a_second_copy_that_day(files: Node):
    def loop(now):
        assert _run(files, "loop", now=now, ZR_LOOP_ONCE="1", BACKUP_TIME="02:30").returncode == 0

    loop(NOON)
    (files.files_root / "server" / ".env").write_text("B=1\n")
    (files.fake / "key_error").write_text("ERROR 2002: cannot connect\n")
    loop(NOON + 7200)
    (files.fake / "key_error").unlink()
    loop(NOON + 7500)
    assert _stored(files) == 1
    assert files.state_json("files")["ok"] is True


def test_an_oversized_copy_is_reported_and_not_stored(files: Node):
    (files.files_root / "server" / "certs" / "big").write_bytes(b"x" * 1_200_000)
    assert _run(files, SERVER_FILES_MAX_MB="1").returncode == 1
    assert _stored(files) == 0
    state = files.state_json("files")
    assert state["ok"] is False and "SERVER_FILES_MAX_MB" in state["error"]


def test_failures_are_reported_and_keep_the_last_success(files: Node):
    assert _run(files).returncode == 0
    (files.files_root / "server" / ".env").write_text("A=1\n")
    (files.fake / "store_error").write_text("ERROR 1290 (HY000): read-only\n")
    assert _run(files, now=NOON + DAY).returncode == 1
    state = files.state_json("files")
    assert "read-only" in state["error"]
    assert state["last_success"] == "2026-12-05T12:00:00Z"
    (files.files_root / "server" / ".env").unlink()
    assert _run(files, now=NOON + 2 * DAY).returncode == 1
    assert ".env" in files.state_json("files")["error"]


def test_a_failed_copy_does_not_touch_the_database_backup_state(files: Node):
    (files.fake / "store_error").write_text("ERROR 1290\n")
    assert _run(files, "loop", ZR_LOOP_ONCE="1").returncode == 0
    assert files.state_json("files")["ok"] is False
    assert files.state_json("full")["ok"] is True
    assert files.state_json("binlogs")["ok"] is True


def test_without_the_tables_the_service_stays_quiet(files: Node):
    (files.fake / "key_error").write_text("ERROR 1146: Table 'x' doesn't exist\n")
    result = _run(files, "loop", ZR_LOOP_ONCE="1")
    assert result.returncode == 0
    assert not (files.state / "files.json").exists()


def test_no_content_in_clear_in_the_output(files: Node):
    result = _run(files)
    assert "vault-secret" not in result.stdout + result.stderr


def test_compose_mounts_the_sources_read_only():
    volumes = _services(COMPOSE)["backup"]["volumes"]
    for v in ("./:/zr-files/server:ro", "oxidized_data:/zr-files/oxidized:ro",
              "radius_certs:/zr-files/radius-certs:ro"):
        assert v in volumes


# --- recovery key --------------------------------------------------------------


def test_the_recovery_key_is_random_and_only_the_public_half_is_kept():
    key, certificate, fingerprint = server_files.generate_key()
    assert re.fullmatch(r"ZRK1(-[0-9a-f]{8}){8}", key)
    assert re.fullmatch(r"[0-9a-f]{8}", fingerprint)
    raw = bytes.fromhex(key[5:].replace("-", ""))
    assert raw not in base64.b64decode(certificate)
    assert server_files.generate_key()[0] != key


def _openssl3() -> bool:
    out = subprocess.run(["openssl", "version"], capture_output=True, text=True).stdout
    return out.startswith("OpenSSL 3")


@pytest.mark.skipif(not _openssl3(), reason="needs OpenSSL 3")
def test_only_the_recovery_key_opens_what_the_certificate_encrypts(tmp_path):
    def der(key: str) -> bytes:
        return bytes.fromhex(
            "30310201010420" + key[5:].replace("-", "") + "a00a06082a8648ce3d030107"
        )

    key, certificate, _ = server_files.generate_key()
    other = server_files.generate_key()[0]
    (tmp_path / "c.der").write_bytes(base64.b64decode(certificate))
    run = lambda *a, **k: subprocess.run(["openssl", *a], cwd=tmp_path, capture_output=True, **k)  # noqa: E731
    assert run("x509", "-inform", "DER", "-in", "c.der", "-out", "c.pem").returncode == 0
    assert run("cms", "-encrypt", "-binary", "-stream", "-aes-256-gcm", "-outform", "DER",
               "-out", "enc", "c.pem", input=b"secret content").returncode == 0
    assert b"secret content" not in (tmp_path / "enc").read_bytes()
    results = []
    for value in (key, other):
        (tmp_path / "k.der").write_bytes(der(value))
        assert run("ec", "-inform", "DER", "-in", "k.der", "-out", "k.pem").returncode == 0
        results.append(run("cms", "-decrypt", "-binary", "-inform", "DER", "-in", "enc", "-inkey", "k.pem"))
    assert results[0].returncode == 0 and results[0].stdout == b"secret content"
    assert results[1].returncode != 0


# --- recovery command ----------------------------------------------------------

FAKE_DOCKER = r"""#!/bin/bash
echo "docker $*" >> "$FAKE_DIR/docker_calls"
case "$*" in
    *information_schema*) cat "$FAKE_DIR/schema" ;;
    *"c.sha256, k.fingerprint"*) printf '5\t%s\tabcd1234\t2026-12-05T12:00Z\tnode-1\n' "$(cat "$FAKE_DIR/sha")" ;;
    *TO_BASE64*) base64 < "$FAKE_DIR/copy" ;;
    *"cms -decrypt"*)
        read -r key; echo "$key" > "$FAKE_DIR/key_read"
        [ -f "$FAKE_DIR/wrong_key" ] && exit 4
        for a in "$@"; do case "$a" in *:/out) cp -R "$FAKE_DIR/content/." "${a%:/out}/" ;; esac; done ;;
    *ZR_STAMP=*)
        for a in "$@"; do
            case "$a" in
                *:/out:ro) out="${a%:/out:ro}" ;;
                *:/zr) zr="${a%:/zr}" ;;
            esac
            script="$a"
        done
        script="${script//\/tmp\//$FAKE_DIR/}"
        script="${script//\/zr\//$zr/}"; script="${script//\/out\//$out/}"
        script="${script//\/vol-/$FAKE_DIR/}"
        ZR_STAMP=now bash -c "$script" ;;
    *"index .Config.Labels"*) echo zeroradius ;;
esac
"""

KEY = "ZRK1-" + "-".join(["0011aAff"] * 8)


@pytest.fixture
def recovery(tmp_path):
    import hashlib

    fake, bin_, root = tmp_path / "fake", tmp_path / "bin", tmp_path / "root"
    for d in (fake, bin_, root, fake / "oxidized", fake / "radius-certs"):
        d.mkdir()
    content = fake / "content" / "server"
    (content / "certs").mkdir(parents=True)
    (content / "certs" / "server.key").write_text("tls-key")
    (content / "docker-compose.override.yml").write_text("services: {}\n")
    (content / ".env").write_text(
        "NODE_ROLE=primary\nNODE_NAME=node-1\nZR_VAULT_KEY=vault\nEMPTY_HERE=v\n"
        "SECRET_KEY=one\nBACKUP_TIME=10:00\n"
    )
    repo = fake / "content" / "oxidized" / "repo" / "configs.git" / "refs" / "heads"
    repo.mkdir(parents=True)
    (repo / "master").write_text("abc")
    (fake / "copy").write_bytes(b"ENCRYPTED")
    (fake / "sha").write_text(hashlib.sha256(b"ENCRYPTED").hexdigest())
    (fake / "schema").write_text("radius\n")
    _exe(bin_ / "docker", FAKE_DOCKER)

    def run(*args, key=KEY):
        return subprocess.run(
            ["bash", str(RESTORE), "--out", str(tmp_path / "out"), *args],
            input=key + "\n", capture_output=True, text=True, timeout=30,
            env={"PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_DIR": str(fake), "ZR_ROOT": str(root)},
        )

    run.root, run.fake, run.out = root, fake, tmp_path / "out"
    return run


def test_the_key_never_reaches_a_command_line_or_the_output(recovery):
    result = recovery()
    assert result.returncode == 0, result.stderr
    assert (recovery.fake / "key_read").read_text().strip() == "0011aaff" * 8
    assert "0011aaff" not in (recovery.fake / "docker_calls").read_text().lower()
    assert "0011aaff" not in (result.stdout + result.stderr).lower()
    assert (recovery.out / "server" / ".env").exists()
    # Without --apply nothing is put in place.
    assert list(recovery.root.iterdir()) == []


def test_a_wrong_key_or_a_damaged_copy_is_refused(recovery):
    assert "not a recovery key" in recovery(key="hello").stderr
    (recovery.fake / "wrong_key").touch()
    result = recovery()
    assert result.returncode == 1 and "abcd1234" in result.stderr
    assert not recovery.out.exists()
    (recovery.fake / "sha").write_text("0" * 64)
    assert "damaged" in recovery().stderr


def test_a_database_without_copies_says_so(recovery):
    (recovery.fake / "schema").write_text("")
    assert "no copies" in recovery().stderr


gnu_cp = pytest.mark.skipif(
    b"GNU" not in subprocess.run(["cp", "--version"], capture_output=True).stdout
    or not shutil.which("bash"),
    reason="the script runs in the database image (GNU tools)",
)


@gnu_cp
def test_apply_on_a_promoted_replica_adds_only_what_it_lacks(recovery):
    env = recovery.root / ".env"
    env.write_text("NODE_ROLE=primary\nNODE_NAME=node-2\nSECRET_KEY=two\nEMPTY_HERE=\n")
    result = recovery("--apply")
    assert result.returncode == 0, result.stderr
    lines = env.read_text().splitlines()
    assert "NODE_NAME=node-2" in lines and "SECRET_KEY=two" in lines
    assert "ZR_VAULT_KEY=vault" in lines and "EMPTY_HERE=v" in lines
    assert "EMPTY_HERE=" not in lines
    assert not any(line.startswith("BACKUP_TIME") for line in lines)
    assert "different here, not changed: SECRET_KEY" in result.stdout
    assert "vault" not in result.stdout.lower().replace("zr_vault_key", "")
    assert (recovery.root / ".env.bak-now").read_text().startswith("NODE_ROLE=primary\nNODE_NAME=node-2")
    assert (recovery.root / "certs" / "server.key").read_text() == "tls-key"
    assert not (recovery.root / "docker-compose.override.yml").exists()
    assert (recovery.fake / "oxidized" / "repo" / "configs.git" / "refs" / "heads" / "master").exists()


@gnu_cp
@pytest.mark.parametrize("line", [
    "export SECRET_KEY=two", "SECRET_KEY = two", "  SECRET_KEY=two", 'SECRET_KEY="two"\r',
])
def test_apply_sees_a_setting_however_it_is_written(recovery, line):
    env = recovery.root / ".env"
    env.write_text(line + "\n")
    result = recovery("--apply")
    assert result.returncode == 0, result.stderr
    assert "SECRET_KEY=one" not in env.read_text()
    assert "not changed: SECRET_KEY" in result.stdout


@gnu_cp
@pytest.mark.parametrize("line", ['SECRET_KEY=""', "SECRET_KEY=   # set me", "SECRET_KEY=''", "SECRET_KEY=\r"])
def test_apply_fills_an_empty_setting(recovery, line):
    env = recovery.root / ".env"
    env.write_text(f"A=1\n{line}")  # no final newline
    assert recovery("--apply").returncode == 0
    text = env.read_text()
    assert text.count("SECRET_KEY") == 1 and "\nSECRET_KEY=one\n" in text and text.startswith("A=1\n")


@gnu_cp
@pytest.mark.parametrize("line", ['K="v"  ', 'K="v" # note', "K='v'\t", "K=v # note"])
def test_apply_recovers_a_quoted_value_with_a_comment(recovery, line):
    (recovery.fake / "content" / "server" / ".env").write_text(line + "\n")
    env = recovery.root / ".env"
    env.write_text("A=1\n")
    assert "settings added: K" in recovery("--apply").stdout
    assert line in env.read_text()


@gnu_cp
def test_apply_leaves_node_settings_and_long_values_to_the_operator(recovery):
    source = recovery.fake / "content" / "server" / ".env"
    source.write_text('METRICS_BIND_ADDRESS=192.0.2.1\nLONG="a\nb"\nQUOTED="x y"\n')
    env = recovery.root / ".env"
    env.write_text("A=1\n")
    out = recovery("--apply").stdout
    assert "METRICS_BIND_ADDRESS" not in env.read_text() and "LONG" not in env.read_text()
    assert 'QUOTED="x y"' in env.read_text()
    assert "add them by hand: LONG" in out


@gnu_cp
def test_apply_never_replaces_an_existing_file_and_can_run_again(recovery):
    (recovery.root / ".env").write_text("NODE_NAME=node-2\n")
    (recovery.root / "certs").mkdir()
    (recovery.root / "certs" / "server.key").write_text("mine")
    assert "certs/server.key: different here" in recovery("--apply").stdout
    before = (recovery.root / ".env").read_text()
    shutil.rmtree(recovery.out)
    result = recovery("--apply")
    assert "settings added: none" in result.stdout
    assert "this node has one" in result.stdout
    assert (recovery.root / ".env").read_text() == before
    assert (recovery.root / "certs" / "server.key").read_text() == "mine"


@gnu_cp
def test_apply_on_a_new_server_puts_everything_in_place(recovery):
    result = recovery("--apply")
    assert result.returncode == 0, result.stderr
    assert "NODE_NAME=node-1" in (recovery.root / ".env").read_text()
    assert (recovery.root / "docker-compose.override.yml").exists()
