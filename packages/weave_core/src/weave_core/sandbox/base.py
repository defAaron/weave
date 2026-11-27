"""Sandbox runner interface. Git worktrees isolate source; all execution isolation is here.

Rules (docs/ARCHITECTURE.md § Boundaries and isolation):
- Only the agent's own working copy is mounted read-write; inputs and support files read-only.
- No mount source may lie inside a grader-only path (hidden/, reference/, mutants/) or another
  agent's working copy. ``check_mounts`` enforces this before every launch.
- Network is ``none`` or ``provider_only`` (egress only to allowlisted provider hosts via a proxy).
- The only secret is the model credential, injected by name from the host environment.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol


@dataclass(frozen=True)
class Mount:
    source: Path
    target: PurePosixPath
    read_only: bool = True


@dataclass(frozen=True)
class NetworkPolicy:
    mode: Literal["none", "provider_only"] = "none"
    allowed_hosts: Sequence[str] = ()


@dataclass(frozen=True)
class Resources:
    cpus: float = 2.0
    memory_mb: int = 4096
    pids: int = 512


@dataclass(frozen=True)
class SandboxSpec:
    name: str
    image: str
    argv: Sequence[str]
    workdir: PurePosixPath
    mounts: Sequence[Mount]
    env: Mapping[str, str] = field(default_factory=dict)
    credential_env: Sequence[str] = ()
    network: NetworkPolicy = field(default_factory=NetworkPolicy)
    resources: Resources = field(default_factory=Resources)
    labels: Mapping[str, str] = field(default_factory=dict)


class MountViolation(ValueError):
    """A mount would expose a forbidden path to the sandbox."""


class SandboxRefused(RuntimeError):
    """The runner refused to start a sandbox (unsafe mount, missing credential, invalid spec).

    A refusal is always recorded in the audit log before it is raised. For mount violations the
    original ``MountViolation`` is the ``__cause__``.
    """


def check_mounts(mounts: Sequence[Mount], forbidden: Sequence[Path]) -> None:
    """Raise ``MountViolation`` if any mount source overlaps a forbidden path (either direction)."""
    roots = [f.resolve() for f in forbidden]
    for m in mounts:
        src = m.source.resolve()
        for root in roots:
            if src == root or root in src.parents or src in root.parents:
                raise MountViolation(f"mount {src} -> {m.target} overlaps forbidden path {root}")


class SandboxProcess(Protocol):
    def stdout_lines(self) -> Iterator[str]:
        """Yield stdout lines as they arrive until the process exits."""
        ...

    def wait(self, timeout: float | None = None) -> int | None:
        """Exit code, or None if still running after ``timeout`` seconds."""
        ...

    def kill(self, reason: str) -> None: ...


class SandboxRunner(Protocol):
    def start(self, spec: SandboxSpec, *, audit_log: Path, stderr_log: Path) -> SandboxProcess: ...
