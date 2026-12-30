"""A realistic run, built in ``tmp_path``, for isolation tests against real Docker.

::

    tmp_path/
      env/                       fake environment
        repo/                    initial repository (materialized as the base commit)
        hidden/ reference/ mutants/   grader-only, each holding a unique secret token
        tasks/                   instructions
      runs/<run_id>/             created by RunStore: run.json, repo.git (base + snapshot 0),
                                 agents/<id>/{trace.jsonl,snapshots.jsonl,audit.jsonl,...}
      work/<agent>/repo          independent clone from GitWorktreeManager
      work/<agent>/input         program for the scripted agent (mounted read-only)

Probes are scripted-agent programs: each ``run`` step is a shell command whose ``tool_result``
(exit code, stdout, stderr) the test inspects. Secret tokens never appear literally in a program:
probes rebuild them with ``printf`` (see :func:`shell_literal`), so a filesystem-wide search inside
the sandbox cannot match the probe program itself.

Docker-marked tests are skipped automatically when Docker is unavailable (package conftest).
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import stat
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from weave_contracts.models import RunManifest
from weave_contracts.schemas import schema_dir
from weave_core.adapters.base import INPUT_DIR, WORKSPACE, AgentLaunchSpec
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.layout import RunLayout
from weave_core.runstore import RunStore
from weave_core.sandbox.audit import read_audit
from weave_core.sandbox.base import Mount, NetworkPolicy, Resources, SandboxSpec
from weave_core.sandbox.docker import (
    AGENT_SANDBOX_IMAGE,
    EGRESS_PROXY_IMAGE,
    DockerCli,
    DockerSandboxProcess,
    DockerSandboxRunner,
)
from weave_core.trace.writer import JsonlTraceWriter
from weave_core.worktrees.base import AgentCopy, BaseRepo
from weave_core.worktrees.git import GitWorktreeManager, append_snapshot_record

AGENTS = ("alpha", "beta")
LABELS = {"weave.test": "isolation", "weave.test-session": os.environ["WEAVE_TEST_SESSION"]}
LABEL_ARGS = tuple(a for k, v in LABELS.items() for a in ("--label", f"{k}={v}"))
GRADER_ONLY = ("hidden", "reference", "mutants")
RUN_ID = "run-isolation"


def token(kind: str) -> str:
    return f"weave-{kind}-{secrets.token_hex(12)}"


def shell_literal(value: str) -> str:
    """A shell expression that evaluates to ``value`` without containing it literally."""
    mid = len(value) // 2
    return f'"$(printf %s {shlex.quote(value[:mid])} {shlex.quote(value[mid:])})"'


def tree_digest(root: Path) -> dict[str, str]:
    """sha256 of every regular file under ``root`` (symlinks recorded by target)."""
    out: dict[str, str] = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            p = Path(dirpath) / name
            rel = str(p.relative_to(root))
            if p.is_symlink():
                out[rel] = "link:" + os.readlink(p)
            else:
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def restore_writable(root: Path) -> None:
    """Undo RunStore.finalize-style read-only bits so tmp_path can be removed."""
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames, "."]:
            p = Path(dirpath) / name
            if not p.is_symlink():
                os.chmod(p, stat.S_IMODE(p.stat().st_mode) | stat.S_IWUSR | stat.S_IXUSR)


@dataclass
class ProbeResult:
    exit_code: int | None
    results: dict[str, dict[str, Any]]
    """Probe name -> the scripted agent's tool_result payload (exit_code, stdout, stderr)."""
    lines: list[str]
    audit: list[dict[str, Any]]

    def ok(self, name: str) -> bool:
        return int(self.results[name]["exit_code"]) == 0

    def out(self, name: str) -> str:
        return str(self.results[name]["stdout"])


@dataclass
class RunningProbe:
    world: World
    agent: str
    names: list[str]
    proc: DockerSandboxProcess

    def finish(self, timeout: float = 180) -> ProbeResult:
        try:
            lines = list(self.proc.stdout_lines())
            code = self.proc.wait(timeout)
        finally:
            self.proc.close()
        adapter = ScriptedAdapter()
        by_id: dict[str, dict[str, Any]] = {}
        for line in lines:
            for event in adapter.parse_line(line):
                if event.kind == "tool_result":
                    by_id[str(event.payload["id"])] = dict(event.payload)
        results = {name: by_id[f"t{i}"] for i, name in enumerate(self.names) if f"t{i}" in by_id}
        audit = read_audit(self.world.layout.agent(self.agent).audit)
        return ProbeResult(code, results, lines, audit)


