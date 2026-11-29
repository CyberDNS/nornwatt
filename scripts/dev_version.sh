#!/usr/bin/env bash
# Prints the version of a dev build (a push to main), e.g. 0.2.0-dev.20261129153012:
# the version in pyproject.toml, then the commit's time (UTC, to the second).
#
# Used by docker-publish.yml (image tag) and sync-hassio-addons.yml (add-on
# version), so both name the same build. The number only grows from commit to
# commit, so Home Assistant offers every new dev build as an update.
set -euo pipefail
cd "$(dirname "$0")/.."
base=$(sed -n 's/^version *= *"\(.*\)"/\1/p' pyproject.toml | head -1)
stamp=$(TZ=UTC git log -1 --format=%cd --date=format-local:%Y%m%d%H%M%S "${1:-HEAD}")
echo "${base}-dev.${stamp}"
