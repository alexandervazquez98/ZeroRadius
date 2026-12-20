#!/usr/bin/env python3
"""ZeroRadius release helper, used by the Release workflows (#216).

  release.py current               print the version in the repository files
  release.py prepare minor|patch   move CHANGELOG "Unreleased" into a new
                                   [vX.Y.Z] section and bump every version file
  release.py notes X.Y.Z           print the CHANGELOG section of vX.Y.Z

The project never bumps MAJOR. Standard library only.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

PACKAGE_JSON = "frontend/package.json"
MAIN_PY = "backend/app/main.py"
README = "README.md"
CHANGELOG = "CHANGELOG.md"
# Read by the radius image, which reports it in the node heartbeat (#249).
RADIUS_VERSION = "radius/VERSION"

MAIN_PY_VERSION = re.compile(r'^(    version=")(\d+\.\d+\.\d+)(",)$', re.MULTILINE)
README_BADGE = re.compile(r"(badge/version-)(\d+\.\d+\.\d+)(-blue)")
UNRELEASED = "## [Unreleased]\n"
SECTION_START = re.compile(r"^## \[", re.MULTILINE)
SEPARATOR = re.compile(r"\n*(?:---\n*)?\Z")


class ReleaseError(Exception):
    pass


def _read(root: Path, name: str) -> str:
    return (root / name).read_text(encoding="utf-8")


def _single_match(pattern: re.Pattern, text: str, name: str) -> re.Match:
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ReleaseError(f"Expected one version string in {name}, found {len(matches)}.")
    return matches[0]


def current_version(root: Path) -> str:
    frontend = json.loads(_read(root, PACKAGE_JSON))["version"]
    backend = _single_match(MAIN_PY_VERSION, _read(root, MAIN_PY), MAIN_PY).group(2)
    if frontend != backend:
        raise ReleaseError(
            f"Version mismatch: {PACKAGE_JSON} has {frontend}, {MAIN_PY} has {backend}."
        )
    radius = _read(root, RADIUS_VERSION).strip()
    if frontend != radius:
        raise ReleaseError(
            f"Version mismatch: {PACKAGE_JSON} has {frontend}, {RADIUS_VERSION} has {radius}."
        )
    return frontend


def next_version(version: str, bump: str) -> str:
    major, minor, patch = (int(p) for p in version.split("."))
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def _split_unreleased(changelog: str) -> tuple[str, str, str]:
    """Return (text up to and including the Unreleased heading, its body, the rest)."""
    start = changelog.find(UNRELEASED)
    if start < 0:
        raise ReleaseError(f"{CHANGELOG} has no '## [Unreleased]' heading.")
    body_start = start + len(UNRELEASED)
    nxt = SECTION_START.search(changelog, body_start)
    body_end = nxt.start() if nxt else len(changelog)
    return changelog[:body_start], changelog[body_start:body_end], changelog[body_end:]


def _section_body(raw: str) -> str:
    """Strip blank lines and the trailing '---' separator around a section body."""
    return SEPARATOR.sub("", raw).strip("\n")


def prepare(root: Path, bump: str, date: str) -> str:
    version = next_version(current_version(root), bump)
    changelog = _read(root, CHANGELOG)
    head, raw_body, rest = _split_unreleased(changelog)
    body = _section_body(raw_body)
    if not body:
        raise ReleaseError(
            f"Nothing to release: the Unreleased section of {CHANGELOG} is empty."
        )

    new_changelog = f"{head}\n---\n\n## [v{version}] - {date}\n\n{body}\n\n---\n\n{rest}"

    package = json.loads(_read(root, PACKAGE_JSON))
    package["version"] = version
    indent = 4 if _read(root, PACKAGE_JSON).startswith("{\n    ") else 2

    main_py = _read(root, MAIN_PY)
    m = _single_match(MAIN_PY_VERSION, main_py, MAIN_PY)
    main_py = main_py[: m.start(2)] + version + main_py[m.end(2) :]

    readme = _read(root, README)
    m = _single_match(README_BADGE, readme, README)
    readme = readme[: m.start(2)] + version + readme[m.end(2) :]

    # Write only after every check passed, so a failure leaves no partial edit.
    (root / CHANGELOG).write_text(new_changelog, encoding="utf-8")
    (root / PACKAGE_JSON).write_text(json.dumps(package, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8")
    (root / MAIN_PY).write_text(main_py, encoding="utf-8")
    (root / README).write_text(readme, encoding="utf-8")
    (root / RADIUS_VERSION).write_text(f"{version}\n", encoding="utf-8")
    return version


def notes(root: Path, version: str) -> str:
    changelog = _read(root, CHANGELOG)
    heading = re.search(rf"^## \[v{re.escape(version)}\][^\n]*\n", changelog, re.MULTILINE)
    if not heading:
        raise ReleaseError(f"{CHANGELOG} has no section for v{version}.")
    nxt = SECTION_START.search(changelog, heading.end())
    raw = changelog[heading.end() : nxt.start() if nxt else len(changelog)]
    return _section_body(raw) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("current")
    p = sub.add_parser("prepare")
    p.add_argument("bump", choices=["minor", "patch"])
    p.add_argument("--date", default=datetime.datetime.now(datetime.timezone.utc).date().isoformat())
    n = sub.add_parser("notes")
    n.add_argument("version")
    args = parser.parse_args(argv)

    try:
        if args.command == "current":
            print(current_version(args.root))
        elif args.command == "prepare":
            print(prepare(args.root, args.bump, args.date))
        else:
            sys.stdout.write(notes(args.root, args.version))
    except ReleaseError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
