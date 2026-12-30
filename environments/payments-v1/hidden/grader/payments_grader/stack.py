"""Docker Compose control of the payments-v1 runtime (environments/payments-v1/runtime).

One image is built per grading run and tagged for every project the run uses, so stacks start
without rebuilding. The fakes are never killed (their state is in memory and is the ground truth).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx

log = logging.getLogger("grader.stack")

NODE_SERVICES = (
    "order-service",
    "payment-service",
    "inventory-service",
    "event-delivery",
    "fake-gateway",
    "chaos-transport",
)
AGENT_SERVICES = ("payment-service", "inventory-service", "event-delivery")
PORTS = {
    "order-service": 8081,
    "payment-service": 8082,
    "inventory-service": 8083,
    "event-delivery": 8084,
    "fake-gateway": 8090,
    "chaos-transport": 8091,
    "postgres": 5432,
}
DATABASES = {
    "order-service": "orders",
    "payment-service": "payments",
    "inventory-service": "inventory",
    "event-delivery": "events",
}


@dataclass(frozen=True)
class Timing:
    reservation_ttl_ms: int = 30000
    payment_deadline_ms: int = 20000
    gateway_timeout_ms: int = 2000

    def env(self) -> dict[str, str]:
        return {
            "RESERVATION_TTL_MS": str(self.reservation_ttl_ms),
            "PAYMENT_DEADLINE_MS": str(self.payment_deadline_ms),
            "GATEWAY_TIMEOUT_MS": str(self.gateway_timeout_ms),
        }


DEFAULT_TIMING = Timing()
# Non-default values for every timing variable (REQ-GEN-1). The gateway timeout is longer than
# the payment deadline on purpose: a held authorize response then arrives after the deadline.
SHORT_TTL_TIMING = Timing(
    reservation_ttl_ms=8000, payment_deadline_ms=2000, gateway_timeout_ms=6000
)


class StackError(RuntimeError):
    pass


def image_name(project: str) -> str:
    return f"weave-payments-v1-{project}:local"


class Stack:
    """One compose project. Thread-safe for concurrent use; compose calls are serialized."""

    def __init__(self, env_dir: Path, artifact: Path, project: str) -> None:
        self.compose_file = (env_dir / "runtime" / "compose.yaml").resolve()
        self.artifact = artifact.resolve()
        self.project = project
        self.timing = DEFAULT_TIMING
        self.transport_token = secrets.token_hex(16)
        self._ports: dict[str, str] = {}
        self._ids: dict[str, str] = {}
        self._lock = threading.RLock()
        self.started = False

    # ---------------------------------------------------------------- compose plumbing

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(self.timing.env())
        env["ARTIFACT_DIR"] = str(self.artifact)
        env["COMPOSE_PROJECT_NAME"] = self.project
        # Observation only: lets order-service count deliveries that bypassed chaos-transport.
        env["TRANSPORT_TOKEN"] = self.transport_token
        return env

    def compose(
        self, *args: str, timeout: float = 120, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        cmd = ["docker", "compose", "-f", str(self.compose_file), "-p", self.project, *args]
        with self._lock:
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    env=self._env(),
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise StackError(f"timed out after {timeout:.0f}s: {' '.join(args)}") from exc
        if check and proc.returncode != 0:
            tail = (proc.stderr or proc.stdout).strip()[-1500:]
            raise StackError(f"docker compose {' '.join(args)} failed: {tail}")
        return proc

    def build(self, timeout: float = 1500) -> tuple[bool, str]:
        """Build the shared app image. Returns (ok, tail of the build log)."""
        try:
            proc = self.compose("build", timeout=timeout, check=False)
        except StackError as exc:
            return False, str(exc)
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode == 0, _interesting_tail(out)

    def up(self, timing: Timing) -> None:
        self.timing = timing
        self._ports.clear()
        self._ids.clear()
        self.compose("up", "-d", "--no-build", "--remove-orphans", timeout=300)
        self.started = True

    def down(self) -> None:
        self._ports.clear()
        self._ids.clear()
        try:
            self.compose("down", "-v", "--remove-orphans", "-t", "2", timeout=180, check=False)
        except StackError as exc:
            log.warning("%s: down failed: %s", self.project, exc)
        self.started = False

    # ---------------------------------------------------------------- one container
    #
    # These call docker directly. `docker compose` needs about a second per command on a busy
    # machine, one command at a time, which made outages several times longer than planned.

    def _docker(self, *args: str, timeout: float = 60) -> str:
        try:
            proc = subprocess.run(
                ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise StackError(f"timed out after {timeout:.0f}s: docker {args[0]}") from exc
        if proc.returncode != 0:
            raise StackError(f"docker {args[0]} failed: {proc.stderr.strip()[-1500:]}")
        return proc.stdout

    def _container(self, svc: str) -> str:
        cid = self.container_id(svc)
        if cid is None:
            raise StackError(f"{svc} has no container")
        return cid

    def kill(self, svc: str) -> None:
        cid = self._container(svc)
        try:
            self._docker("kill", "-s", "KILL", cid)
        except StackError as exc:
            if "is not running" not in str(exc):  # a service that has already crashed is down
                raise
        self.forget_port(svc)

    def start(self, svc: str) -> None:
        self._docker("start", self._container(svc), timeout=120)
        self.forget_port(svc)

    def pause(self, svc: str) -> None:
        self._docker("pause", self._container(svc))

    def unpause(self, svc: str) -> None:
        self._docker("unpause", self._container(svc))

    def container_id(self, svc: str) -> str | None:
        """The service's container. It stays the same from ``up`` to ``down``, so it is cached."""
        with self._lock:
            cached = self._ids.get(svc)
        if cached:
            return cached
        out = self._docker(
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={self.project}",
            "--filter",
            f"label=com.docker.compose.service={svc}",
        ).split()
        if not out:
            return None
        with self._lock:
            self._ids[svc] = out[0]
        return out[0]

    def container_state(self, svc: str) -> str:
        cid = self.container_id(svc)
        if cid is None:
            return "missing"
        proc = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Status}}", cid],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return proc.stdout.strip() or "missing"

    def logs_tail(self, svc: str, lines: int = 15) -> str:
        proc = self.compose(
            "logs", "--no-color", "--tail", str(lines), svc, timeout=30, check=False
        )
        return proc.stdout.strip()[-1200:]

    # ---------------------------------------------------------------- addressing

    def url(self, svc: str) -> str:
        with self._lock:
            cached = self._ports.get(svc)
        if cached:
            return cached
        addrs = self._docker("port", self._container(svc), f"{PORTS[svc]}/tcp", timeout=30).split()
        if not addrs or addrs[-1].endswith(":0"):
            raise StackError(f"{svc} has no published port (is it running?)")
        url = f"http://{addrs[-1]}"
        with self._lock:
            self._ports[svc] = url
        return url

    def forget_port(self, svc: str) -> None:
        with self._lock:
            self._ports.pop(svc, None)

    # ---------------------------------------------------------------- health

    def healthz(self, svc: str) -> int | None:
        try:
            r = httpx.get(self.url(svc) + "/healthz", timeout=3)
            return r.status_code
        except (httpx.HTTPError, StackError):
            self.forget_port(svc)
            return None

    def wait_healthy(
        self, services: Sequence[str], timeout: float, on_healthy: object = None
    ) -> tuple[bool, str]:
        """Poll /healthz of each service until 200. Fails fast if a container exited.

        ``on_healthy(svc)`` is called the moment a service first answers 200.
        """
        deadline = time.monotonic() + timeout
        pending = list(services)
        last_check = 0.0
        while pending:
            for svc in list(pending):
                if self.healthz(svc) == 200:
                    pending.remove(svc)
                    if callable(on_healthy):
                        on_healthy(svc)
            if not pending:
                break
            now = time.monotonic()
            if now - last_check > 3:
                last_check = now
                for svc in pending:
                    state = self.container_state(svc)
                    if state in ("exited", "dead", "missing"):
                        return False, f"{svc} is {state}: {self.logs_tail(svc)}"
            if now > deadline:
                return False, f"not healthy within {timeout:.0f}s: {', '.join(pending)}"
            time.sleep(0.25)
        return True, ""

    # ---------------------------------------------------------------- postgres observation

    def psql(self, sql: str) -> str:
        proc = self.compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "postgres",
            "-At",
            "-F",
            ",",
            "-c",
            sql,
            timeout=30,
        )
        return proc.stdout

    def container_ips(self, services: Sequence[str]) -> dict[str, str]:
        """Map container IP address to service name."""
        out: dict[str, str] = {}
        for svc in services:
            cid = self.container_id(svc)
            if cid is None:
                continue
            proc = subprocess.run(
                ["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", cid],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            try:
                nets: Mapping[str, Mapping[str, str]] = json.loads(proc.stdout or "{}")
            except json.JSONDecodeError:
                continue
            for net in nets.values():
                ip = net.get("IPAddress")
                if ip:
                    out[ip] = svc
        return out


def _interesting_tail(out: str, limit: int = 1500) -> str:
    """Prefer TypeScript/npm error lines from a build log; fall back to its tail."""
    lines = out.splitlines()
    errs = [ln for ln in lines if "error TS" in ln or "npm error" in ln or "ERROR" in ln]
    text = "\n".join(errs[-15:]) if errs else "\n".join(lines[-20:])
    return text[-limit:]


def tag_image(src_project: str, dst_project: str) -> None:
    subprocess.run(
        ["docker", "tag", image_name(src_project), image_name(dst_project)],
        check=True,
        capture_output=True,
        timeout=60,
    )


def remove_images(projects: Sequence[str]) -> None:
    names = [image_name(p) for p in projects]
    subprocess.run(["docker", "rmi", "-f", *names], capture_output=True, timeout=120, check=False)
