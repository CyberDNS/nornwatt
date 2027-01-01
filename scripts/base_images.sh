#!/usr/bin/env bash
# The base images of the container image (node and python) and their copies in
# the project's GitHub registry, which CI builds from.
#
# The Dockerfile names each base image in a build argument (NODE_IMAGE,
# PYTHON_IMAGE) whose default is the official Docker library image on Docker
# Hub: what a build at home uses, without signing in.  The refresh copies from
# there too, so a copy is compared with exactly the image it was copied from.  In
# CI those anonymous pulls share their limit with everybody else on GitHub's
# runners and fail by chance, so CI builds from a copy of exactly these images
# in ghcr.io/cyberdns/nornwatt-base, one tag per image (node-24-slim,
# python-3.14-slim), kept fresh by the workflow "Refresh base images"
# (.github/workflows/base-images.yml).  The versions come from the Dockerfile,
# so a new version there needs no change here.
#
# Usage:
#   scripts/base_images.sh list
#       one line per base image: <build argument> <official image> <copy>
#   scripts/base_images.sh refresh
#       copies each official image, manifest list and all, into its copy and
#       checks that the copy has the official digest and holds linux/amd64 and
#       linux/arm64 (needs `docker login ghcr.io` with write access to packages)
#   scripts/base_images.sh check <platform>
#       checks that each copy exists, can be read and holds <platform>, and
#       prints the build arguments that make the build use the copies
#       (<build argument>=<copy>, one per line); fails with a message naming
#       the missing copy otherwise
#   scripts/base_images.sh wait <base commit> <head commit>
#       for a pull request: when it changes what the refresh workflow's
#       pull_request trigger watches, waits until the pull request's run of
#       that workflow has finished (needs gh with GH_TOKEN and GH_REPO), so
#       its build does not check the copies while they are being made
#
# Every registry request is tried again a few times with a growing pause
# (ATTEMPTS, PAUSE in seconds): a registry that refuses a request because of a
# limit usually answers again a little later.
set -euo pipefail

DOCKERFILE="${DOCKERFILE:-$(dirname "$0")/../Dockerfile}"
COPY_REPOSITORY="${COPY_REPOSITORY:-ghcr.io/cyberdns/nornwatt-base}"
ATTEMPTS="${ATTEMPTS:-5}"
PAUSE="${PAUSE:-15}"
PLATFORMS=(linux/amd64 linux/arm64)
REFRESH_WORKFLOW='"Refresh base images" (.github/workflows/base-images.yml)'
# What a pull request changes for the refresh workflow to run on it (its
# pull_request paths)
REFRESH_PATHS=(Dockerfile scripts/base_images.sh .github/workflows/base-images.yml)
# wait: at most this long for the run to finish, and for it to appear at all
WAIT_LIMIT="${WAIT_LIMIT:-1800}"
WAIT_FOR_RUN="${WAIT_FOR_RUN:-300}"
POLL="${POLL:-20}"

# The value of `ARG <name>=<value>` in the Dockerfile, with the ${VAR} of
# earlier ARGs filled in.
arg_default() {
  local value var
  value=$(sed -n "s/^ARG $1=//p" "$DOCKERFILE" | head -n 1)
  [[ -n "$value" ]] || { echo "No ARG $1 with a default in $DOCKERFILE" >&2; return 1; }
  while [[ "$value" =~ \$\{([A-Za-z_][A-Za-z0-9_]*)\} ]]; do
    var="${BASH_REMATCH[1]}"
    value="${value//\$\{$var\}/$(arg_default "$var")}"
  done
  printf '%s\n' "$value"
}

# <build argument> <official image> <copy>, e.g.
# PYTHON_IMAGE docker.io/library/python:3.14-slim ghcr.io/cyberdns/nornwatt-base:python-3.14-slim
list() {
  local name upstream repo tag
  for name in $(sed -n 's/^ARG \([A-Z_]*_IMAGE\)=.*/\1/p' "$DOCKERFILE"); do
    upstream=$(arg_default "$name")
    repo="${upstream%:*}"
    tag="${upstream##*:}"
    printf '%s %s %s:%s-%s\n' "$name" "$upstream" "$COPY_REPOSITORY" "${repo##*/}" "$tag"
  done
}

# Runs "$@" until it succeeds, at most ATTEMPTS times, with a growing pause.
retry() {
  local attempt=1
  until "$@"; do
    if (( attempt >= ATTEMPTS )); then
      return 1
    fi
    echo "  attempt $attempt of $ATTEMPTS failed, trying again in $(( PAUSE * attempt )) s" >&2
    sleep $(( PAUSE * attempt ))
    attempt=$(( attempt + 1 ))
  done
}

# The digest of an image's manifest list (its top-level descriptor).
digest_of() {
  docker buildx imagetools inspect "$1" --format '{{json .Manifest}}' | jq -er .digest
}

# The platforms (os/architecture) of an image's manifest list.
platforms_of() {
  docker buildx imagetools inspect "$1" --raw \
    | jq -er '.manifests[] | .platform | select(.os != "unknown") | "\(.os)/\(.architecture)"'
}

