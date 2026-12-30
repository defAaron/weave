"""Session test helpers: a small fixture environment, a config builder, run-dir checks, and a
local-process runner (``LocalRunner``) that executes the scripted agent on the host so the
supervisor logic can be tested without Docker. Docker-marked tests use the real runner."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from weave_contracts.generated.run_manifest_schema import RunBudgets, RunConfiguration
from weave_contracts.models import EnvironmentRef
from weave_contracts.schemas import validate
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.layout import AgentLayout, RunLayout
from weave_core.sandbox.base import SandboxRefused, SandboxSpec
from weave_core.sandbox.docker import ImageInfo
from weave_core.session import AgentSpec, EnvironmentInput, SessionConfig
from weave_core.trace.reader import read_trace

CONTENT_HASH = "sha256:" + "ab" * 32
FAKE_IMAGE = ImageInfo(id="sha256:" + "cd" * 32)
TEST_LABELS = {"weave.test": "session", "weave.test-session": os.environ["WEAVE_TEST_SESSION"]}


def fake_image_info(_image: str) -> ImageInfo | None:
    return FAKE_IMAGE


@pytest.fixture
def env_dir(tmp_path: Path) -> Path:
    env = tmp_path / "env"
    repo = env / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "shared.ts").write_text("export const shared = 1;\n")
    (repo / "README.md").write_text("session fixture\n")
    (env / "hidden").mkdir()
    (env / "hidden" / "secret.txt").write_text("hidden-secret\n")
    (env / "reference").mkdir()
    (env / "mutants").mkdir()
    return env


def environment(env_dir: Path) -> EnvironmentInput:
    return EnvironmentInput(
        repo_dir=env_dir / "repo",
        ref=EnvironmentRef(id="fixture-env", version="0.1.0", content_hash=CONTENT_HASH),
        grader_only=(env_dir / "hidden", env_dir / "reference", env_dir / "mutants"),
        root=env_dir,
    )


def write_program(path: Path, steps: Sequence[Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"steps": list(steps)}))
    return path


def make_config(
    tmp_path: Path,
    env_dir: Path,
    programs: Mapping[str, Sequence[Any]],
    *,
    run_id: str = "run-session",
    per_agent: Mapping[str, Any] | None = None,
    total: Mapping[str, Any] | None = None,
    adapters: Mapping[str, ScriptedAdapter] | None = None,
    **overrides: Any,
) -> SessionConfig:
    agents = [
        AgentSpec(
            agent_id=agent_id,
            role=agent_id,
            adapter=(adapters or {}).get(agent_id, ScriptedAdapter()),
            model="scripted",
            prompt_file=write_program(tmp_path / "programs" / agent_id / "program.json", steps),
        )
        for agent_id, steps in programs.items()
    ]
    kwargs: dict[str, Any] = {
        "run_id": run_id,
        "environment": environment(env_dir),
        "agents": agents,
        "configuration": RunConfiguration.model_validate(
            {
                "id": "baseline-b",
                "agents": "subtasks",
                "toggles": {
                    "shared_context": False,
                    "detection": "off",
                    "interventions": "off",
                    "integration_validation": False,
                },
            }
        ),
        "budgets": RunBudgets.model_validate(
            {
                "per_agent": dict(per_agent or {}),
                "total": dict(total or {}),
                "equivalence": "total",
            }
        ),
        "runs_dir": tmp_path / "runs",
        "work_root": tmp_path / "work",
        "labels": TEST_LABELS,
        "snapshot_interval_s": 0.5,
        "fsync": False,
    }
    kwargs.update(overrides)
    return SessionConfig(**kwargs)


# -- run-dir checks ------------------------------------------------------------------------------


def trace_events(agent: AgentLayout) -> list[dict[str, Any]]:
    """Every line validated against the trace-event schema, plus the reader's seq/id checks."""
    lines = agent.trace.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    for record in records:
        validate("trace-event", record)
    assert len(list(read_trace(agent.trace, allow_partial_tail=False))) == len(records)
    return records


def snapshot_records(agent: AgentLayout) -> list[dict[str, Any]]:
    if not agent.snapshots.exists():
        return []
    return [json.loads(x) for x in agent.snapshots.read_text().splitlines() if x]


def git(*args: str, cwd: Path | None = None) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True
    ).stdout


def exported_snapshot_refs(layout: RunLayout, agent_id: str) -> dict[int, str]:
    out = git(
        f"--git-dir={layout.repo}",
        "for-each-ref",
        "--format=%(refname) %(objectname)",
        f"refs/agents/{agent_id}/snapshots/",
    )
    refs: dict[int, str] = {}
    for line in out.splitlines():
        name, sha = line.split()
        refs[int(name.rsplit("/", 1)[1])] = sha
    return refs


