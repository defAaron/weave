# weave/agent-sandbox: runtime image for coding agents on TypeScript/Postgres environments.
# Base: the Docker official image from Amazon's public mirror, pinned by digest (see ../README.md).
# No provider CLI is installed here; provider variants (agent-sandbox-claude/) layer on top.
FROM public.ecr.aws/docker/library/node:22-bookworm@sha256:a9d1a8d55c021ed343f07bf360b214da01a663c00e1ea1ab925e64b296611a31

ARG PG_MAJOR=16

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl gnupg; \
    install -d -m 0755 /usr/share/keyrings; \
    curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
      | gpg --dearmor -o /usr/share/keyrings/pgdg.gpg; \
    echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
      git python3 ripgrep procps \
      "postgresql-${PG_MAJOR}" "postgresql-client-${PG_MAJOR}"; \
    rm -rf /var/lib/apt/lists/*; \
    # Debian's package creates and starts a default cluster; agents run their own via dev-up.sh.
    rm -rf /var/lib/postgresql/${PG_MAJOR}/main /etc/postgresql/${PG_MAJOR}/main

# The node image ships user "node" with uid 1000; replace it with "agent".
RUN set -eux; \
    userdel -r node; \
    groupadd -g 1000 agent; \
    useradd -u 1000 -g 1000 -m -d /home/agent -s /bin/bash agent; \
    install -d -o 1000 -g 1000 /workspace; \
    install -d /weave; \
    install -d -o 1000 -g 1000 -m 2775 /var/run/postgresql

ENV PATH=/usr/lib/postgresql/${PG_MAJOR}/bin:$PATH \
    HOME=/home/agent \
    PGHOST=/tmp \
    LANG=C.UTF-8

USER agent
WORKDIR /workspace
CMD ["bash"]
