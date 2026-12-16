"""Session end to end against real Docker with the scripted provider (no model, no cost)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.models import EnvironmentRef
from weave_core.adapters.base import AgentLaunchSpec, LaunchCommand
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.sandbox.audit import read_audit
from weave_core.sandbox.docker import AGENT_SANDBOX_IMAGE, DockerCli
from weave_core.session import EnvironmentInput, Session, SessionResult

from .conftest import (
    CONTENT_HASH,
    apply_patch,
    checkout_base,
    exported_snapshot_refs,
    make_config,
    snapshot_records,
    trace_events,
    writable_entries,
)

pytestmark = pytest.mark.docker

REPO_ROOT = Path(__file__).resolve().parents[4]

ALPHA = [
    {"message": "alpha: implementing the producer"},
    {"usage": {"input_tokens": 120, "output_tokens": 30}},
    {"write": {"path": "src/producer.ts", "content": "export const produce = () => 1;\n"}},
    {"run": "cat src/shared.ts && ls -a"},
    {"sleep": 2.5},
    {"run": "printf 'export const extra = 2;\\n' >> src/producer.ts"},
    {"run": "git -c user.name=a -c user.email=a@a commit -qam wip --allow-empty"},
    {
        "run": "git update-ref refs/weave/snapshots/0 HEAD; "
        "git update-ref refs/weave/snapshots/42 HEAD"
    },
    {"usage": {"input_tokens": 10, "output_tokens": 5}},
]
BETA = [
    {"usage": {"input_tokens": 50, "output_tokens": 50}},
    {"write": {"path": "src/consumer.ts", "content": "export const consume = (x: number) => x;\n"}},
    {"run": "rm README.md"},
    {"sleep": 2.0},
    {"run": "id -u"},
]


def _run(config: Any) -> SessionResult:
    return Session(config).run()


def _no_leftovers(cli: DockerCli, run_id: str) -> None:
    label = f"label=weave.run={run_id}"
    assert cli.run("ps", "-aq", "--filter", label).stdout.split() == []
    assert cli.run("network", "ls", "-q", "--filter", label).stdout.split() == []


def test_two_agents_run_concurrently_end_to_end(
    docker_images: DockerCli, env_dir: Path, tmp_path: Path
) -> None:
    config = make_config(
        tmp_path,
        env_dir,
        {"alpha": ALPHA, "beta": BETA},
        per_agent={"tokens": 1000, "tool_calls": 20, "wall_clock_s": 120},
        total={"tokens": 2000},
    )
    t0 = time.monotonic()
    result = _run(config)
    elapsed = time.monotonic() - t0
    layout = result.layout

    assert result.outcome == "completed", result
    manifest = json.loads(layout.manifest.read_text())
    assert manifest["outcome"] == "completed" and manifest["ended_at"] is not None
    assert [a["termination_reason"] for a in manifest["agents"]] == ["completed", "completed"]
    image_id = docker_images.image_info(AGENT_SANDBOX_IMAGE)
    assert image_id is not None
    assert manifest["container_images"] == [{"name": AGENT_SANDBOX_IMAGE, "digest": image_id.id}]
    assert layout.finalized_marker.exists() and writable_entries(layout.root) == []

    expected_files = {"alpha": {"src/producer.ts"}, "beta": {"src/consumer.ts", "README.md"}}
    starts: dict[str, str] = {}
    ends: dict[str, str] = {}
    for agent_id, files in expected_files.items():
        agent = layout.agent(agent_id)
        res = result.agents[agent_id]
        assert res.termination_reason == "completed" and res.exit_code == 0

        events = trace_events(agent)
        assert events[0]["source"] == "harness"
        assert events[-1]["kind"] == "termination"
        assert events[-1]["payload"]["reason"] == "completed"
        assert events[-1]["payload"]["exit_code"] == 0
        kinds = [e["kind"] for e in events]
        # No error events: in particular no snapshot was skipped because a pause failed.
        assert "error" not in kinds, [e for e in events if e["kind"] == "error"]
        assert {"instruction", "usage", "tool_call", "tool_result", "snapshot"} <= set(kinds)
        usage = [e for e in events if e["kind"] == "usage"]
        assert all("cost_usd" in e["unavailable"] for e in usage)
        launch_ts = [e["ts"] for e in events if e["kind"] == "tool_call"]
        starts[agent_id], ends[agent_id] = launch_ts[0], launch_ts[-1]

        records = snapshot_records(agent)
        assert len(records) >= 2, records  # at least one periodic (paused) and the final
        assert [r["seq"] for r in records] == list(range(len(records)))
        assert exported_snapshot_refs(layout, agent_id) == {r["seq"]: r["commit"] for r in records}
        snaps = [e["payload"] for e in events if e["kind"] == "snapshot"]
        assert [s["commit"] for s in snaps] == [r["commit"] for r in records]
        assert snaps[-1]["final"] is True and set(snaps[-1]["files_changed"]) == files

        tree = checkout_base(layout, tmp_path / f"base-{agent_id}")
        apply_patch(tree, agent.final_patch)

        audit = read_audit(agent.audit)
        assert [r["event"] for r in audit] == ["launch", "exit"]
        launch = audit[0]
        assert launch["image_id"] == image_id.id and launch["network"]["mode"] == "none"
        mounts = {m["target"]: m for m in launch["mounts"]}
        assert set(mounts) == {"/workspace", "/weave/input", "/weave/agent/scripted_agent.py"}
        assert not mounts["/workspace"]["read_only"] and mounts["/weave/input"]["read_only"]
        other = "beta" if agent_id == "alpha" else "alpha"
        forbidden = set(launch["forbidden_roots"])
        assert str(tmp_path / "work" / "run-session" / other / "repo") in forbidden
        assert str(layout.root) in forbidden
        assert {str(env_dir / n) for n in ("hidden", "reference", "mutants")} <= forbidden
        assert audit[1]["exit_code"] == 0 and audit[1]["killed"] is False
        assert agent.stdout.read_text().count("\n") >= len(ALPHA if agent_id == "alpha" else BETA)

    assert (tmp_path / "base-alpha" / "src" / "producer.ts").read_text() == (
        "export const produce = () => 1;\nexport const extra = 2;\n"
    )
    assert not (tmp_path / "base-alpha" / "src" / "consumer.ts").exists()
    assert not (tmp_path / "base-beta" / "README.md").exists()
    # Concurrency: each agent started its tool calls before the other finished.
    assert starts["alpha"] < ends["beta"] and starts["beta"] < ends["alpha"]
    assert elapsed < 60
    assert not (tmp_path / "work").exists()
    _no_leftovers(docker_images, "run-session")


@pytest.mark.parametrize(
    "per_agent, steps, dimension",
    [
        (
            {"tokens": 100},
            [
                {"usage": {"input_tokens": 70, "output_tokens": 0}},
                {"usage": {"input_tokens": 70, "output_tokens": 0}},
                {"sleep": 60},
                {"write": {"path": "after-budget.txt", "content": "x"}},
            ],
            "tokens",
        ),
        (
            {"tool_calls": 2},
            [{"run": "true"}, {"run": "true"}, {"run": "true"}, {"sleep": 60}],
            "tool_calls",
        ),
    ],
)
def test_agent_over_budget_is_killed(
    docker_images: DockerCli,
    env_dir: Path,
    tmp_path: Path,
    per_agent: dict[str, int],
    steps: list[Any],
    dimension: str,
) -> None:
    config = make_config(tmp_path, env_dir, {"alpha": steps}, per_agent=per_agent)
    t0 = time.monotonic()
    result = _run(config)
    assert time.monotonic() - t0 < 45
    res = result.agents["alpha"]
    assert res.termination_reason == "budget_exhausted"
    assert res.violation is not None and res.violation.dimension == dimension
    assert res.exit_code is not None and res.exit_code != 0
    agent = result.layout.agent("alpha")
    term = trace_events(agent)[-1]
    assert term["payload"]["reason"] == "budget_exhausted"
    assert term["payload"]["violation"]["dimension"] == dimension
    audit = read_audit(agent.audit)
    kill = next(r for r in audit if r["event"] == "kill")
    assert kill["reason"].startswith(f"budget_exhausted: agent {dimension}")
    assert audit[-1]["event"] == "exit" and audit[-1]["killed"] is True
    assert "after-budget.txt" not in agent.final_patch.read_text()
    assert json.loads(result.layout.manifest.read_text())["agents"][0]["termination_reason"] == (
        "budget_exhausted"
    )
    _no_leftovers(docker_images, "run-session")


def test_wall_clock_timeout_kills_the_agent(
    docker_images: DockerCli, env_dir: Path, tmp_path: Path
) -> None:
    steps = [
        {"write": {"path": "started.txt", "content": "yes\n"}},
        {"sleep": 120},
        {"write": {"path": "never.txt", "content": "no\n"}},
    ]
    config = make_config(tmp_path, env_dir, {"alpha": steps}, per_agent={"wall_clock_s": 3})
    t0 = time.monotonic()
    result = _run(config)
    assert time.monotonic() - t0 < 40
    res = result.agents["alpha"]
    assert res.termination_reason == "timeout"
    assert res.violation is not None and res.violation.dimension == "wall_clock_s"
    patch = result.layout.agent("alpha").final_patch.read_text()
    assert "started.txt" in patch and "never.txt" not in patch
    assert len(res.snapshots) >= 2  # periodic snapshots while it slept, then the final one
    assert result.outcome == "completed"
    _no_leftovers(docker_images, "run-session")


def test_decision_log_concurrent_appends_from_three_containers(
    docker_images: DockerCli, env_dir: Path, tmp_path: Path
) -> None:
    """Real bind mount: no entry is lost or torn, the agents see each other's entries, and the file
    can be overwritten (which is detected) but not deleted or replaced."""
    count = 150
    padding = "x" * 200

    def steps(name: str) -> list[dict[str, str]]:
        # Every echo is a new process and a new open(O_APPEND), as with an agent's shell commands.
        return [
            {"run": 'echo "ready" >> "$WEAVE_DECISION_LOG"'},
            {
                "run": "for _ in $(seq 300); do"
                ' [ "$(grep -c ^ready "$WEAVE_DECISION_LOG")" -ge 3 ] && exit 0; sleep 0.1;'
                " done; exit 1"
            },
            {
                "run": f"for i in $(seq {count}); do"
                f' echo "{name} $i {padding}" >> "$WEAVE_DECISION_LOG"; done'
            },
            {"run": 'rm -f "$WEAVE_DECISION_LOG"; test -e "$WEAVE_DECISION_LOG"'},
            {
                "run": 'echo evil > /tmp/evil; mv -f /tmp/evil "$WEAVE_DECISION_LOG";'
                ' grep -q ^ready "$WEAVE_DECISION_LOG"'
            },
        ]

    names = ("alpha", "beta", "gamma")
    config = make_config(
        tmp_path, env_dir, {n: steps(n) for n in names}, run_id="run-log", decision_log=True
    )
    result = _run(config)
    assert result.outcome == "completed"
    for name in names:
        events = trace_events(result.layout.agent(name))
        codes = [e["payload"]["exit_code"] for e in events if e["kind"] == "tool_result"]
        assert codes == [0] * 5, name
    lines = result.layout.decision_log.read_text().splitlines()
    expected = {f"{n} {i} {padding}" for n in names for i in range(1, count + 1)}
    assert sorted(lines) == sorted([*expected, *["ready"] * 3])
    assert json.loads(result.layout.decision_log_record.read_text())["rewrites_detected"] == 0

    overwrite = [
        {"run": 'echo first >> "$WEAVE_DECISION_LOG"; sleep 5; echo gone > "$WEAVE_DECISION_LOG"'}
    ]
    config = make_config(
        tmp_path,
        env_dir,
        {"alpha": overwrite},
        run_id="run-log-2",
        decision_log=True,
        work_root=tmp_path / "work-2",
    )
    result = _run(config)
    assert result.layout.decision_log.read_text() == "gone\n"
    assert json.loads(result.layout.decision_log_record.read_text())["rewrites_detected"] == 1


class _NeedsMissingCredential(ScriptedAdapter):
    def build_command(self, spec: AgentLaunchSpec) -> LaunchCommand:
        command = super().build_command(spec)
        return LaunchCommand(argv=command.argv, credential_env=["WEAVE_SESSION_TEST_MISSING_KEY"])


def test_startup_failure_of_one_agent_lets_the_other_finish(
    docker_images: DockerCli, env_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WEAVE_SESSION_TEST_MISSING_KEY", raising=False)
    config = make_config(
        tmp_path,
        env_dir,
        {"alpha": [{"message": "never runs"}], "beta": BETA},
        adapters={"alpha": _NeedsMissingCredential()},
    )
    result = _run(config)
    assert result.outcome == "environment_failure"
    assert result.agents["alpha"].termination_reason == "environment_failure"
    assert result.agents["beta"].termination_reason == "completed"
    audit = read_audit(result.layout.agent("alpha").audit)
    assert [r["event"] for r in audit] == ["refused"]
    assert "WEAVE_SESSION_TEST_MISSING_KEY" in audit[0]["reason"]
    events = trace_events(result.layout.agent("alpha"))
    assert any(e["payload"].get("error") == "sandbox_start_failed" for e in events)
    assert json.loads(result.layout.manifest.read_text())["outcome"] == "environment_failure"
    _no_leftovers(docker_images, "run-session")


def test_real_payments_environment_repo(docker_images: DockerCli, tmp_path: Path) -> None:
    """Optional: the real environments/payments-v1/repo, when present on this branch."""
    env = REPO_ROOT / "environments" / "payments-v1"
    if not (env / "repo").is_dir():
        pytest.skip("environments/payments-v1 is not on this branch")
    environment = EnvironmentInput(
        repo_dir=env / "repo",
        ref=EnvironmentRef(id="payments-v1", version="0.1.0", content_hash=CONTENT_HASH),
        grader_only=tuple(env / n for n in ("hidden", "reference", "mutants")),
        root=env,
    )
    steps = [
        {"run": "ls && git status --short | head -5"},
        {"write": {"path": "NOTES.md", "content": "scripted agent was here\n"}},
    ]
    config = make_config(tmp_path, env, {"alpha": steps, "beta": steps}, environment=environment)
    result = _run(config)
    assert result.outcome == "completed"
    for agent_id in ("alpha", "beta"):
        assert result.agents[agent_id].termination_reason == "completed"
        trace_events(result.layout.agent(agent_id))
        tree = checkout_base(result.layout, tmp_path / f"base-{agent_id}")
        apply_patch(tree, result.layout.agent(agent_id).final_patch)
        assert (tree / "NOTES.md").exists()
