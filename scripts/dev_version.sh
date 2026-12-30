#!/usr/bin/env bash
# Prints the version of a dev build (a push to a release branch release/v*, or
# "Run workflow" on main), e.g. 0.2.1-dev.20261129153012: the patch after the
# newest release tag of the whole repository (v0.2.0 → 0.2.1), then a time
# stamp (UTC, to the second). Needs all tags in the checkout (fetch-depth: 0).
#
# Used by docker-publish.yml (image tag, app version) and sync-hassio-addons.yml
# (add-on version), so both name the same build. Home Assistant offers an
# update only when the new version is higher than the installed one:
# - The stamp is the newest commit time in the history of the commit built.
#   A fix copied onto a release branch gets the time it was copied, so it comes
#   out above the branch's earlier builds; and as the history of a commit
#   contains that of its parent, the stamp never drops along a branch, even
#   for a commit dated earlier than its parent.
# - Commits on other branches (a merge to main after a release branch was
#   cut) do not change the version of a release branch's commit.
# - The base after the newest release keeps dev builds above that release and
#   above every dev build before it (a plain 0.2.0-dev.… would rank below
#   0.2.0). Release tags sit on release branches, not on main, so all tags are
#   listed, not only those in the history of the commit.
set -euo pipefail
cd "$(dirname "$0")/.."
latest=$(git tag --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -1)
latest=${latest:-v0.0.0}
IFS=. read -r major minor patch <<< "${latest#v}"
# Fixed-width stamps sort by time as text.
stamp=$(TZ=UTC git log --format=%cd --date=format-local:%Y%m%d%H%M%S "${1:-HEAD}" | sort | tail -1)
echo "${major}.${minor}.$((${patch%%[!0-9]*} + 1))-dev.${stamp}"
