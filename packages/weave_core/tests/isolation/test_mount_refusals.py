"""The runner refuses, before Docker is touched, any spec that would expose a forbidden path.

Forbidden roots are what the session passes: the environment's grader-only paths, every other
agent's clone and input, and the run directory (plus the Docker socket, always). A mount of any of
them, of anything inside them, or of any parent of them is refused and audited.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import pytest

from weave_core.sandbox.audit import AuditLog, read_audit
from weave_core.sandbox.base import Mount, MountViolation, SandboxRefused
from weave_core.sandbox.docker import (
    DockerCli,
    DockerSandboxRunner,
    context_socket_paths,
    docker_socket_paths,
)

from .conftest import World

EXTRA = PurePosixPath("/weave/extra")


def _host_docker_socket(_: World) -> Path:
    """This host's real daemon socket (e.g. ``~/.docker/run/docker.sock`` on Docker Desktop)."""
    candidates = [*docker_socket_paths(os.environ), *context_socket_paths(DockerCli())]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    pytest.skip("no Docker socket on this host")


def _docker_socket_dir(world: World) -> Path:
    return _host_docker_socket(world).parent


def _symlink_to_hidden(world: World) -> Path:
    link = world.root / "innocent-looking"
    link.symlink_to(world.env / "hidden")
    return link


CASES: dict[str, Callable[[World], Path]] = {
    "hidden dir": lambda w: w.env / "hidden",
    "hidden file": lambda w: w.env / "hidden" / "secret.txt",
    "hidden subdir": lambda w: w.env / "hidden" / "grader",
    "reference": lambda w: w.env / "reference",
    "mutants file": lambda w: w.env / "mutants" / "m1.patch",
    "environment root (parent)": lambda w: w.env,
    "tmp root (grandparent)": lambda w: w.root,
    "symlink to hidden": _symlink_to_hidden,
    "other agent's clone": lambda w: w.copies["beta"].path,
    "file in other agent's clone": lambda w: w.copies["beta"].path / "beta-only.txt",
    "other agent's input": lambda w: w.inputs["beta"],
    "run directory": lambda w: w.layout.root,
    "own trace directory": lambda w: w.layout.agent("alpha").root,
    "run repository": lambda w: w.layout.repo,
    "docker socket": _host_docker_socket,
    "docker socket directory": _docker_socket_dir,
}


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("read_only", [True, False])
def test_runner_refuses_forbidden_mount(world: World, case: str, read_only: bool) -> None:
    source = CASES[case](world)
    spec = world.spec(
        "alpha", [], mounts=[*world.mounts("alpha"), Mount(source, EXTRA, read_only=read_only)]
    )
    audit = world.layout.agent("alpha").audit
    with pytest.raises(SandboxRefused, match="mount violation") as info:
        world.runner("alpha").start(spec, audit_log=audit, stderr_log=audit.with_name("err.log"))
    assert isinstance(info.value.__cause__, MountViolation)
    (record,) = read_audit(audit)
    assert record["event"] == "refused" and "mount violation" in record["reason"]


def test_own_mounts_pass_the_same_checks(world: World) -> None:
    for agent in ("alpha", "beta"):
        runner = world.runner(agent)
        runner.preflight(world.spec(agent, []), _null_audit(world, agent))


def test_hidden_path_reached_through_a_bind_mount_alias_is_refused(world: World) -> None:
    """A forbidden root given via a symlinked alias still matches the resolved mount source."""
    alias = world.root / "env-alias"
    alias.symlink_to(world.env)
    runner = DockerSandboxRunner([alias / "hidden"])
    spec = world.spec("alpha", [], mounts=[Mount(world.env / "hidden" / "grader", EXTRA)])
    with pytest.raises(SandboxRefused, match="mount violation"):
        runner.preflight(spec, _null_audit(world, "alpha"))


def _null_audit(world: World, agent: str) -> AuditLog:
    return AuditLog(world.root / f"{agent}-preflight.jsonl")
