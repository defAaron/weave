# Sandbox images

Images used by `weave_core.sandbox.docker.DockerSandboxRunner`. Build them with:

```sh
packages/weave_core/docker/build.sh                 # both images
packages/weave_core/docker/build.sh agent-sandbox   # one image
packages/weave_core/docker/build.sh agent-sandbox-claude   # base + Claude Code (only when named)
```

Building needs network access (base images, apt). Running them does not: the runner starts agent
containers with `--pull never` and either no network or egress through the proxy below.

| Image | Directory | Base | Purpose |
|---|---|---|---|
| `weave/agent-sandbox:0.1.0` | `agent-sandbox/` | `node:22-bookworm` | Coding agents on TypeScript/Postgres environments |
| `weave/agent-sandbox:0.1.0-claude` | `agent-sandbox-claude/` | `weave/agent-sandbox:0.1.0` | The same, plus the Claude Code CLI `@anthropic-ai/claude-code@2.1.332` |
| `weave/egress-proxy:0.1.0` | `egress-proxy/` | `python:3.12-alpine3.20` | Allowlisting CONNECT proxy for `provider_only` networking |

An environment can layer its own image on an agent sandbox. `payments-v1` does, to add an offline npm
cache and a running PostgreSQL server: see
[its runtime README](../../../environments/payments-v1/runtime/README.md#agent-sandbox-image).

## agent-sandbox

Node 22, git, python3 (for the scripted provider), ripgrep, procps, ca-certificates, curl, and
PostgreSQL 16 server and client binaries from the PGDG apt repository (on `PATH`; no default
cluster). Environments such as `payments-v1` start their own Postgres for visible tests via
`scripts/dev-up.sh`, with a data directory in the workspace or `/tmp` and a socket in `/tmp`
(`PGHOST=/tmp`).

User `agent` (uid/gid 1000, `HOME=/home/agent`) replaces the base image's `node` user. The runner
starts containers with a read-only root filesystem, so `/tmp` and `/home/agent` are tmpfs mounts and
the agent's working copy is bind-mounted at `/workspace`. Nothing else is writable: `--ipc none`
removes Docker's `/dev/shm` (PostgreSQL's `initdb` then picks System V shared memory, verified with
the PostgreSQL 16 binaries in this image) and an empty read-only tmpfs masks `/dev/mqueue`.

On Linux, bind mounts keep their host ownership, so the runner starts containers as the host user's
uid/gid instead of 1000 (still 1000 when the host user is root; agents never run as root). When that
differs from the image's user, the runner mounts a generated read-only `/etc/passwd` and
`/etc/group` that name it `agent`, because `initdb` refuses a uid without a passwd entry. Docker
Desktop translates ownership, so other hosts keep uid 1000.

No provider CLI is installed in the base image; provider variants layer on top of it.

## agent-sandbox-claude

`npm install -g @anthropic-ai/claude-code@2.1.332` (the package installs a native binary through a
per-platform optional dependency); the build fails unless `claude --version` reports the pinned
version. Used by `weave_core.adapters.claude_code` (`CLAUDE_CODE_IMAGE`). Observed in the adapter
spike (docs/providers/claude-code.md):

- The CLI honors `HTTPS_PROXY`: every request went through the egress proxy.
- With `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_TELEMETRY=1`,
  `DISABLE_ERROR_REPORTING=1` and `DISABLE_AUTOUPDATER=1` (set by the adapter, not the image) the
  only host contacted was `api.anthropic.com`. Without them the proxy also denied
  `http-intake.logs.us5.datadoghq.com:443`; the run still succeeded.
- It runs as the non-root `agent` user with the read-only root filesystem; it writes only under
  `$HOME/.claude` (tmpfs), which is also its session store.

## egress-proxy

`egress_proxy.py` is a standard-library script that is also unit-tested outside Docker
(`packages/weave_core/tests/sandbox/test_egress_proxy.py`). It accepts only `CONNECT host:443`
where `host` exactly matches an `--allow` entry. Everything else gets `403`: other hosts, other
ports, plain HTTP, other methods. The proxy resolves hostnames itself. Each decision is appended to
`--log` as JSON lines.

For a `provider_only` sandbox the runner creates, per sandbox:

1. an internal network `weave-<name>-<id>-int` (`docker network create --internal`: no route out);
2. a proxy container `weave-<name>-<id>-proxy` on the egress network (default `bridge`), then
   connected to the internal network, with the decision log directory bind-mounted from
   `<agent dir>/egress/<container>/decisions.jsonl`;
3. the agent container on the internal network only, with `HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY`
   (upper and lower case) pointing at `http://weave-<name>-<id>-proxy:3128`.

When the agent exits, the runner removes the proxy and the network and copies denials and an
allowed-tunnel summary into the agent's `audit.jsonl`.

## Pinning

The two base images are Docker official images, pulled from Amazon's public mirror because Docker Hub
refused pulls from GitHub's CI machines (HTTP 429). They are pinned by their multi-platform digest,
so amd64 and arm64 machines both resolve the same release:

- `public.ecr.aws/docker/library/node:22-bookworm@sha256:a9d1a8d55c021ed343f07bf360b214da01a663c00e1ea1ab925e64b296611a31`
- `public.ecr.aws/docker/library/python:3.12-alpine3.20@sha256:25849f9599e06dfe4d11b552e06f5ac4cc2ad342054eb81f7877e611f6f87c66`

On 2026-12-16 both digests were the same on Docker Hub and on the mirror. To update one, look up the
tag's digest with `docker buildx imagetools inspect`, compare the two registries, and change the
`FROM` line and this list.

The mirror also refuses CI at times. CI therefore pulls the bases first with `pull-bases.sh`, which tries
up to six times and waits 10 s, then twice as long after each refusal (about five minutes in all).

The PGDG and Debian apt packages are not version-pinned. The runner records the built image's id
(`image_id`) in every launch audit record, so a run can always be traced to its exact image.
