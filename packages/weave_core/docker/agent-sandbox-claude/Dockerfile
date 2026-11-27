# weave/agent-sandbox:0.1.0-claude: the agent sandbox plus the Claude Code CLI, pinned.
# Build the base image first (../build.sh agent-sandbox); ../build.sh builds both in order.
ARG BASE_IMAGE=weave/agent-sandbox:0.1.0
FROM ${BASE_IMAGE}

ARG CLAUDE_CODE_VERSION=2.1.332

USER root
# The npm package installs a native binary through a per-platform optional dependency.
RUN set -eux; \
    npm install -g --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"; \
    npm cache clean --force; \
    claude --version | grep -F "${CLAUDE_CODE_VERSION}"

USER agent
WORKDIR /workspace
CMD ["bash"]
