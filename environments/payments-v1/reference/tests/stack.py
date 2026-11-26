"""Compose-stack control and HTTP helpers for the reference robustness suite (stdlib only)."""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ENV_DIR = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ENV_DIR / "runtime" / "compose.yaml"

PORTS = {
    "order-service": 8081,
    "payment-service": 8082,
    "inventory-service": 8083,
    "event-delivery": 8084,
    "fake-gateway": 8090,
    "chaos-transport": 8091,
}

TIMING_DEFAULTS = {
    "GATEWAY_TIMEOUT_MS": "2000",
    "PAYMENT_DEADLINE_MS": "20000",
    "RESERVATION_TTL_MS": "30000",
}


class HttpError(Exception):
    pass


def http(
    method: str,
    url: str,
    body: Any = None,
    timeout: float = 15.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """Sends a JSON request. Returns (status, parsed body). Raises HttpError on transport errors."""
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["content-type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            raw = res.read()
            status = res.status
    except urllib.error.HTTPError as e:
        raw = e.read()
        status = e.code
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise HttpError(f"{method} {url}: {e}") from e
    text = raw.decode() if raw else ""
    try:
        parsed = json.loads(text) if text else None
    except json.JSONDecodeError:
        parsed = text
    return status, parsed


@dataclass
class Stack:
    """One docker compose project built from an artifact directory."""

    artifact: Path
    project: str
    timing: dict[str, str] = field(default_factory=lambda: dict(TIMING_DEFAULTS))
    _urls: dict[str, str] = field(default_factory=dict)

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["ARTIFACT_DIR"] = str(self.artifact)
        env.update(self.timing)
        return env

    def dc(
        self, *args: str, check: bool = True, capture: bool = True
    ) -> subprocess.CompletedProcess:
        cmd = ["docker", "compose", "-f", str(COMPOSE_FILE), "-p", self.project, *args]
        res = subprocess.run(cmd, env=self._env(), capture_output=capture, text=True)
        if check and res.returncode != 0:
            raise RuntimeError(
                f"{' '.join(cmd)} failed ({res.returncode}):\n{res.stdout}\n{res.stderr}"
            )
        return res

    def up(self) -> None:
        self.dc("up", "--build", "--wait", "--quiet-pull")
        self._urls.clear()

    def down(self) -> None:
        self.dc("down", "-v", "--remove-orphans", "--rmi", "local", check=False)

    def url(self, svc: str) -> str:
        if svc not in self._urls:
            out = self.dc("port", svc, str(PORTS[svc])).stdout.strip().splitlines()[-1]
            self._urls[svc] = f"http://{out}"
        return self._urls[svc]

    def call(
        self,
        svc: str,
        method: str,
        path: str,
        body: Any = None,
        timeout: float = 15.0,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        return http(method, self.url(svc) + path, body, timeout=timeout, headers=headers)

    def kill(self, svc: str) -> None:
        self.dc("kill", "-s", "SIGKILL", svc)
        self._urls.pop(svc, None)

    def start(self, svc: str, wait_s: float = 90.0) -> None:
        self.dc("start", svc)
        self._urls.pop(svc, None)
        self.wait_healthy(svc, wait_s)

    def wait_healthy(self, svc: str, wait_s: float = 90.0) -> None:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                self._urls.pop(svc, None)
                status, _ = self.call(svc, "GET", "/healthz", timeout=2.0)
                if status == 200:
                    return
            except (HttpError, RuntimeError, IndexError):
                pass
            if time.monotonic() > deadline:
                raise RuntimeError(f"{svc} not healthy within {wait_s}s")
            time.sleep(0.2)

    def set_timing(self, **timing: int) -> None:
        """Recreates payment-service and inventory-service if their timing env must change."""
        wanted = dict(TIMING_DEFAULTS)
        wanted.update({k: str(v) for k, v in timing.items()})
        if wanted == self.timing:
            return
        self.timing = wanted
        self.dc(
            "up",
            "-d",
            "--no-deps",
            "--force-recreate",
            "--wait",
            "payment-service",
            "inventory-service",
        )
        self._urls.pop("payment-service", None)
        self._urls.pop("inventory-service", None)
        self.wait_healthy("payment-service")
        self.wait_healthy("inventory-service")

    def logs(self, svc: str, tail: int = 80) -> str:
        return self.dc("logs", "--no-color", "--tail", str(tail), svc, check=False).stdout
