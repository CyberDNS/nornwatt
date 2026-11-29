#!/usr/bin/env bash
# Prints the version of a dev build (a push to main), e.g. 0.2.1-dev.20261129153012:
# the patch after the newest release tag (v0.2.0 → 0.2.1), then the commit's
# time (UTC, to the second). Needs the tags in the checkout (fetch-depth: 0).
#
# Used by docker-publish.yml (image tag, app version) and sync-hassio-addons.yml
# (add-on version), so both name the same build. Home Assistant offers an
# update only when the new version is higher than the installed one: the
# commit time grows from commit to commit, and the base after the last release
# keeps dev builds above that release (a plain 0.2.0-dev.… would rank below
# 0.2.0 and below the old fixed 0.2.0-dev).
set -euo pipefail
cd "$(dirname "$0")/.."
latest=$(git tag --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -1)
latest=${latest:-v0.0.0}
IFS=. read -r major minor patch <<< "${latest#v}"
stamp=$(TZ=UTC git log -1 --format=%cd --date=format-local:%Y%m%d%H%M%S "${1:-HEAD}")
echo "${major}.${minor}.$((${patch%%[!0-9]*} + 1))-dev.${stamp}"
