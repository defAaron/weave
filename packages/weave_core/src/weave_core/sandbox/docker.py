"""Docker sandbox runner. Drives the ``docker`` CLI through subprocess; no Python dependencies.

Every launch is checked before Docker is touched:

- ``check_mounts`` against the runner's forbidden roots (grader-only paths, other agents' clones,
  every Docker daemon socket from :func:`docker_socket_paths`). A violation is audited and refused.
- Each credential in ``spec.credential_env`` must exist in the host environment. It is passed as
  ``--env NAME`` so its value never appears in argv, logs, or audit records.
- The image must already exist locally (``--pull never``); its id and digests are audited.

Containers run with ``--rm``, CPU/memory/pid limits, ``--cap-drop ALL``, ``no-new-privileges``, a
non-root user, a read-only root filesystem with tmpfs ``/tmp`` and ``$HOME``, and either no network
or ``provider_only`` egress (see :class:`EgressProxy`). The only writable locations are the
read-write mounts, ``/tmp``, and ``$HOME``: ``--ipc none`` drops Docker's writable ``/dev/shm``
(PostgreSQL's ``initdb`` then selects System V shared memory) and an empty read-only tmpfs masks
``/dev/mqueue``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import IO, Any

from weave_core.sandbox.audit import AuditLog
from weave_core.sandbox.base import (
    Mount,
    MountViolation,
    SandboxRefused,
    SandboxSpec,
    check_mounts,
)

AGENT_SANDBOX_IMAGE = "weave/agent-sandbox:0.1.0"
EGRESS_PROXY_IMAGE = "weave/egress-proxy:0.1.0"
PROXY_PORT = 3128
PROXY_LOG_TARGET = PurePosixPath("/var/log/weave-proxy")
PROXY_LOG_FILE = "decisions.jsonl"
# The ``agent`` user baked into the sandbox image.
IMAGE_UID = 1000
IMAGE_GID = 1000
DOCKER_DIR = Path(__file__).resolve().parents[3] / "docker"

# Always forbidden, whatever the caller passes: a Docker daemon socket grants host root. See
# docker_socket_paths for the per-host additions (Docker Desktop, rootless, DOCKER_HOST, context).
DEFAULT_FORBIDDEN: tuple[Path, ...] = (Path("/var/run/docker.sock"), Path("/run/docker.sock"))

SANDBOX_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,40}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
LABEL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
HOST_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$"
)
PROXY_ENV_NAMES = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")
RESERVED_ENV = frozenset({"HOME", *PROXY_ENV_NAMES})
UNSAFE_MOUNT_CHARS = frozenset(',"\n\r\0')


def default_identity() -> tuple[int, int]:
    """The uid and gid sandboxes run as unless told otherwise.

    On Linux, bind mounts keep their host ownership, so the container must run as the host user to
    write to the working copy and the proxy log. Docker Desktop on other systems translates
    ownership, so the image's own user works there. A root host user falls back to the image's
    user: agents never run as root.
    """
    if sys.platform == "linux" and os.getuid() != 0:
        return os.getuid(), os.getgid()
    return IMAGE_UID, IMAGE_GID


@dataclass(frozen=True)
class SandboxOptions:
    """Runner-wide settings that are not part of an individual launch spec."""

    uid: int = field(default_factory=lambda: default_identity()[0])
    gid: int = field(default_factory=lambda: default_identity()[1])
    home: str = "/home/agent"
    tmp_size: str = "1g"
    home_size: str = "512m"
    init: bool = True
    proxy_image: str = EGRESS_PROXY_IMAGE
    # Normal (non-internal) network the egress proxy uses to reach the provider.
    egress_network: str = "bridge"
    # Ports the proxy accepts in CONNECT. 443 only, unless a test needs otherwise.
    proxy_allowed_ports: tuple[int, ...] = (443,)
    proxy_ready_timeout_s: float = 20.0
    kill_grace_s: float = 10.0

    @property
    def user(self) -> str:
        return f"{self.uid}:{self.gid}"


@dataclass(frozen=True)
class ProxyEndpoint:
    """Where the agent finds its egress proxy: a container name on the per-run internal network."""

    host: str
    port: int
    network: str

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def env(self) -> dict[str, str]:
        no_proxy = "localhost,127.0.0.1,::1"
        return {
            "HTTPS_PROXY": self.url,
            "HTTP_PROXY": self.url,
            "NO_PROXY": no_proxy,
            "https_proxy": self.url,
            "http_proxy": self.url,
            "no_proxy": no_proxy,
        }


@dataclass(frozen=True)
class ImageInfo:
    id: str
    repo_digests: tuple[str, ...] = ()


def _unix_socket(url: str | None) -> Path | None:
    if url and url.startswith("unix://") and len(url) > len("unix://"):
        return Path(url[len("unix://") :])
    return None


def docker_socket_paths(host_env: Mapping[str, str]) -> tuple[Path, ...]:
    """Well-known Docker daemon socket locations on this host (no Docker call).

    ``/var/run/docker.sock`` and ``/run/docker.sock``; Docker Desktop's ``~/.docker/run`` and
    ``~/.docker/desktop`` sockets; rootless Docker's ``$XDG_RUNTIME_DIR/docker.sock``; and
    ``DOCKER_HOST`` when it names a unix socket. The active CLI context's endpoint is added by
    :func:`context_socket_paths`.
    """
    home = Path(host_env.get("HOME") or os.path.expanduser("~"))
    paths = [
        *DEFAULT_FORBIDDEN,
        home / ".docker" / "run" / "docker.sock",
        home / ".docker" / "desktop" / "docker.sock",
    ]
    if host_env.get("XDG_RUNTIME_DIR"):
        paths.append(Path(host_env["XDG_RUNTIME_DIR"]) / "docker.sock")
    from_env = _unix_socket(host_env.get("DOCKER_HOST"))
    if from_env is not None:
        paths.append(from_env)
    return tuple(dict.fromkeys(paths))


def context_socket_paths(cli: DockerCli) -> tuple[Path, ...]:
    """The unix socket of the docker CLI's active context, if any (best effort)."""
    try:
        proc = cli.run(
            "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", check=False, timeout=15
        )
    except (OSError, subprocess.TimeoutExpired):
        return ()
    if proc.returncode != 0:
        return ()
    found = [_unix_socket(line.strip()) for line in proc.stdout.splitlines()]
    return tuple(p for p in found if p is not None)


