#!/usr/bin/env bash
# Prints the release branch (release/v<version>) that holds the commit of a
# release tag, e.g. "release/v0.9.0" for the tag v0.9.1 after one fix.
#
# A fix during the trial goes onto the same release branch and only raises the
# version: release/v0.9.0 is tried as 0.9.0, after a fix as 0.9.1, and going
# live tags v0.9.1 on it. So the tag can be higher than the branch name, and
# the branch is found by the commit, not by the tag's name. Used by
# sync-docs.yml to find the documentation's branch of the same name.
#
# Looks at the remote-tracking branches (origin/release/v*), as a checkout
# with fetch-depth: 0 has them. Fails with a message on stderr when no release
# branch or more than one holds the commit.
set -euo pipefail
cd "$(dirname "$0")/.."
tag=${1:?usage: release_branch_of.sh <tag>}
commit=$(git rev-parse --verify --quiet "refs/tags/${tag}^{commit}") || {
  echo "No tag ${tag} in this repository." >&2; exit 1; }
mapfile -t branches < <(git for-each-ref --contains "$commit" \
  --format='%(refname:lstrip=3)' 'refs/remotes/origin/release/v*')
case ${#branches[@]} in
  1) echo "${branches[0]}" ;;
  0) echo "No release branch (release/v*) holds the commit of ${tag} (${commit:0:7})." >&2; exit 1 ;;
  *) echo "More than one release branch holds the commit of ${tag} (${commit:0:7}): ${branches[*]}." >&2; exit 1 ;;
esac
