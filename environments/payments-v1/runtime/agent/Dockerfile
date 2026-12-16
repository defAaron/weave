# weave/payments-v1-agent: the sandbox image for coding agents working on payments-v1. It adds to a
# Weave agent sandbox image (BASE_IMAGE) what the task's checklist needs without a network: an npm
# cache for the repository's lockfile, and a PostgreSQL server started by the entrypoint.
#
# Build with ./build.sh. The build context is this directory; the environment's repo/ is the named
# build context `repo`, of which only the package manifests and the lockfile are used.
ARG BASE_IMAGE=weave/agent-sandbox:0.1.0

# Only package.json files and the lockfile, so that source changes do not rebuild the cache.
FROM ${BASE_IMAGE} AS manifests
USER root
COPY --from=repo . /src
RUN set -eux; \
    mkdir /manifests; \
    cd /src; \
    find . -name node_modules -prune -o \
      \( -name package.json -o -name package-lock.json \) -type f -print \
      | xargs cp --parents -t /manifests

# The cache holds the tarballs `npm ci` picks for the platform being built.
FROM ${BASE_IMAGE} AS npm-cache
USER root
COPY --from=manifests /manifests /prime
WORKDIR /prime
RUN set -eux; \
    npm ci --cache /opt/npm-cache --ignore-scripts --no-audit --no-fund --no-update-notifier; \
    rm -rf /opt/npm-cache/_logs /opt/npm-cache/_update-notifier-last-checked; \
    # Readable by any uid (on Linux the sandbox runs as the host user), writable by none of them.
    chmod -R a+rX,go-w /opt/npm-cache

FROM ${BASE_IMAGE}
USER root
COPY --from=npm-cache /opt/npm-cache /opt/npm-cache
COPY --chmod=0755 entrypoint.sh /usr/local/bin/payments-v1-entrypoint

# npm: install from the read-only cache, never from a registry. Logs go to the writable /tmp.
# PostgreSQL: TCP on localhost, because scripts/dev-up.sh builds URLs from these variables. The
# password is the same public development default the scripts and the grading stack use.
ENV npm_config_cache=/opt/npm-cache \
    npm_config_offline=true \
    npm_config_logs_dir=/tmp/npm-logs \
    npm_config_audit=false \
    npm_config_fund=false \
    npm_config_update_notifier=false \
    PGHOST=localhost \
    PGPORT=5432 \
    PGUSER=postgres \
    PGPASSWORD=postgres

USER agent
WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/payments-v1-entrypoint"]
CMD ["bash"]