# --------------------------------------------------------------------------------------------
# Validation and argv construction (pure; unit-tested without Docker)
# --------------------------------------------------------------------------------------------


def validate_spec(spec: SandboxSpec) -> None:
    """Raise ``SandboxRefused`` for specs the runner will not launch (mount checks are separate)."""
    if not SANDBOX_NAME_RE.match(spec.name):
        raise SandboxRefused(f"invalid sandbox name {spec.name!r}: must match {SANDBOX_NAME_RE}")
    if not spec.argv:
        raise SandboxRefused("empty argv")
    if not spec.workdir.is_absolute():
        raise SandboxRefused(f"workdir must be absolute: {spec.workdir}")
    for key in spec.env:
        if not ENV_NAME_RE.match(key):
            raise SandboxRefused(f"invalid env name {key!r}")
        if key in RESERVED_ENV:
            raise SandboxRefused(f"env {key} is set by the runner")
    for cred in spec.credential_env:
        if not ENV_NAME_RE.match(cred):
            raise SandboxRefused(f"invalid credential env name {cred!r}")
        if cred in spec.env or cred in RESERVED_ENV:
            raise SandboxRefused(f"credential {cred} collides with a plain or reserved env name")
    targets: set[PurePosixPath] = set()
    for m in spec.mounts:
        t = m.target
        if not t.is_absolute() or ".." in t.parts or t == PurePosixPath("/"):
            raise SandboxRefused(f"invalid mount target {t}")
        if t in targets:
            raise SandboxRefused(f"duplicate mount target {t}")
        targets.add(t)
        for text in (str(m.source), str(t)):
            if UNSAFE_MOUNT_CHARS & set(text):
                raise SandboxRefused(f"mount path contains unsupported characters: {text!r}")
        if not m.source.exists():
            raise SandboxRefused(f"mount source does not exist: {m.source}")
    for key, value in spec.labels.items():
        if not LABEL_KEY_RE.match(key) or "\n" in value:
            raise SandboxRefused(f"invalid label {key!r}")
    r = spec.resources
    if r.cpus <= 0 or r.memory_mb < 64 or r.pids < 16:
        raise SandboxRefused(f"resources out of range: {r}")
    if spec.network.mode == "provider_only":
        if not spec.network.allowed_hosts:
            raise SandboxRefused("provider_only network requires at least one allowed host")
        for host in spec.network.allowed_hosts:
            if not HOST_RE.match(host):
                raise SandboxRefused(f"invalid allowed host {host!r} (lowercase names, no ports)")
    elif spec.network.mode != "none":
        raise SandboxRefused(f"unknown network mode {spec.network.mode!r}")