def checkout_base(layout: RunLayout, dest: Path) -> Path:
    """Extract the base commit of the run repository into ``dest`` (a plain directory)."""
    dest.mkdir(parents=True)
    archive = subprocess.run(
        ["git", f"--git-dir={layout.repo}", "archive", "--format=tar", "refs/heads/main"],
        capture_output=True,
        check=True,
    ).stdout
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive, check=True)
    return dest


def apply_patch(tree: Path, patch: Path) -> None:
    if patch.read_text():
        git("init", "-q", cwd=tree)
        git("apply", "--check", str(patch), cwd=tree)
        git("apply", str(patch), cwd=tree)


def writable_entries(root: Path) -> list[Path]:
    bits = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames]:
            p = Path(dirpath) / name
            if not p.is_symlink() and p.lstat().st_mode & bits:
                out.append(p)
    return out


def restore_writable(root: Path) -> None:
    if not root.exists():
        return
    os.chmod(root, 0o755)
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames]:
            p = Path(dirpath) / name
            if not p.is_symlink():
                os.chmod(p, stat.S_IMODE(p.lstat().st_mode) | stat.S_IWUSR | stat.S_IXUSR)


@pytest.fixture(autouse=True)
def _writable_runs(tmp_path: Path) -> Iterator[None]:
    """Finalized runs are read-only; make them deletable for pytest's tmp cleanup."""
    yield
    restore_writable(tmp_path / "runs")


# -- local-process runner (no Docker) --------------------------------------------------------------


class LocalProcess:
    """Runs the sandbox argv on the host with sandbox paths mapped back to their mount sources.
    Not isolated at all: used only to test session supervision without Docker."""

    def __init__(self, argv: list[str], cwd: Path, stderr: Path, env: Mapping[str, str]) -> None:
        self._stderr = stderr.open("ab")
        self._popen = subprocess.Popen(
            argv,
            cwd=cwd,
            env={**os.environ, **env},
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            stdin=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
        self.killed: list[str] = []
        self.pauses = 0

    def stdout_lines(self) -> Iterator[str]:
        assert self._popen.stdout is not None
        for line in self._popen.stdout:
            yield line.rstrip("\n")
        self.wait()

    def wait(self, timeout: float | None = None) -> int | None:
        try:
            return self._popen.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def kill(self, reason: str) -> None:
        self.killed.append(reason)
        if self._popen.poll() is None:
            os.killpg(self._popen.pid, signal.SIGKILL)
            self._popen.wait(10)

    def pause(self) -> bool:
        if self._popen.poll() is not None:
            return False
        os.killpg(self._popen.pid, signal.SIGSTOP)
        self.pauses += 1
        return True

    def unpause(self) -> None:
        if self._popen.poll() is None:
            os.killpg(self._popen.pid, signal.SIGCONT)

    def run_inside(self, argv: Sequence[str], timeout: float) -> str | None:
        return None

    def close(self) -> None:
        if self._popen.poll() is None:
            self.kill("closed")
        self._popen.wait()
        if self._popen.stdout is not None:
            self._popen.stdout.close()
        self._stderr.close()


@dataclass
class LocalRunner:
    forbidden: Sequence[Path]
    refuse_for: set[str] = field(default_factory=set)
    started: list[SandboxSpec] = field(default_factory=list)
    procs: list[LocalProcess] = field(default_factory=list)

    def start(self, spec: SandboxSpec, *, audit_log: Path, stderr_log: Path) -> LocalProcess:
        self.started.append(spec)
        if spec.labels["agent"] in self.refuse_for:
            raise SandboxRefused("refused by test runner")
        by_target = {m.target: m.source for m in spec.mounts}

        def on_host(arg: str) -> str:
            path = PurePosixPath(arg)
            for target, source in by_target.items():
                if path == target or target in path.parents:
                    return str(source / path.relative_to(target))
            return arg

        argv = [on_host(arg) for arg in spec.argv]
        env = {name: on_host(value) for name, value in spec.env.items()}
        if argv and argv[0] == "python3":
            argv[0] = sys.executable
        audit_log.parent.mkdir(parents=True, exist_ok=True)
        audit_log.write_text(json.dumps({"event": "launch", "local": True}) + "\n")
        proc = LocalProcess(argv, by_target[PurePosixPath("/workspace")], stderr_log, env)
        self.procs.append(proc)
        return proc


@dataclass
class LocalRunnerFactory:
    refuse_for: set[str] = field(default_factory=set)
    runners: list[LocalRunner] = field(default_factory=list)

    def __call__(self, forbidden: Sequence[Path]) -> LocalRunner:
        runner = LocalRunner(forbidden, refuse_for=self.refuse_for)
        self.runners.append(runner)
        return runner

    def by_agent(self) -> dict[str, LocalRunner]:
        out: dict[str, LocalRunner] = {}
        for runner in self.runners:
            for spec in runner.started:
                out[spec.labels["agent"]] = runner
        return out
