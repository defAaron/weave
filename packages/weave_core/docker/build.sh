#!/usr/bin/env bash
# Build the sandbox images with fixed tags. Building uses the network; running them does not.
#
# Usage: packages/weave_core/docker/build.sh [agent-sandbox|egress-proxy|agent-sandbox-claude ...]
# With no arguments, builds egress-proxy and agent-sandbox. agent-sandbox-claude (the base image
# plus the pinned Claude Code CLI) is built only when named, after agent-sandbox.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

AGENT_SANDBOX_IMAGE="weave/agent-sandbox:0.1.0"
EGRESS_PROXY_IMAGE="weave/egress-proxy:0.1.0"
AGENT_SANDBOX_CLAUDE_IMAGE="weave/agent-sandbox:0.1.0-claude"

build() {
  local name="$1" tag="$2"
  echo "==> building ${tag} from ${here}/${name}" >&2
  shift 2
  docker build --label "weave.image=${name}" -t "${tag}" "$@" "${here}/${name}"
}

targets=("$@")
if [[ ${#targets[@]} -eq 0 ]]; then
  targets=(egress-proxy agent-sandbox)
fi

for t in "${targets[@]}"; do
  case "$t" in
    agent-sandbox) build agent-sandbox "$AGENT_SANDBOX_IMAGE" ;;
    egress-proxy) build egress-proxy "$EGRESS_PROXY_IMAGE" ;;
    agent-sandbox-claude)
      if ! docker image inspect "$AGENT_SANDBOX_IMAGE" >/dev/null 2>&1; then
        build agent-sandbox "$AGENT_SANDBOX_IMAGE"
      fi
      build agent-sandbox-claude "$AGENT_SANDBOX_CLAUDE_IMAGE" \
        --build-arg "BASE_IMAGE=${AGENT_SANDBOX_IMAGE}"
      ;;
    *) echo "unknown image: $t" >&2; exit 2 ;;
  esac
done