def container_name(spec: SandboxSpec) -> str:
    """Unique container name derived from ``spec.name``."""
    return f"weave-{spec.name}-{secrets.token_hex(4)}"


def sandbox_labels(spec: SandboxSpec, name: str, role: str) -> dict[str, str]:
    labels = {"weave.managed": "true", "weave.sandbox": name, "weave.role": role}
    for key, value in spec.labels.items():
        labels[key if key.startswith("weave.") else f"weave.{key}"] = value
    return labels


def mount_arg(m: Mount) -> str:
    arg = f"type=bind,source={m.source.resolve()},target={m.target}"
    return arg + ",readonly" if m.read_only else arg


def identity_mounts(options: SandboxOptions, directory: Path) -> list[Mount]:
    """Read-only ``/etc/passwd`` and ``/etc/group`` that name the sandbox user ``agent``.

    Needed only when the user is not the image's own: programs such as PostgreSQL's ``initdb``
    refuse to run under a uid that has no passwd entry.
    """
    if (options.uid, options.gid) == (IMAGE_UID, IMAGE_GID):
        return []
    directory.mkdir(parents=True, exist_ok=True)
    passwd, group = directory / "passwd", directory / "group"
    passwd.write_text(
        "root:x:0:0:root:/root:/bin/bash\n"
        f"agent:x:{options.uid}:{options.gid}::{options.home}:/bin/bash\n"
    )
    group.write_text(f"root:x:0:\nagent:x:{options.gid}:\n")
    for path in (passwd, group):
        path.chmod(0o644)
    return [
        Mount(passwd, PurePosixPath("/etc/passwd")),
        Mount(group, PurePosixPath("/etc/group")),
    ]


def build_run_argv(
    spec: SandboxSpec,
    *,
    name: str,
    options: SandboxOptions,
    proxy: ProxyEndpoint | None = None,
    identity: Sequence[Mount] = (),
    docker: str = "docker",
) -> list[str]:
    """The full ``docker run`` command line. Contains credential *names* only, never values."""
    if (spec.network.mode == "provider_only") != (proxy is not None):
        raise ValueError("a proxy endpoint is required exactly when network mode is provider_only")
    r = spec.resources
    argv = [docker, "run", "--rm", "--pull", "never", "--name", name, "--hostname", "sandbox"]
    for key, value in sorted(sandbox_labels(spec, name, "agent").items()):
        argv += ["--label", f"{key}={value}"]
    argv += [
        "--cpus", f"{r.cpus:g}",
        "--memory", f"{r.memory_mb}m",
        "--memory-swap", f"{r.memory_mb}m",
        "--pids-limit", str(r.pids),
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", options.user,
        "--read-only",
        "--tmpfs", f"/tmp:rw,exec,nosuid,nodev,size={options.tmp_size}",
        "--tmpfs",
        f"{options.home}:rw,exec,nosuid,nodev,size={options.home_size},"
        f"uid={options.uid},gid={options.gid},mode=0700",
        "--tmpfs", "/dev/mqueue:ro,nosuid,nodev,noexec,size=4k",
        "--ipc", "none",
    ]  # fmt: skip
    if options.init:
        argv.append("--init")
    argv += ["--network", "none" if proxy is None else proxy.network]
    for m in (*identity, *spec.mounts):
        argv += ["--mount", mount_arg(m)]
    argv += ["--workdir", str(spec.workdir)]
    env = {"HOME": str(options.home), **dict(spec.env)}
    if proxy is not None:
        env.update(proxy.env())
    for key, value in env.items():
        argv += ["--env", f"{key}={value}"]
    for cred in spec.credential_env:
        argv += ["--env", cred]  # value comes from the docker CLI's own environment
    argv.append(spec.image)
    argv += list(spec.argv)
    return argv


