#!/usr/bin/env bash
# Build the payments-v1 agent sandbox images with fixed tags. Building uses the network (npm
# registry); running them does not.
#
# Usage: environments/payments-v1/runtime/agent/build.sh [plain|claude ...]
# With no arguments, builds plain (on weave/agent-sandbox:0.1.0). claude (on
# weave/agent-sandbox:0.1.0-claude) is built only when named. A missing base image is built first.
set -euo pipefail

# Docker's default attestation gives every build a new image id, even if nothing changed, and
# weave-eval refuses to continue an experiment whose image id changed.
export BUILDX_NO_DEFAULT_ATTESTATIONS=1

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_dir="$(cd "$here/../.." && pwd)"
base_build="$(cd "$env_dir/../.." && pwd)/packages/weave_core/docker/build.sh"

IMAGE="weave/payments-v1-agent:0.2.0"
BASE_IMAGE="weave/agent-sandbox:0.1.0"

build() {
  local tag="$1" base="$2" base_target="$3"
  if ! docker image inspect "$base" >/dev/null 2>&1; then
    "$base_build" "$base_target"
  fi
  echo "==> building ${tag} on ${base}" >&2
  docker build --label "weave.image=payments-v1-agent" -t "$tag" \
    --build-arg "BASE_IMAGE=${base}" --build-context "repo=${env_dir}/repo" "$here"
}

targets=("$@")
if [[ ${#targets[@]} -eq 0 ]]; then
  targets=(plain)
fi

for t in "${targets[@]}"; do
  case "$t" in
    plain) build "$IMAGE" "$BASE_IMAGE" agent-sandbox ;;
    claude) build "${IMAGE}-claude" "${BASE_IMAGE}-claude" agent-sandbox-claude ;;
    *) echo "unknown image: $t" >&2; exit 2 ;;
  esac
done
