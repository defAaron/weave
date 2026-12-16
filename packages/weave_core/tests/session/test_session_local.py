"""Session construction and supervision without Docker.

Spec construction and preflight are pure. Supervision (budgets, timeouts, snapshots, startup
failures, stop, harness crash) runs with ``LocalRunner``, which executes the scripted agent on the
host: no isolation, but the same session code paths as with Docker.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from weave_contracts.models import EnvironmentRef
from weave_contracts.schemas import validate
from weave_core.adapters.claude_code import SETTING_FLAGS, ClaudeCodeAdapter
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.layout import RunLayout
from weave_core.sandbox.base import MountViolation, NetworkPolicy, check_mounts
from weave_core.session import (
    AgentSpec,
    EnvironmentInput,
    Session,
    SessionError,
    base_commit_message,
    build_sandbox_spec,
    forbidden_roots,
    termination_for_exit,
)
from weave_core.worktrees.base import AgentCopy, Snapshot
from weave_core.worktrees.git import GitWorktreeManager

from .conftest import (
    CONTENT_HASH,
    LocalRunnerFactory,
    apply_patch,
    checkout_base,
    environment,
    exported_snapshot_refs,
    fake_image_info,
    make_config,
    snapshot_records,
    trace_events,
    writable_entries,
    write_program,
)

WRITE_ALPHA = [
    {"message": "alpha starting"},
    {"usage": {"input_tokens": 10, "output_tokens": 5}},
    {"write": {"path": "src/alpha.ts", "content": "export const alpha = 1;\n"}},
    {"sleep": 0.8},
    {"run": "echo more >> src/alpha.ts"},
    {"usage": {"input_tokens": 3, "output_tokens": 2}},
]
WRITE_BETA = [
    {"write": {"path": "src/beta.ts", "content": "export const beta = 2;\n"}},
    {"run": "rm README.md"},
    {"usage": {"input_tokens": 7, "output_tokens": 1}},
]


def _session(config: Any, factory: LocalRunnerFactory | None = None, **kw: Any) -> Session:
    return Session(
        config, runner_factory=factory or LocalRunnerFactory(), image_info=fake_image_info, **kw
    )


# -- pure construction ---------------------------------------------------------------------------


def test_build_sandbox_spec_mounts_network_and_labels(tmp_path: Path) -> None:
    prompt = write_program(tmp_path / "p" / "program.json", [])
    agent = AgentSpec("alpha", "payment", ScriptedAdapter(), "scripted", prompt)
    spec = build_sandbox_spec(
        agent,
        run_id="run-x",
        clone=tmp_path / "clone",
        input_dir=tmp_path / "input",
        image="img:1",
        network=NetworkPolicy("provider_only", ["api.example.com"]),
        labels={"weave.test": "session"},
    )
    assert [(str(m.target), m.source, m.read_only) for m in spec.mounts] == [
        ("/workspace", tmp_path / "clone", False),
        ("/weave/input", tmp_path / "input", True),
        (
            "/weave/agent/scripted_agent.py",
            ScriptedAdapter().support_files()[PurePosixPath("/weave/agent/scripted_agent.py")],
            True,
        ),
    ]
    assert list(spec.argv) == [
        "python3",
        "/weave/agent/scripted_agent.py",
        "/weave/input/program.json",
    ]
    assert spec.workdir == PurePosixPath("/workspace")
    assert spec.credential_env == [] and dict(spec.env) == {}
    assert spec.network == NetworkPolicy("provider_only", ("api.example.com",))
    assert spec.labels == {"weave.test": "session", "run": "run-x", "agent": "alpha"}
    assert spec.image == "img:1" and spec.name == "alpha"


def test_manifest_records_the_settings_on_the_command_line(env_dir: Path, tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Do nothing.\n")
    extra = {"effort": "low", "autocompact_tokens": 100_000, "max_budget_usd": 0.25}
    claude = ClaudeCodeAdapter()
    config = make_config(tmp_path, env_dir, {"scripted": []})
    config = replace(
        config,
        agents=[
            *config.agents,
            AgentSpec("pinned", "impl", claude, "claude-haiku-5-5", prompt, None, 9, extra),
            AgentSpec("defaults", "impl", claude, "claude-haiku-5-5", prompt),
        ],
    )
    # Refused agents are never started on the host; the runner still records what it was given.
    factory = LocalRunnerFactory(refuse_for={"pinned", "defaults"})
    result = _session(config, factory).run()
    manifest = json.loads(result.layout.manifest.read_text())
    validate("run-manifest", manifest)
    recorded = {a["agent_id"]: a["provider_settings"] for a in manifest["agents"]}
    assert recorded["scripted"] == {}
    assert recorded["defaults"] == dict.fromkeys(SETTING_FLAGS)
    assert recorded["pinned"] == {**extra, "max_turns": 9}

    for agent_id in ("pinned", "defaults"):
        (launched,) = factory.by_agent()[agent_id].started
        argv = list(launched.argv)
        for name, flag in SETTING_FLAGS.items():
            value = recorded[agent_id][name]
            if value is None:
                assert flag not in argv
            else:
                assert argv[argv.index(flag) + 1] == str(value)


def test_invalid_agent_options_are_refused_in_preflight(env_dir: Path, tmp_path: Path) -> None:
    config = make_config(tmp_path, env_dir, {"alpha": []})
    bad = replace(config.agents[0], adapter=ClaudeCodeAdapter(), extra={"effort": "silly"})
    with pytest.raises(SessionError, match="effort"):
        _session(replace(config, agents=[bad])).run()
    assert not (tmp_path / "runs").exists()


def test_forbidden_roots_cover_grader_paths_others_and_run_dir(
    env_dir: Path, tmp_path: Path
) -> None:
    roots = forbidden_roots(
        environment(env_dir), tmp_path / "runs" / "r", [tmp_path / "w" / "beta" / "repo"]
    )
    assert set(roots) == {
        env_dir / "hidden",
        env_dir / "reference",
        env_dir / "mutants",
        tmp_path / "w" / "beta" / "repo",
        tmp_path / "runs" / "r",
    }


def test_environment_from_manifest_adds_default_grader_paths(env_dir: Path) -> None:
    from weave_contracts.models import EnvironmentManifest
    from weave_contracts.schemas import schema_dir

    example = schema_dir().parent / "examples" / "valid" / "environment-manifest.json"
    data = json.loads(example.read_text())
    data["grader_only_paths"] = ["hidden"]
    manifest = EnvironmentManifest.model_validate(data)
    with pytest.raises(ValueError, match="content hash"):
        EnvironmentInput.from_manifest(env_dir, manifest)
    env = EnvironmentInput.from_manifest(env_dir, manifest, content_hash=CONTENT_HASH)
    assert env.repo_dir == env_dir / "repo"
    assert env.ref == EnvironmentRef(id="example-env", version="0.1.0", content_hash=CONTENT_HASH)
    assert {p.name for p in env.forbidden()} == {"hidden", "reference", "mutants"}


def test_termination_for_exit() -> None:
    assert termination_for_exit(0) == "completed"
    assert termination_for_exit(125) == "environment_failure"
    assert termination_for_exit(1) == "error" and termination_for_exit(137) == "error"


def test_prepared_specs_and_forbidden_roots_isolate_agents(env_dir: Path, tmp_path: Path) -> None:
    """The specs the session really builds: each passes its own runner's mount check, and each
    agent's mounts are refused by every other agent's runner."""
    factory = LocalRunnerFactory(refuse_for={"alpha", "beta"})
    config = make_config(tmp_path, env_dir, {"alpha": [], "beta": []})
    result = _session(config, factory).run()
    runners = factory.by_agent()
    specs = {a: r.started[0] for a, r in runners.items()}
    layout = RunLayout.for_run(tmp_path / "runs", "run-session")
    for agent, runner in runners.items():
        other = "beta" if agent == "alpha" else "alpha"
        check_mounts(specs[agent].mounts, runner.forbidden)
        with pytest.raises(MountViolation):
            check_mounts(specs[other].mounts, runner.forbidden)
        for root in (env_dir / "hidden", env_dir / "reference", env_dir / "mutants", layout.root):
            assert root in runner.forbidden
        workspace = next(m for m in specs[agent].mounts if str(m.target) == "/workspace")
        assert workspace.source == tmp_path / "work" / "run-session" / agent / "repo"
        assert not workspace.read_only
        assert all(m.read_only for m in specs[agent].mounts if m is not workspace)
    # Refused starts: environment_failure for both, but a finalized run with traces and patches.
    assert result.outcome == "environment_failure"
    for agent in ("alpha", "beta"):
        assert result.agents[agent].termination_reason == "environment_failure"
        events = trace_events(layout.agent(agent))
        assert events[-1]["kind"] == "termination"
        assert events[-1]["payload"]["reason"] == "environment_failure"
        assert "exit_code" in events[-1]["unavailable"]
        assert any(e["payload"].get("error") == "sandbox_start_failed" for e in events)
        assert layout.agent(agent).final_patch.read_text() == ""


@pytest.mark.parametrize(
    "case",
    [
        "grader path inside repo",
        "work root inside run dir",
        "work root is environment",
        "missing prompt",
        "duplicate agent",
        "image missing",
        "bad run id",
    ],
)
def test_preflight_refuses_and_writes_nothing(env_dir: Path, tmp_path: Path, case: str) -> None:
    overrides: dict[str, Any] = {}
    env = environment(env_dir)
    image_info = fake_image_info
    programs: dict[str, list[Any]] = {"alpha": []}
    if case == "grader path inside repo":
        (env_dir / "repo" / "hidden").mkdir()
        overrides["environment"] = EnvironmentInput(
            repo_dir=env.repo_dir, ref=env.ref, grader_only=(env_dir / "repo" / "hidden",)
        )
    elif case == "work root inside run dir":
        overrides["work_root"] = tmp_path / "runs" / "run-session" / "work"
    elif case == "work root is environment":
        overrides["work_root"] = env_dir
    elif case == "bad run id":
        overrides["run_id"] = "Bad Run"
    config = make_config(tmp_path, env_dir, programs, **overrides)
    if case == "missing prompt":
        config.agents[0].prompt_file.unlink()
    elif case == "duplicate agent":
        config = make_config(tmp_path, env_dir, programs, agents=[*config.agents, *config.agents])
    elif case == "image missing":
        image_info = lambda _image: None  # noqa: E731
    with pytest.raises(SessionError):
        Session(config, runner_factory=LocalRunnerFactory(), image_info=image_info).run()
    assert not (tmp_path / "runs").exists() and not (tmp_path / "work").exists()


# -- supervision with the local runner -----------------------------------------------------------


def test_local_session_runs_two_agents(env_dir: Path, tmp_path: Path) -> None:
    forge = [
        {"run": "git -c user.name=a -c user.email=a@a commit -qam x --allow-empty"},
        {
            "run": "git update-ref refs/weave/snapshots/0 HEAD && "
            "git update-ref refs/weave/snapshots/9 HEAD"
        },
    ]
    config = make_config(tmp_path, env_dir, {"alpha": WRITE_ALPHA + forge, "beta": WRITE_BETA})
    result = _session(config).run()

    layout = result.layout
    assert result.outcome == "completed" and result.error is None
    manifest = json.loads(layout.manifest.read_text())
    assert manifest["outcome"] == "completed" and manifest["ended_at"]
    assert {a["agent_id"]: a["termination_reason"] for a in manifest["agents"]} == {
        "alpha": "completed",
        "beta": "completed",
    }
    assert layout.finalized_marker.exists() and writable_entries(layout.root) == []
    assert (layout.root / "capabilities" / "scripted.json").exists()
    for agent_id, expected in (("alpha", {"src/alpha.ts"}), ("beta", {"src/beta.ts", "README.md"})):
        agent = layout.agent(agent_id)
        res = result.agents[agent_id]
        assert res.termination_reason == "completed" and res.exit_code == 0
        records = snapshot_records(agent)
        assert [r["seq"] for r in records] == list(range(len(records)))
        # Authoritative: exported refs are exactly the harness's snapshots, never forged ones.
        assert exported_snapshot_refs(layout, agent_id) == {r["seq"]: r["commit"] for r in records}
        events = trace_events(agent)
        snaps = [e for e in events if e["kind"] == "snapshot"]
        assert [e["payload"]["commit"] for e in snaps] == [r["commit"] for r in records]
        assert snaps[-1]["payload"]["final"] is True
        assert set(snaps[-1]["payload"]["files_changed"]) == expected
        tree = checkout_base(layout, tmp_path / f"apply-{agent_id}")
        apply_patch(tree, agent.final_patch)
        assert not (tree / ("src/beta.ts" if agent_id == "alpha" else "src/alpha.ts")).exists()
    assert len(snapshot_records(layout.agent("alpha"))) >= 2  # periodic + final
    tree = tmp_path / "apply-alpha"
    assert (tree / "src" / "alpha.ts").read_text() == "export const alpha = 1;\nmore\n"
    assert not (tmp_path / "apply-beta" / "README.md").exists()
    alpha_events = trace_events(layout.agent("alpha"))
    term = alpha_events[-1]
    assert term["kind"] == "termination" and term["payload"]["reason"] == "completed"
    assert term["payload"]["budget"]["used"]["tokens"] == 20
    assert term["payload"]["budget"]["used"]["cost_usd"] is None
    kinds = {e["kind"] for e in alpha_events}
    assert {"instruction", "message", "usage", "tool_call", "tool_result", "snapshot"} <= kinds
    assert not (tmp_path / "work").exists()  # cleanup removed clones and inputs


@pytest.mark.parametrize(
    "per_agent, steps, dimension",
    [
        (
            {"tokens": 100},
            [{"usage": {"input_tokens": 60, "output_tokens": 0}}] * 2 + [{"sleep": 30}],
            "tokens",
        ),
        ({"tool_calls": 2}, [{"run": "true"}] * 3 + [{"sleep": 30}], "tool_calls"),
    ],
)
def test_local_budget_exhausted(
    env_dir: Path, tmp_path: Path, per_agent: dict[str, int], steps: list[Any], dimension: str
) -> None:
    config = make_config(tmp_path, env_dir, {"alpha": steps}, per_agent=per_agent)
    t0 = time.monotonic()
    result = _session(config).run()
    assert time.monotonic() - t0 < 20
    res = result.agents["alpha"]
    assert res.termination_reason == "budget_exhausted"
    assert res.violation is not None and res.violation.dimension == dimension
    assert res.violation.scope == "agent"
    assert result.outcome == "completed"
    term = trace_events(result.layout.agent("alpha"))[-1]
    assert term["payload"]["violation"]["dimension"] == dimension


def test_local_shared_total_stops_every_agent(env_dir: Path, tmp_path: Path) -> None:
    spender = [{"usage": {"input_tokens": 80, "output_tokens": 0}}, {"sleep": 0.3}] * 2 + [
        {"sleep": 30}
    ]
    config = make_config(
        tmp_path,
        env_dir,
        {"alpha": spender, "beta": [{"sleep": 30}]},
        total={"tokens": 100},
    )
    result = _session(config).run()
    for agent_id in ("alpha", "beta"):
        res = result.agents[agent_id]
        assert res.termination_reason == "budget_exhausted", agent_id
        assert res.violation is not None and res.violation.scope == "total"


def test_local_wall_clock_timeout(env_dir: Path, tmp_path: Path) -> None:
    config = make_config(
        tmp_path, env_dir, {"alpha": [{"sleep": 60}]}, per_agent={"wall_clock_s": 1}
    )
    t0 = time.monotonic()
    result = _session(config).run()
    assert time.monotonic() - t0 < 15
    assert result.agents["alpha"].termination_reason == "timeout"
    assert result.agents["alpha"].violation is not None
    assert result.agents["alpha"].violation.dimension == "wall_clock_s"


@pytest.mark.parametrize("policy", ["continue", "abort"])
def test_local_startup_failure_policy(env_dir: Path, tmp_path: Path, policy: str) -> None:
    beta = [{"sleep": 1.5}, {"write": {"path": "late.txt", "content": "x"}}]
    config = make_config(tmp_path, env_dir, {"alpha": [], "beta": beta}, on_startup_failure=policy)
    result = _session(config, LocalRunnerFactory(refuse_for={"alpha"})).run()
    assert result.outcome == "environment_failure"
    assert result.agents["alpha"].termination_reason == "environment_failure"
    expected = "completed" if policy == "continue" else "killed"
    assert result.agents["beta"].termination_reason == expected
    patch = result.layout.agent("beta").final_patch.read_text()
    assert ("late.txt" in patch) == (policy == "continue")


def test_local_stop_from_another_thread(env_dir: Path, tmp_path: Path) -> None:
    config = make_config(tmp_path, env_dir, {"alpha": [{"sleep": 30}], "beta": [{"sleep": 30}]})
    session = _session(config)
    threading.Timer(1.0, session.stop).start()
    result = session.run()
    assert {r.termination_reason for r in result.agents.values()} == {"killed"}
    assert result.outcome == "completed"


def test_local_pinned_commit_mismatch_is_environment_failure(env_dir: Path, tmp_path: Path) -> None:
    env = environment(env_dir)
    pinned = EnvironmentInput(
        repo_dir=env.repo_dir,
        ref=env.ref,
        grader_only=env.grader_only,
        root=env.root,
        expected_commit="0" * 40,
    )
    config = make_config(tmp_path, env_dir, {"alpha": []}, environment=pinned)
    factory = LocalRunnerFactory()
    result = _session(config, factory).run()
    assert result.outcome == "environment_failure"
    assert result.error is not None and "does not match pinned" in result.error
    assert result.agents["alpha"].termination_reason == "environment_failure"
    assert factory.runners == []  # nothing was launched
    events = trace_events(result.layout.agent("alpha"))
    assert events[-1]["payload"]["reason"] == "environment_failure"


def test_local_pinned_commit_match(env_dir: Path, tmp_path: Path) -> None:
    env = environment(env_dir)
    commit = (
        GitWorktreeManager()
        .materialize(env_dir / "repo", tmp_path / "probe.git", message=base_commit_message(env.ref))
        .commit
    )
    pinned = EnvironmentInput(
        repo_dir=env.repo_dir, ref=env.ref, grader_only=env.grader_only, expected_commit=commit
    )
    result = _session(make_config(tmp_path, env_dir, {"alpha": []}, environment=pinned)).run()
    assert result.outcome == "completed" and result.base_commit == commit


class _CrashingManager(GitWorktreeManager):
    """Raises KeyboardInterrupt on the first snapshot, as if the operator interrupted."""

    def __init__(self) -> None:
        self.crashed = False

    def snapshot(self, copy: AgentCopy, seq: int) -> Snapshot:
        if not self.crashed:
            self.crashed = True
            raise KeyboardInterrupt
        return super().snapshot(copy, seq)


def test_local_harness_interrupt_aborts_run(env_dir: Path, tmp_path: Path) -> None:
    config = make_config(tmp_path, env_dir, {"alpha": [{"sleep": 30}], "beta": [{"sleep": 30}]})
    factory = LocalRunnerFactory()
    session = _session(config, factory, worktrees=_CrashingManager())
    with pytest.raises(KeyboardInterrupt):
        session.run()
    layout = session.layout
    manifest = json.loads(layout.manifest.read_text())
    assert manifest["outcome"] == "aborted" and layout.finalized_marker.exists()
    assert {a["termination_reason"] for a in manifest["agents"]} == {"killed"}
    for runner in factory.runners:
        assert all(p.wait(0) is not None for p in runner.procs)
    for agent_id in ("alpha", "beta"):
        assert trace_events(layout.agent(agent_id))[-1]["kind"] == "termination"
    assert not (tmp_path / "work").exists()
    session.cleanup()  # idempotent


def test_cleanup_never_removes_preexisting_dirs(env_dir: Path, tmp_path: Path) -> None:
    work = tmp_path / "work" / "run-session"
    work.mkdir(parents=True)
    (work / "keep.txt").write_text("not ours")
    session = _session(make_config(tmp_path, env_dir, {"alpha": []}))
    with pytest.raises(SessionError, match="work directory already exists"):
        session.run()
    session.cleanup()
    assert (work / "keep.txt").exists()
