#!/usr/bin/env bash
# Pull base images, trying again with a growing wait when the registry refuses. CI runs this before
# it builds: public.ecr.aws answers shared runners with 429 (toomanyrequests) from time to time, and
# `docker build` gives up at the first one. A build then uses the images that are already here.
#
# Usage: packages/weave_core/docker/pull-bases.sh IMAGE...
#   IMAGE is a directory next to this script, for the pinned base in its Dockerfile, or a reference
#   such as postgres:16.
# PULL_ATTEMPTS (default 6) and PULL_WAIT_S (default 10, doubled after each failure) set the limits.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
attempts="${PULL_ATTEMPTS:-6}"
first_wait="${PULL_WAIT_S:-10}"

pull() {
  local image="$1" wait="$first_wait" attempt output
  for ((attempt = 1; ; attempt++)); do
    if output="$(docker pull --quiet "$image" 2>&1)"; then
      echo "==> pulled ${image} (attempt ${attempt})" >&2
      return 0
    fi
    echo "==> attempt ${attempt} of ${attempts} failed for ${image}: ${output}" >&2
    # A wrong name or digest does not get better by waiting.
    if grep -qiE 'manifest unknown|not found|invalid reference' <<<"$output"; then
      return 1
    fi
    if ((attempt >= attempts)); then
      return 1
    fi
    echo "==> waiting ${wait} s" >&2
    sleep "$wait"
    wait=$((wait * 2))
  done
}

if [[ $# -eq 0 ]]; then
  echo "usage: $0 IMAGE..." >&2
  exit 2
fi

for name in "$@"; do
  image="$name"
  if [[ -f "${here}/${name}/Dockerfile" ]]; then
    image="$(awk 'toupper($1) == "FROM" { print $2; exit }' "${here}/${name}/Dockerfile")"
  fi
  pull "$image"
done