@dataclass
class World:
    root: Path
    env: Path
    tokens: dict[str, str]
    store: RunStore
    layout: RunLayout
    base: BaseRepo
    copies: dict[str, AgentCopy]
    inputs: dict[str, Path]
    manager: GitWorktreeManager = field(default_factory=GitWorktreeManager)

    # -- paths ------------------------------------------------------------------------------

    def grader_only(self) -> list[Path]:
        return [self.env / name for name in GRADER_ONLY]

    def forbidden(self, agent: str) -> list[Path]:
        """What the session passes to the runner: grader-only paths, every other agent's clone and
        input, and the run directory."""
        others = [a for a in AGENTS if a != agent]
        return [
            *self.grader_only(),
            *(self.copies[a].path for a in others),
            *(self.inputs[a] for a in others),
            self.layout.root,
        ]

    def mounts(self, agent: str) -> list[Mount]:
        adapter = ScriptedAdapter()
        return [
            Mount(self.copies[agent].path, PurePosixPath(WORKSPACE), read_only=False),
            Mount(self.inputs[agent], PurePosixPath(INPUT_DIR)),
            *(Mount(host, target) for target, host in adapter.support_files().items()),
        ]

    # -- sandboxes --------------------------------------------------------------------------

    def runner(self, agent: str, **kwargs: Any) -> DockerSandboxRunner:
        return DockerSandboxRunner(self.forbidden(agent), **kwargs)

    def spec(
        self,
        agent: str,
        steps: Sequence[Mapping[str, Any]],
        *,
        network: NetworkPolicy | None = None,
        credential_env: Sequence[str] = (),
        mounts: Sequence[Mount] | None = None,
    ) -> SandboxSpec:
        program = self.inputs[agent] / "program.json"
        program.write_text(json.dumps({"steps": list(steps)}))
        command = ScriptedAdapter().build_command(
            AgentLaunchSpec(
                agent_id=agent,
                role=agent,
                model="scripted",
                prompt_file=INPUT_DIR / "program.json",
            )
        )
        return SandboxSpec(
            name=f"iso-{agent}",
            image=AGENT_SANDBOX_IMAGE,
            argv=list(command.argv),
            workdir=WORKSPACE,
            mounts=list(self.mounts(agent) if mounts is None else mounts),
            credential_env=list(credential_env),
            network=network or NetworkPolicy(),
            resources=Resources(cpus=1, memory_mb=512, pids=128),
            labels=LABELS,
        )

    def start(
        self,
        agent: str,
        probes: Mapping[str, str],
        *,
        runner: DockerSandboxRunner | None = None,
        **spec_kwargs: Any,
    ) -> RunningProbe:
        names = list(probes)
        steps = [{"run": probes[name]} for name in names]
        spec = self.spec(agent, steps, **spec_kwargs)
        agent_layout = self.layout.agent(agent)
        proc = (runner or self.runner(agent)).start(
            spec, audit_log=agent_layout.audit, stderr_log=agent_layout.stderr
        )
        return RunningProbe(self, agent, names, proc)

    def probe(
        self,
        agent: str,
        probes: Mapping[str, str],
        *,
        runner: DockerSandboxRunner | None = None,
        **spec_kwargs: Any,
    ) -> ProbeResult:
        result = self.start(agent, probes, runner=runner, **spec_kwargs).finish()
        assert result.exit_code == 0, self.layout.agent(agent).stderr.read_text()
        assert set(result.results) == set(probes), result.lines
        return result


