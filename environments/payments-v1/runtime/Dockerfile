# Builds one image containing every payments-v1 workspace from an artifact directory (a copy of the
# environment repo after agents changed it). The build context is runtime/ itself; the artifact is
# supplied as the named build context `artifact` (compose: build.additional_contexts, CLI:
# `docker build --build-context artifact=<dir> runtime/`).
FROM node:22-slim

WORKDIR /app

# Host-built dependencies and outputs are never trusted: they are excluded and rebuilt here.
COPY --from=artifact --exclude=.git --exclude=**/node_modules --exclude=**/dist . /app

RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
RUN npm run build

ENV HOST=0.0.0.0 \
    NODE_ENV=production

# Each compose service overrides this with `npm start -w <workspace>`.
CMD ["node", "-e", "console.error('set a command: npm start -w <workspace>'); process.exit(2)"]
