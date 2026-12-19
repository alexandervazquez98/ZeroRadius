# Releasing

ZeroRadius uses SemVer tags (`vX.Y.Z`) and GitHub Releases. The project bumps
only MINOR (any feature) or PATCH (fixes, docs); it never bumps MAJOR.

## Every pull request

Add the user-facing change under `## [Unreleased]` in `CHANGELOG.md`
(Added / Changed / Fixed / Security / Dependencies / Documentation / CI). The
required **CHANGELOG updated** check fails a PR that does not touch the file;
label the PR `skip-changelog` when it needs no entry.

## Cutting a release

1. **Actions → Release PR → Run workflow** on `main`, choosing `minor` or
   `patch` and a short release name (for example `Supply Chain Hardening`).
2. The workflow runs `scripts/release/release.py prepare`, which moves the
   Unreleased entries into `## [vX.Y.Z] - <date>` and bumps the version in
   `frontend/package.json`, `backend/app/main.py`, `radius/VERSION` (the
   version each node reports in its heartbeat) and the README badge. It
   opens the PR `chore(release): vX.Y.Z — <name>`.
   It stops with `Nothing to release: the Unreleased section of CHANGELOG.md
   is empty.` when there is nothing to ship.
3. Edit the PR: under the new heading add a one-line summary and an
   **Upgrade note** (database migrations, which services to rebuild, rollback).
   Your commit runs CI. GitHub holds CI runs for a PR opened by GitHub Actions
   until someone approves them, so without an edit click **Approve workflows
   to run** on the PR instead.
4. Merge the PR (squash). **Release publish** sees a version without a tag and
   creates the tag `vX.Y.Z` and the GitHub Release `vX.Y.Z — <name>`, with the
   CHANGELOG section as notes. Pushes to `main` that do not change the version
   publish nothing.

Deploying a release is a separate, manual step: see
[`docs/deployment.md`](deployment.md).

## Running the script by hand

```bash
scripts/release/release.py current          # version in the files (fails on a mismatch)
scripts/release/release.py prepare patch    # what the Release PR workflow does
scripts/release/release.py notes 1.11.0     # the release notes of v1.11.0
```

## Repository settings it relies on

- **Settings → Actions → General → Workflow permissions:** "Allow GitHub
  Actions to create and approve pull requests" must be on, or the Release PR
  workflow cannot open the PR.
- The `Release tags protect` ruleset blocks updating and deleting `v*` tags;
  creating them is allowed.
