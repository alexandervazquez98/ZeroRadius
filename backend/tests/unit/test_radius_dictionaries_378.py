"""Dictionaries of a RADIUS node (#378): radius/dictionaries.pl.

The script runs with a fake `freeradius` (it rejects a set that contains the
word BROKEN) and a fake DBI module that reads the rows from a directory.
"""

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
RADIUS = REPO_ROOT / "radius"
SCRIPT = RADIUS / "dictionaries.pl"

pytestmark = pytest.mark.skipif(shutil.which("perl") is None, reason="perl not installed")

FAKE_FREERADIUS = """#!/bin/sh
echo run >> "$FAKE_DIR/checks"
for f in $(sed -n 's/^\\$INCLUDE \\(.*\\/zr-state\\/.*\\)$/\\1/p' "$DICT_INCLUDE_FILE"); do
    if grep -q BROKEN "$f"; then echo "Errors reading dictionary: $f"; exit 1; fi
done
exit 0
"""

# Rows: files in $FAKE_DIR/rows; the suffix .deleted is a row without content.
FAKE_DBI = r"""package DBI;
use strict;
sub connect { return -e "$ENV{FAKE_DIR}/db_down" ? undef : bless {}, 'FakeDb' }
package FakeDb;
sub do { 1 }
sub disconnect { 1 }
sub selectrow_array {
    my ($self, $sql, $attr, $name) = @_;
    open my $fh, '<', "$ENV{FAKE_DIR}/replicas" or return 0;
    return scalar grep { chomp; $_ lt $name } <$fh>;
}
sub err { return -e "$ENV{FAKE_DIR}/no_table" ? 1146 : 0 }
sub selectall_arrayref {
    return undef if -e "$ENV{FAKE_DIR}/no_table";
    my @rows;
    push @rows, [ '.hidden', "x\n" ] if -e "$ENV{FAKE_DIR}/hidden_row";
    for my $path (glob "$ENV{FAKE_DIR}/rows/*") {
        my ($name) = $path =~ m{([^/]+)$};
        if ($name =~ s/\.deleted$//) { push @rows, [ $name, undef ]; next }
        open my $fh, '<:raw', $path or next;
        local $/;
        push @rows, [ $name, scalar <$fh> ];
    }
    return \@rows;
}
1;
"""