# --------------------------------------------------------------------------------------------
# Docker CLI helpers
# --------------------------------------------------------------------------------------------


@dataclass
class DockerCli:
    binary: str = "docker"

    def run(
        self, *args: str, check: bool = True, timeout: float = 120.0
    ) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [self.binary, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
        if check and proc.returncode != 0:
            raise RuntimeError(
                f"docker {' '.join(args[:3])} failed ({proc.returncode}): {proc.stderr.strip()}"
            )
        return proc

    def available(self) -> bool:
        try:
            return (
                self.run("version", "--format", "{{.Server.Version}}", check=False).returncode == 0
            )
        except (OSError, subprocess.TimeoutExpired):
            return False

    def image_info(self, image: str) -> ImageInfo | None:
        proc = self.run(
            "image", "inspect", "--format", "{{.Id}}\n{{json .RepoDigests}}", image, check=False
        )
        if proc.returncode != 0:
            return None
        image_id, _, digests = proc.stdout.strip().partition("\n")
        try:
            parsed = json.loads(digests) if digests else []
        except json.JSONDecodeError:
            parsed = []
        return ImageInfo(id=image_id.strip(), repo_digests=tuple(parsed or ()))


# --------------------------------------------------------------------------------------------
# Egress proxy (provider_only)
# --------------------------------------------------------------------------------------------


@dataclass
class EgressProxy:
    """Per-sandbox internal network plus allowlisting proxy container.

    The agent joins only ``network`` (created with ``--internal``: no route out). The proxy joins
    both that network and ``options.egress_network``. Decisions go to ``log_dir/decisions.jsonl``.
    """

    cli: DockerCli
    sandbox: str
    allowed_hosts: tuple[str, ...]
    options: SandboxOptions
    log_dir: Path
    labels: Mapping[str, str]
    network: str = field(init=False)
    container: str = field(init=False)
    _created_network: bool = field(init=False, default=False)
    _torn_down: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        self.network = f"{self.sandbox}-int"
        self.container = f"{self.sandbox}-proxy"

    @property
    def log_file(self) -> Path:
        return self.log_dir / PROXY_LOG_FILE

    @property
    def endpoint(self) -> ProxyEndpoint:
        return ProxyEndpoint(host=self.container, port=PROXY_PORT, network=self.network)

    def proxy_argv(self) -> list[str]:
        argv = ["run", "-d", "--rm", "--pull", "never", "--name", self.container]
        for key, value in sorted(self.labels.items()):
            argv += ["--label", f"{key}={value}"]
        argv += [
            "--network", self.options.egress_network,
            "--user", self.options.user,
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--cpus", "0.5",
            "--memory", "128m",
            "--pids-limit", "128",
            "--mount", f"type=bind,source={self.log_dir.resolve()},target={PROXY_LOG_TARGET}",
            self.options.proxy_image,
            "--listen", f"0.0.0.0:{PROXY_PORT}",
            "--log", str(PROXY_LOG_TARGET / PROXY_LOG_FILE),
        ]  # fmt: skip
        for port in self.options.proxy_allowed_ports:
            argv += ["--allowed-port", str(port)]
        for host in self.allowed_hosts:
            argv += ["--allow", host]
        return argv

    def setup(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_file.touch()
        if self.cli.run("network", "inspect", self.network, check=False).returncode != 0:
            label_args = [
                a for k, v in sorted(self.labels.items()) for a in ("--label", f"{k}={v}")
            ]
            self.cli.run("network", "create", "--internal", *label_args, self.network)
            self._created_network = True
        self.cli.run(*self.proxy_argv())
        self.cli.run("network", "connect", self.network, self.container)
        self._wait_ready()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.options.proxy_ready_timeout_s
        while time.monotonic() < deadline:
            logs = self.cli.run("logs", self.container, check=False)
            if '"event": "listening"' in logs.stdout + logs.stderr:
                return
            if logs.returncode != 0:
                break
            time.sleep(0.1)
        raise RuntimeError(f"egress proxy {self.container} did not become ready")

    def teardown(self) -> list[dict[str, Any]]:
        """Remove the proxy and network (idempotent). Returns the proxy's decision records."""
        if not self._torn_down:
            self._torn_down = True
            self.cli.run("rm", "-f", self.container, check=False)
            for _ in range(50):
                proc = self.cli.run("network", "rm", self.network, check=False)
                if proc.returncode == 0 or "not found" in proc.stderr.lower():
                    break
                time.sleep(0.1)
        return read_decisions(self.log_file)


def read_decisions(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def audit_egress(audit: AuditLog, sandbox: str, decisions: Sequence[Mapping[str, Any]]) -> None:
    """One ``egress_denied`` record per denial, plus a summary of allowed tunnels."""
    allowed: Counter[str] = Counter()
    denied = 0
    for d in decisions:
        if d.get("event") != "decision":
            continue
        if d.get("allowed") and not d.get("upstream_error"):
            allowed[str(d.get("target"))] += 1
            continue
        denied += 1
        audit.write(
            "egress_denied" if not d.get("allowed") else "egress_error",
            sandbox,
            method=d.get("method"),
            target=d.get("target"),
            reason=d.get("reason"),
            client=d.get("client"),
            proxy_ts=d.get("ts"),
        )
    audit.write("egress_summary", sandbox, allowed=dict(allowed), denied=denied)


# --------------------------------------------------------------------------------------------
# Runner and process
# --------------------------------------------------------------------------------------------


class DockerSandboxProcess:
    """A running sandbox. Read ``stdout_lines`` (or drain stdout) before ``wait`` on chatty
    processes: stdout is a pipe and a full pipe blocks the container."""

    def __init__(
        self,
        *,
        name: str,
        popen: subprocess.Popen[str],
        audit: AuditLog,
        stderr_file: IO[bytes],
        cli: DockerCli,
        egress: EgressProxy | None,
        options: SandboxOptions,
    ) -> None:
        self.name = name
        self._popen = popen
        self._audit = audit
        self._stderr_file = stderr_file
        self._cli = cli
        self._egress = egress
        self._options = options
        self._started = time.monotonic()
        self._lock = threading.Lock()
        self._kill_reason: str | None = None
        self._exit_code: int | None = None
        self._finalized = False
        self._paused = False

    @property
    def exit_code(self) -> int | None:
        return self._exit_code

    @property
    def kill_reason(self) -> str | None:
        return self._kill_reason

    def stdout_lines(self) -> Iterator[str]:
        stream = self._popen.stdout
        if stream is None:
            return
        for line in stream:
            yield line.rstrip("\n")
        self.wait()

    def wait(self, timeout: float | None = None) -> int | None:
        try:
            code = self._popen.wait(timeout)
        except subprocess.TimeoutExpired:
            return None
        self._finalize(code)
        return code

    def pause(self) -> bool:
        """Freeze every process in the container (``docker pause``), e.g. for a consistent
        snapshot. Returns True only if the container is now paused; call :meth:`unpause` after."""
        with self._lock:
            if self._finalized or self._popen.poll() is not None:
                return False
            ok = self._cli.run("pause", self.name, check=False, timeout=30).returncode == 0
            self._paused = ok
            return ok

    def unpause(self) -> None:
        """Resume after :meth:`pause` (no-op if not paused)."""
        with self._lock:
            if self._paused:
                self._cli.run("unpause", self.name, check=False, timeout=30)
                self._paused = False

    def run_inside(self, argv: Sequence[str], timeout: float) -> str | None:
        """Run a command in the container next to the agent (``docker exec``), as the same user.
        Returns its stdout, or ``None`` if it could not run or finish: the container is paused,
        exited, or not created yet, or the time is up. The agent's own streams are not involved."""
        if self._popen.poll() is not None:
            return None
        try:
            proc = subprocess.run(
                [self._cli.binary, "exec", self.name, *argv],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return proc.stdout.decode("utf-8", "replace") if proc.returncode == 0 else None

    def kill(self, reason: str) -> None:
        self.unpause()  # a frozen container cannot handle signals
        with self._lock:
            already = self._finalized or self._popen.poll() is not None
            if self._kill_reason is None:
                self._kill_reason = reason
            self._audit.write("kill", self.name, reason=reason, already_exited=already)
            if already:
                return
        deadline = time.monotonic() + self._options.kill_grace_s
        while time.monotonic() < deadline and self._popen.poll() is None:
            # Fails with "No such container" if docker run has not created it yet; retry.
            if self._cli.run("kill", self.name, check=False).returncode == 0:
                break
            time.sleep(0.2)
        try:
            self._popen.wait(self._options.kill_grace_s)
        except subprocess.TimeoutExpired:
            self._cli.run("rm", "-f", self.name, check=False)
            self._popen.kill()

    def close(self) -> None:
        """Kill if still running, then finalize (exit record, egress teardown)."""
        if self._popen.poll() is None:
            self.kill("closed")
        self.wait()

    def __enter__(self) -> DockerSandboxProcess:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _finalize(self, code: int) -> None:
        with self._lock:
            if self._finalized:
                return
            self._finalized = True
            self._exit_code = code
        duration = time.monotonic() - self._started
        self._stderr_file.close()
        self._cli.run("rm", "-f", self.name, check=False)
        if self._egress is not None:
            decisions = self._egress.teardown()
            audit_egress(self._audit, self.name, decisions)
        self._audit.write(
            "exit",
            self.name,
            exit_code=code,
            duration_s=round(duration, 3),
            killed=self._kill_reason is not None,
            kill_reason=self._kill_reason,
        )


class DockerSandboxRunner:
    """``SandboxRunner`` backed by the Docker CLI.

    ``forbidden`` lists host paths that must never be mounted into this runner's sandboxes:
    the environment's grader-only paths (``hidden/``, ``reference/``, ``mutants/``), every other
    agent's working copy, and the run directory. Docker daemon sockets are always forbidden: the
    well-known ones (:func:`docker_socket_paths`) from construction, and the active CLI context's
    endpoint (:func:`context_socket_paths`) from the first launch on.
    """

    def __init__(
        self,
        forbidden: Sequence[Path] = (),
        *,
        options: SandboxOptions | None = None,
        docker: str = "docker",
        host_env: Mapping[str, str] | None = None,
    ) -> None:
        self._host_env = host_env
        self.forbidden: tuple[Path, ...] = (*docker_socket_paths(self.host_env), *forbidden)
        self.options = options or SandboxOptions()
        self.cli = DockerCli(docker)
        self._context_sockets: tuple[Path, ...] | None = None

    @property
    def host_env(self) -> Mapping[str, str]:
        return os.environ if self._host_env is None else self._host_env

    def forbidden_roots(self) -> tuple[Path, ...]:
        """``forbidden`` plus the active Docker context's socket (looked up once, then cached)."""
        if self._context_sockets is None:
            self._context_sockets = context_socket_paths(self.cli)
        extra = [p for p in self._context_sockets if p not in self.forbidden]
        return (*self.forbidden, *extra)

    def _refuse(self, audit: AuditLog, spec: SandboxSpec, reason: str) -> SandboxRefused:
        audit.write("refused", spec.name, reason=reason, image=spec.image)
        return SandboxRefused(reason)

    def preflight(self, spec: SandboxSpec, audit: AuditLog) -> dict[str, str]:
        """Checks that need no Docker. Returns the credential values to pass to the docker CLI."""
        try:
            validate_spec(spec)
        except SandboxRefused as exc:
            raise self._refuse(audit, spec, str(exc)) from exc
        try:
            check_mounts(spec.mounts, self.forbidden_roots())
        except MountViolation as exc:
            raise self._refuse(audit, spec, f"mount violation: {exc}") from exc
        creds: dict[str, str] = {}
        missing = [c for c in spec.credential_env if not self.host_env.get(c)]
        if missing:
            raise self._refuse(audit, spec, f"credential(s) not set on host: {', '.join(missing)}")
        for c in spec.credential_env:
            creds[c] = self.host_env[c]
        return creds

    def start(
        self, spec: SandboxSpec, *, audit_log: Path, stderr_log: Path
    ) -> DockerSandboxProcess:
        secret_values = [self.host_env.get(c, "") for c in spec.credential_env]
        audit = AuditLog(audit_log, secrets=secret_values)
        creds = self.preflight(spec, audit)

        try:
            image = self.cli.image_info(spec.image)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise self._refuse(audit, spec, f"docker CLI unavailable: {exc}") from exc
        if image is None:
            raise self._refuse(audit, spec, f"image {spec.image} not found locally; build it first")

        name = container_name(spec)
        identity = identity_mounts(self.options, audit_log.parent / "identity" / name)
        egress: EgressProxy | None = None
        if spec.network.mode == "provider_only":
            egress = EgressProxy(
                cli=self.cli,
                sandbox=name,
                allowed_hosts=tuple(spec.network.allowed_hosts),
                options=self.options,
                log_dir=audit_log.parent / "egress" / name,
                labels=sandbox_labels(spec, name, "egress-proxy"),
            )
            try:
                if self.cli.image_info(self.options.proxy_image) is None:
                    raise RuntimeError(f"proxy image {self.options.proxy_image} not found locally")
                egress.setup()
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                egress.teardown()
                raise self._refuse(audit, spec, f"egress proxy setup failed: {exc}") from exc

        argv = build_run_argv(
            spec,
            name=name,
            options=self.options,
            proxy=egress.endpoint if egress else None,
            identity=identity,
            docker=self.cli.binary,
        )
        audit.write(
            "launch",
            name,
            spec_name=spec.name,
            argv=argv,
            image=spec.image,
            image_id=image.id,
            image_repo_digests=list(image.repo_digests),
            mounts=[
                {
                    "source": str(m.source.resolve()),
                    "target": str(m.target),
                    "read_only": m.read_only,
                }
                for m in spec.mounts
            ],
            network={
                "mode": spec.network.mode,
                "allowed_hosts": list(spec.network.allowed_hosts),
                "internal_network": egress.network if egress else None,
                "proxy": egress.container if egress else None,
                "proxy_image": self.options.proxy_image if egress else None,
            },
            resources={
                "cpus": spec.resources.cpus,
                "memory_mb": spec.resources.memory_mb,
                "pids": spec.resources.pids,
            },
            user=self.options.user,
            credential_env=list(spec.credential_env),
            forbidden_roots=[str(p) for p in self.forbidden_roots()],
        )
        stderr_log.parent.mkdir(parents=True, exist_ok=True)
        stderr_file = stderr_log.open("ab")
        try:
            popen = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr_file,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env={**os.environ, **creds},
            )
        except OSError as exc:
            stderr_file.close()
            if egress is not None:
                egress.teardown()
            raise self._refuse(audit, spec, f"failed to exec docker: {exc}") from exc
        return DockerSandboxProcess(
            name=name,
            popen=popen,
            audit=audit,
            stderr_file=stderr_file,
            cli=self.cli,
            egress=egress,
            options=self.options,
        )