# Fails unless the image $1 holds every platform of PLATFORMS.
check_platforms() {
  local have platform
  have=$(retry platforms_of "$1") || { echo "::error::Cannot read the platforms of $1" >&2; return 1; }
  for platform in "${PLATFORMS[@]}"; do
    grep -qx "$platform" <<< "$have" \
      || { echo "::error::$1 does not hold $platform (it holds: $(echo $have))" >&2; return 1; }
  done
  echo "  platforms: $(echo $have)"
}

refresh() {
  local failed=0 name upstream copy digest current next
  while read -r name upstream copy; do
    echo "$copy ← $upstream"
    if ! digest=$(retry digest_of "$upstream"); then
      echo "::error::Cannot read $upstream; the copy $copy stays as it was" >&2
      failed=1; continue
    fi
    echo "  official digest: $digest"
    check_platforms "$upstream@$digest" || { failed=1; continue; }
    current=$(digest_of "$copy" 2>/dev/null || true)
    if [[ "$current" == "$digest" ]]; then
      echo "  copy is up to date: $current"
      continue
    fi
    # Copied under a tag of its own first and checked there, so a copy that
    # fails a check never replaces the last good one.
    next="$copy-next"
    if ! retry docker buildx imagetools create --tag "$next" "$upstream@$digest" \
      || ! current=$(retry digest_of "$next"); then
      echo "::error::Copying $upstream to $next failed; $copy stays as it was" >&2
      failed=1; continue
    fi
    if [[ "$current" != "$digest" ]]; then
      echo "::error::The copy $next has the digest $current, not the official $digest; $copy stays as it was" >&2
      failed=1; continue
    fi
    check_platforms "$next" || { failed=1; continue; }
    if ! retry docker buildx imagetools create --tag "$copy" "$next@$digest" \
      || [[ "$(retry digest_of "$copy")" != "$digest" ]]; then
      echo "::error::Tagging $copy with $digest failed" >&2
      failed=1; continue
    fi
    echo "  copied; the copy's digest matches: $digest"
  done < <(list)
  return "$failed"
}

check() {
  local platform="$1" name upstream copy have
  PLATFORMS=("$platform")
  while read -r name upstream copy; do
    if ! have=$(retry platforms_of "$copy"); then
      echo "::error title=Base image copy missing::The base image copy $copy (of $upstream) is missing or cannot be read. Run the workflow $REFRESH_WORKFLOW by hand on main to create it; a new package in the GitHub registry also has to be public before pull requests from forks can read it." >&2
      return 1
    fi
    if ! grep -qx "$platform" <<< "$have"; then
      echo "::error title=Base image copy incomplete::The base image copy $copy holds no $platform (it holds: $(echo $have)). Run the workflow $REFRESH_WORKFLOW by hand on main to copy it again." >&2
      return 1
    fi
    echo "$copy: found, holds $platform" >&2
    printf '%s=%s\n' "$name" "$copy"
  done < <(list)
}

wait_refresh() {
  local base="$1" head="$2" changed path start run status conclusion url
  if changed=$(git diff --name-only "$base...$head"); then
    for path in "${REFRESH_PATHS[@]}"; do
      if grep -qx "$path" <<< "$changed"; then changed=yes; break; fi
    done
    if [[ "$changed" != yes ]]; then
      echo "This pull request does not change the base images or their copying: no refresh to wait for"
      return 0
    fi
  fi
  echo "::notice::This pull request changes the base images or their copying, so it also runs $REFRESH_WORKFLOW: waiting for that run before checking the copies"
  start=$SECONDS
  while :; do
    run=$(gh run list --workflow base-images.yml --commit "$head" --event pull_request \
      --limit 1 --json status,conclusion,url --jq '.[0] // empty' 2>/dev/null || true)
    if [[ -n "$run" ]]; then
      status=$(jq -r .status <<< "$run")
      url=$(jq -r .url <<< "$run")
      if [[ "$status" == completed ]]; then
        conclusion=$(jq -r .conclusion <<< "$run")
        echo "The refresh run $url has finished: $conclusion"
        case "$conclusion" in
          success|skipped) ;;
          *) echo "::warning::The refresh run $url ended with \"$conclusion\"; the check of the copies follows" ;;
        esac
        return 0
      fi
      echo "  the refresh run $url is $status; waiting ${POLL} s ($(( SECONDS - start )) s so far)"
    else
      if (( SECONDS - start >= WAIT_FOR_RUN )); then
        echo "::warning::No run of $REFRESH_WORKFLOW for $head after ${WAIT_FOR_RUN} s; checking the copies anyway"
        return 0
      fi
      echo "  no refresh run for $head yet; waiting ${POLL} s"
    fi
    if (( SECONDS - start >= WAIT_LIMIT )); then
      echo "::warning::The refresh run has not finished after ${WAIT_LIMIT} s; checking the copies anyway"
      return 0
    fi
    sleep "$POLL"
  done
}

case "${1:-}" in
  list) list ;;
  refresh) refresh ;;
  wait) [[ -n "${3:-}" ]] || { echo "Usage: $0 wait <base commit> <head commit>" >&2; exit 2; }; wait_refresh "$2" "$3" ;;
  check) [[ -n "${2:-}" ]] || { echo "Usage: $0 check <platform>" >&2; exit 2; }; check "$2" ;;
  *) echo "Usage: $0 list | refresh | check <platform> | wait <base> <head>" >&2; exit 2 ;;
esac