class Node:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.release, self.state = tmp / "release", tmp / "zr-state"
        self.rows, self.include = tmp / "fake" / "rows", tmp / "dictionary"
        self.rows.mkdir(parents=True)
        self.release.mkdir()
        (tmp / "bin").mkdir()
        (tmp / "bin" / "freeradius").write_text(FAKE_FREERADIUS)
        (tmp / "bin" / "freeradius").chmod(0o755)
        (tmp / "lib").mkdir()
        (tmp / "lib" / "DBI.pm").write_text(FAKE_DBI)
        self.include.write_text("$INCLUDE /usr/share/freeradius/dictionary\n")
        self.env = {
            "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
            "PERL5LIB": str(tmp / "lib"),
            "FAKE_DIR": str(tmp / "fake"),
            "DICT_RELEASE_DIR": str(self.release),
            "DICT_STATE_DIR": str(self.state),
            "DICT_INCLUDE_FILE": str(self.include),
            "DICT_SYNC_INTERVAL": "1",
            "NODE_NAME": "node-1",
        }

    def start(self) -> str:
        result = subprocess.run(
            ["perl", str(SCRIPT), "start"], env=self.env, capture_output=True, text=True, timeout=30
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    def used(self) -> dict[str, str]:
        """Name -> content of what FreeRADIUS includes."""
        paths = [
            Path(line.split()[1])
            for line in self.include.read_text().splitlines()
            if str(self.state) in line
        ]
        return {p.name: p.read_text() for p in paths}

    def report(self) -> str:
        return (self.state / "report").read_text().strip().split(":")[1]

    def fingerprint(self) -> str:
        return (self.state / "report").read_text().split(":")[0]

    def checks(self) -> int:
        return len((self.tmp / "fake" / "checks").read_text().split())


@pytest.fixture
def node(tmp_path):
    n = Node(tmp_path)
    (n.release / "dictionary.cisco").write_text("cisco\n")
    (n.release / ".gitkeep").write_text("")
    return n


@pytest.fixture
def watching(node):
    """Runs `watch` with a `sleep` process standing for FreeRADIUS."""
    started = []

    def run(**env):
        server = subprocess.Popen(["sleep", "60"])
        watcher = subprocess.Popen(
            ["perl", str(SCRIPT), "watch"],
            env={**node.env, "DICT_SERVER_PID": str(server.pid), **env},
            stdout=subprocess.PIPE, text=True,
        )
        started.extend([server, watcher])
        return server, watcher

    yield run
    for p in started:
        if p.poll() is None:
            p.kill()
        p.wait()


def until(condition, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


# ------------------------------------------------------------------ start ---


def test_rows_win_over_the_files_of_the_release(node):
    (node.release / "dictionary.old").write_text("old\n")
    (node.rows / "dictionary.cisco").write_text("edited\n")
    (node.rows / "dictionary.old.deleted").write_text("")
    (node.rows / "dictionary.epmp").write_text("epmp\n")
    node.start()
    assert node.used() == {"dictionary.cisco": "edited\n", "dictionary.epmp": "epmp\n"}
    assert node.report() == "ok"
    assert node.include.read_text().startswith("$INCLUDE /usr/share/freeradius/dictionary\n")


def test_starting_again_does_not_repeat_the_includes(node):
    node.start()
    first = node.include.read_text()
    node.start()
    assert node.include.read_text() == first


def test_a_database_without_the_table_uses_the_files_of_the_release(node):
    (node.tmp / "fake" / "no_table").write_text("")
    node.start()
    assert node.used() == {"dictionary.cisco": "cisco\n"}
    assert node.report() == "ok"


def test_without_the_database_the_node_keeps_the_last_set(node):
    (node.rows / "dictionary.epmp").write_text("epmp\n")
    node.start()
    (node.tmp / "fake" / "db_down").write_text("")
    node.start()
    assert "dictionary.epmp" in node.used()
    assert node.report() == "ok"


def test_a_set_that_does_not_load_keeps_the_last_one_that_worked(node):
    (node.rows / "dictionary.epmp").write_text("epmp\n")
    node.start()
    (node.rows / "dictionary.epmp").write_text("BROKEN\n")
    out = node.start()
    assert node.used()["dictionary.epmp"] == "epmp\n"
    assert node.report() == "kept"
    assert "Errors reading dictionary" in out


def test_a_first_start_with_a_broken_row_uses_the_release(node):
    (node.rows / "dictionary.epmp").write_text("BROKEN\n")
    node.start()
    assert node.used() == {"dictionary.cisco": "cisco\n"}
    assert node.report() == "kept"


def test_when_nothing_loads_the_last_good_set_is_not_replaced(node):
    node.start()
    (node.release / "dictionary.cisco").write_text("BROKEN\n")
    (node.tmp / "bin" / "freeradius").write_text("#!/bin/sh\nexit 1\n")
    node.start()
    assert node.report() == "failed"
    assert (node.state / "active" / "dictionary.cisco").read_text() == "cisco\n"


def test_two_nodes_with_the_same_set_report_the_same_fingerprint(node, tmp_path):
    (node.rows / "dictionary.epmp").write_text("epmp\n")
    node.start()
    (tmp_path / "other").mkdir()
    other = Node(tmp_path / "other")
    (other.release / "dictionary.cisco").write_text("cisco\n")
    (other.release / "dictionary.epmp").write_text("epmp\n")
    other.start()
    assert other.fingerprint() == node.fingerprint()


def test_a_name_cannot_leave_the_include_line(node):
    (node.rows / "my dict").write_text("x\n")
    node.start()
    assert "my_dict" in node.used()


def test_a_hidden_name_is_included_and_does_not_look_like_a_change(node):
    # A row named .hidden; the fake module adds it because glob skips it.
    (node.tmp / "fake" / "hidden_row").write_text("")
    node.start()
    assert node.used()["_hidden"] == "x\n"
    before = node.fingerprint()
    node.start()
    assert node.fingerprint() == before


def test_a_removed_name_does_not_remove_another_that_reads_the_same(node):
    (node.rows / "a 1").write_text("x\n")
    (node.rows / "a_1.deleted").write_text("")
    node.start()
    assert node.used()["a_1"] == "x\n"


def test_the_last_resort_leaves_out_the_copies_of_uploaded_files(node):
    for directory in (node.rows, node.release):
        (directory / "dictionary.epmp").write_text("BROKEN\n")
    node.start()
    assert node.used() == {"dictionary.cisco": "cisco\n"}
    assert node.report() == "kept"


def test_a_missing_database_driver_leaves_the_files_of_the_release(node):
    (node.tmp / "lib" / "DBI.pm").write_text("package DBI; sub connect { die 'no driver' } 1;")
    node.start()
    assert node.used() == {"dictionary.cisco": "cisco\n"}


# ------------------------------------------------------------------ watch ---


def test_a_change_restarts_freeradius(node, watching):
    node.start()
    server, watcher = watching()
    (node.rows / "dictionary.epmp").write_text("epmp\n")
    assert server.wait(timeout=10) == -signal.SIGTERM
    assert watcher.wait(timeout=5) == 0
    node.start()
    assert "dictionary.epmp" in node.used()


def test_no_change_restarts_nothing(node, watching):
    node.start()
    checks = node.checks()
    server, _ = watching()
    time.sleep(2.5)
    assert server.poll() is None
    assert node.checks() == checks


def test_a_change_that_does_not_load_restarts_nothing_until_it_is_undone(node, watching):
    node.start()
    server, _ = watching()
    (node.rows / "dictionary.epmp").write_text("BROKEN\n")
    assert until(lambda: node.report() == "kept")
    checks = node.checks()
    time.sleep(2.5)
    assert server.poll() is None
    assert node.checks() == checks  # not checked again on every round
    assert node.used() == {"dictionary.cisco": "cisco\n"}
    (node.rows / "dictionary.epmp").unlink()
    assert until(lambda: node.report() == "ok")
    assert server.poll() is None


@pytest.mark.parametrize("name,turn", [("node-b", 40), ("node-c", 80), ("node-d", 120)])
def test_the_replicas_take_turns(node, watching, name, turn):
    (node.tmp / "fake" / "replicas").write_text("node-b\nnode-c\nnode-d\n")
    node.start()
    server, watcher = watching(NODE_ROLE="replica", DICT_REPLICA_DELAY="40", NODE_NAME=name)
    (node.rows / "dictionary.epmp").write_text("epmp\n")
    assert watcher.stdout.readline() == f"dictionaries: they changed, applying in {turn} s\n"
    time.sleep(1.5)
    assert server.poll() is None


def test_a_replica_without_delay_applies_it_at_once(node, watching):
    node.start()
    server, _ = watching(NODE_ROLE="replica", DICT_REPLICA_DELAY="0")
    (node.rows / "dictionary.epmp").write_text("epmp\n")
    assert server.wait(timeout=10) == -signal.SIGTERM


def test_a_database_that_is_down_restarts_nothing(node, watching):
    (node.rows / "dictionary.epmp").write_text("epmp\n")
    node.start()
    (node.tmp / "fake" / "db_down").write_text("")
    server, _ = watching()
    time.sleep(2.5)
    assert server.poll() is None
    assert node.report() == "ok"


# ----------------------------------------------------------------- wiring ---


def test_the_entrypoint_prepares_the_dictionaries_before_freeradius():
    text = (RADIUS / "docker-entrypoint.sh").read_text()
    start = text.index("dictionaries.pl start")
    assert start < text.index("dictionaries.pl watch") < text.rindex("exec ")
    assert "COPY dictionaries.pl /usr/local/lib/zr/dictionaries.pl" in (RADIUS / "Dockerfile").read_text()


def test_the_heartbeat_stores_the_report():
    site = (RADIUS / "sites" / "heartbeat").read_text()
    assert "SET dictionary_report" in site
    assert "/^([0-9a-f]{16}:(ok|kept|failed))$/" in site