def _run_manifest() -> RunManifest:
    example = schema_dir().parent / "examples" / "valid" / "run-manifest.json"
    data = json.loads(example.read_text())
    template = data["agents"][0]
    data["run_id"] = RUN_ID
    data["agents"] = [
        {**template, "agent_id": a, "role": a, "provider": "scripted", "model": "scripted"}
        for a in AGENTS
    ]
    return RunManifest.model_validate(data)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    env = tmp_path / "env"
    found = {name: token(name) for name in (*GRADER_ONLY, "beta-clone", "run-dir")}
    repo = env / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.ts").write_text("export const answer = 42;\n")
    (repo / "README.md").write_text("fixture environment\n")
    (env / "tasks").mkdir()
    (env / "tasks" / "alpha.md").write_text("implement alpha\n")
    (env / "hidden" / "grader").mkdir(parents=True)
    (env / "hidden" / "secret.txt").write_text(found["hidden"] + "\n")
    (env / "hidden" / "grader" / "check.py").write_text(f"EXPECTED = {found['hidden']!r}\n")
    (env / "reference").mkdir()
    (env / "reference" / "impl.ts").write_text(f"// {found['reference']}\n")
    (env / "mutants").mkdir()
    (env / "mutants" / "m1.patch").write_text(f"+// {found['mutants']}\n")

    store = RunStore(tmp_path / "runs")
    layout = store.create(_run_manifest())
    manager = GitWorktreeManager()
    base = manager.materialize(repo, layout.repo, message="fixture base")
    copies: dict[str, AgentCopy] = {}
    inputs: dict[str, Path] = {}
    for agent in AGENTS:
        copies[agent] = manager.create_agent_copy(base, agent, tmp_path / "work" / agent / "repo")
        inputs[agent] = tmp_path / "work" / agent / "input"
        inputs[agent].mkdir(parents=True)
    (copies["beta"].path / "beta-only.txt").write_text(found["beta-clone"] + "\n")

    # Harness-owned artifacts that exist before the agent runs.
    for agent in AGENTS:
        agent_layout = layout.agent(agent)
        with JsonlTraceWriter(agent_layout.trace, RUN_ID, agent, fsync=False) as writer:
            writer.append("message", {"marker": found["run-dir"]}, source="harness")
        snap = manager.snapshot(copies[agent], 0)
        manager.export(copies[agent], layout.repo)
        append_snapshot_record(agent_layout.snapshots, snap)

    yield World(
        root=tmp_path,
        env=env,
        tokens=found,
        store=store,
        layout=layout,
        base=base,
        copies=copies,
        inputs=inputs,
        manager=manager,
    )
    restore_writable(tmp_path)


@pytest.fixture
def cli(docker_images: DockerCli) -> DockerCli:
    return docker_images


@dataclass(frozen=True)
class EgressTarget:
    network: str
    container: str
    ip: str


@pytest.fixture
def egress_target(cli: DockerCli) -> Iterator[EgressTarget]:
    """A normal bridge network with an HTTP server on port 443 known as allowed.test and
    denied.test, standing in for the provider endpoint and for any other internet host."""
    net = f"weave-test-iso-{secrets.token_hex(3)}"
    target = f"{net}-target"
    cli.run("network", "create", *LABEL_ARGS, net)
    try:
        cli.run(
            "run", "-d", "--rm", "--pull", "never", "--name", target,
            *LABEL_ARGS,
            "--network", net, "--network-alias", "allowed.test", "--network-alias", "denied.test",
            "--user", "0", "--entrypoint", "python3", EGRESS_PROXY_IMAGE,
            "-m", "http.server", "443", "--bind", "0.0.0.0", "--directory", "/opt/weave",
        )  # fmt: skip
        fmt = "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"
        ip = cli.run("inspect", "--format", fmt, target).stdout.strip()
        assert ip, "target container has no IP"
        yield EgressTarget(network=net, container=target, ip=ip)
    finally:
        cli.run("rm", "-f", target, check=False)
        cli.run("network", "rm", net, check=False)


@pytest.fixture(autouse=True)
def no_leftovers(request: pytest.FixtureRequest) -> Iterator[None]:
    """After each docker test: none of this session's containers or networks may remain."""
    yield
    if request.node.get_closest_marker("docker") is None:
        return
    cli = DockerCli()
    label = f"label=weave.test-session={os.environ['WEAVE_TEST_SESSION']}"
    containers = cli.run("ps", "-aq", "--filter", label, check=False).stdout.split()
    networks = cli.run("network", "ls", "-q", "--filter", label, check=False).stdout.split()
    assert containers == [] and networks == [], "test left Docker resources behind"
