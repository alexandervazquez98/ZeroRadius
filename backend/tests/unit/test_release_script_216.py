"""Release automation script (#216): scripts/release/release.py.

The script runs in the Release workflows; these tests drive it through its
command line against a throwaway copy of the four files it reads and writes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "release" / "release.py"

CHANGELOG = """# Changelog

Intro text.

---

## [Unreleased]

### Fixed

- Something was fixed (#1).

---

## [v1.11.0] - 2026-12-17

Previous release summary.

### Security

- Older entry.

---

## [v1.10.4] - 2026-12-11

- Even older.
"""

EMPTY_UNRELEASED = CHANGELOG.replace(
    "### Fixed\n\n- Something was fixed (#1).\n\n", ""
)


def _make_repo(
    tmp_path: Path,
    changelog: str = CHANGELOG,
    backend_version: str = "1.11.0",
    radius_version: str = "1.11.0",
) -> Path:
    (tmp_path / "frontend").mkdir()
    (tmp_path / "radius").mkdir()
    (tmp_path / "radius" / "VERSION").write_text(f"{radius_version}\n")
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "CHANGELOG.md").write_text(changelog)
    (tmp_path / "frontend" / "package.json").write_text(
        json.dumps({"name": "x", "private": True, "version": "1.11.0", "type": "module"}, indent=4) + "\n"
    )
    (tmp_path / "backend" / "app" / "main.py").write_text(
        f'app = FastAPI(\n    title="FreeRADIUS Manager",\n    version="{backend_version}",\n)\n'
    )
    (tmp_path / "README.md").write_text(
        "# ZeroRadius\n\n![ZeroRadius Version](https://img.shields.io/badge/version-1.11.0-blue)\n"
    )
    return tmp_path


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(repo), *args],
        capture_output=True,
        text=True,
    )


def _snapshot(repo: Path) -> dict[str, str]:
    files = ["CHANGELOG.md", "frontend/package.json", "backend/app/main.py", "README.md", "radius/VERSION"]
    return {f: (repo / f).read_text() for f in files}


def test_script_is_executable():
    assert os.access(SCRIPT, os.X_OK), "scripts/release/release.py is not executable"


def test_current_prints_the_version(tmp_path):
    result = _run(_make_repo(tmp_path), "current")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1.11.0"


def test_prepare_minor_moves_unreleased_and_bumps_every_file(tmp_path):
    repo = _make_repo(tmp_path)

    result = _run(repo, "prepare", "minor", "--date", "2026-12-20")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1.12.0"
    changelog = (repo / "CHANGELOG.md").read_text()
    assert (
        "## [Unreleased]\n\n---\n\n## [v1.12.0] - 2026-12-20\n\n"
        "### Fixed\n\n- Something was fixed (#1).\n\n---\n\n## [v1.11.0] - 2026-12-17\n"
    ) in changelog
    assert json.loads((repo / "frontend" / "package.json").read_text())["version"] == "1.12.0"
    assert 'version="1.12.0",' in (repo / "backend" / "app" / "main.py").read_text()
    assert "badge/version-1.12.0-blue" in (repo / "README.md").read_text()
    assert (repo / "radius" / "VERSION").read_text() == "1.12.0\n"


def test_prepare_patch_bumps_the_patch_number(tmp_path):
    repo = _make_repo(tmp_path)

    result = _run(repo, "prepare", "patch", "--date", "2026-12-20")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1.11.1"
    assert "## [v1.11.1] - 2026-12-20" in (repo / "CHANGELOG.md").read_text()


def test_prepare_rejects_a_major_bump(tmp_path):
    repo = _make_repo(tmp_path)
    before = _snapshot(repo)

    result = _run(repo, "prepare", "major")

    assert result.returncode == 2
    assert "invalid choice: 'major'" in result.stderr
    assert _snapshot(repo) == before


def test_prepare_refuses_an_empty_unreleased_section(tmp_path):
    repo = _make_repo(tmp_path, changelog=EMPTY_UNRELEASED)
    before = _snapshot(repo)

    result = _run(repo, "prepare", "minor")

    assert result.returncode == 1
    assert result.stderr.strip() == "Nothing to release: the Unreleased section of CHANGELOG.md is empty."
    assert _snapshot(repo) == before


def test_prepare_refuses_mismatched_versions(tmp_path):
    repo = _make_repo(tmp_path, backend_version="1.10.4")
    before = _snapshot(repo)

    result = _run(repo, "prepare", "minor")

    assert result.returncode == 1
    assert result.stderr.strip() == (
        "Version mismatch: frontend/package.json has 1.11.0, backend/app/main.py has 1.10.4."
    )
    assert _snapshot(repo) == before


def test_current_refuses_a_radius_version_mismatch(tmp_path):
    # #249: the radius image reports radius/VERSION in the node heartbeat.
    result = _run(_make_repo(tmp_path, radius_version="1.10.4"), "current")

    assert result.returncode == 1
    assert result.stderr.strip() == (
        "Version mismatch: frontend/package.json has 1.11.0, radius/VERSION has 1.10.4."
    )


def test_notes_prints_the_release_section(tmp_path):
    result = _run(_make_repo(tmp_path), "notes", "1.11.0")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Previous release summary.\n\n### Security\n\n- Older entry.\n"


def test_notes_for_an_unknown_version_fails(tmp_path):
    result = _run(_make_repo(tmp_path), "notes", "9.9.9")

    assert result.returncode == 1
    assert result.stderr.strip() == "CHANGELOG.md has no section for v9.9.9."


def test_real_repository_versions_are_consistent():
    result = _run(ROOT, "current")
    assert result.returncode == 0, result.stderr
