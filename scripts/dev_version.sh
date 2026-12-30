#!/usr/bin/env bash
# Prints the version of a dev build (a push to a release branch release/v*, or
# "Run workflow" on main), e.g. 0.9.0-dev.20261129153012: the higher of
#   - the version in pyproject.toml of the commit built (what the release
#     branch's version commit sets: 0.9.0 on release/v0.9.0, 0.9.1 after a fix
#     with its version commit), and
#   - the patch after the newest release tag of the whole repository
#     (v0.8.0 → 0.8.1),
# then a time stamp (UTC, to the second). Needs all tags in the checkout
# (fetch-depth: 0).
#
# Used by docker-publish.yml (image tag, app version) and sync-hassio-addons.yml
# (add-on version), so both name the same build. Home Assistant offers an
# update only when the new version is higher than the installed one:
# - The stamp is the newest commit time in the history of the commit built.
#   A fix copied onto a release branch gets the time it was copied, so it comes
#   out above the branch's earlier builds (also before its own version commit
#   raises the version); and as the history of a commit contains that of its
#   parent, the stamp never drops along a branch, even for a commit dated
#   earlier than its parent.
# - Commits on other branches (a merge to main after a release branch was
#   cut) do not change the version of a release branch's commit.
# - The patch after the newest release keeps dev builds above that release
#   and above every dev build before it (a plain 0.9.0-dev.… would rank below
#   0.9.0), also on a branch for an older version (release/v0.8.1 after v0.9.0
#   is out: 0.9.1-dev.…). Release tags sit on release branches, not on main,
#   so all tags are listed, not only those in the history of the commit.
# - A build of main by hand while a version is on trial names main's version
#   (0.8.1-dev.… while 0.9.0 is on trial): lower than the trial, so Home
#   Assistant does not offer it where the trial is installed (RELEASE.md).
set -euo pipefail
cd "$(dirname "$0")/.."
rev=${1:-HEAD}
latest=$(git tag --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -1)
latest=${latest:-v0.0.0}
IFS=. read -r major minor patch <<< "${latest#v}"
after_tag="${major}.${minor}.$((${patch%%[!0-9]*} + 1))"
# Only a plain X.Y.Z counts; a commit without pyproject.toml has none.
project=$(git show "${rev}:pyproject.toml" 2>/dev/null \
  | sed -nE 's/^version[[:space:]]*=[[:space:]]*"([0-9]+\.[0-9]+\.[0-9]+)"[[:space:]]*$/\1/p' \
  | head -1) || true
base=$(printf '%s\n' "$after_tag" ${project:+"$project"} | sort -V | tail -1)
# Fixed-width stamps sort by time as text.
stamp=$(TZ=UTC git log --format=%cd --date=format-local:%Y%m%d%H%M%S "$rev" | sort | tail -1)
echo "${base}-dev.${stamp}"
