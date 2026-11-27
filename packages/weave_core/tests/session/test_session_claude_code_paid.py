"""Two real Claude Code agents through ``Session`` in Docker. **Spends money.**

Skipped unless ``WEAVE_ALLOW_PAID_TESTS=1`` and ``ANTHROPIC_API_KEY`` are set in the environment
(never in CI). Uses the cheapest model, at most 4 turns, a provider-side spend cap of USD 0.10 per
agent, and a two-line task on a tiny fixture repository. ``WEAVE_PAID_TEST_RUNS_DIR`` keeps the
finalized run directory there instead of pytest's temporary directory.

Needs ``weave/agent-sandbox:0.1.0-claude`` (``packages/weave_core/docker/build.sh
agent-sandbox-claude``) and the egress proxy image.
"""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path

import pytest

from weave_core.adapters.claude_code import CLAUDE_CODE_IMAGE, CREDENTIAL_ENV, ClaudeCodeAdapter
from weave_core.sandbox.audit import read_audit
from weave_core.sandbox.base import NetworkPolicy
from weave_core.sandbox.docker import EGRESS_PROXY_IMAGE, DockerCli
from weave_core.session import AgentSpec, Session

from .conftest import apply_patch, checkout_base, make_config, trace_events

PAID = os.environ.get("WEAVE_ALLOW_PAID_TESTS") == "1"

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not PAID, reason="paid test: set WEAVE_ALLOW_PAID_TESTS=1 to run"),
    pytest.mark.skipif(
        PAID and not os.environ.get(CREDENTIAL_ENV), reason=f"{CREDENTIAL_ENV} not set"
    ),
]

MODEL = "claude-haiku-5-5"
TASKS = {
    "alpha": ("NOTES.md", "alpha was here"),
    "beta": ("TODO.md", "beta was here"),
}


def _key_absent(root: Path, key: str) -> bool:
    needle = key.encode()
    return not any(
        needle in p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.is_symlink()
    )


def test_two_claude_code_agents_end_to_end(env_dir: Path, tmp_path: Path) -> None:
    cli = DockerCli()
    for image in (CLAUDE_CODE_IMAGE, EGRESS_PROXY_IMAGE):
        if cli.image_info(image) is None:
            pytest.skip(f"image {image} not built")
    keep = os.environ.get("WEAVE_PAID_TEST_RUNS_DIR")
    runs_dir = Path(keep) if keep else tmp_path / "runs"
    adapter = ClaudeCodeAdapter()
    agents = []
    for agent_id, (name, line) in TASKS.items():
        prompt = tmp_path / "prompts" / agent_id / "prompt.md"
        prompt.parent.mkdir(parents=True)
        prompt.write_text(
            f"Create a file named {name} in the current directory containing exactly one line: "
            f"{line}. Do nothing else. Then reply with the single word DONE.\n"
        )
        agents.append(
            AgentSpec(
                agent_id=agent_id,
                role="impl",
                adapter=adapter,
                model=MODEL,
                prompt_file=prompt,
                max_turns=4,
                extra={"max_budget_usd": 0.10},
            )
        )
    base = make_config(
        tmp_path,
        env_dir,
        {},
        run_id="run-claude-code-demo",
        per_agent={"cost_usd": 0.10, "tool_calls": 10, "wall_clock_s": 300},
        total={"cost_usd": 0.25},
        runs_dir=runs_dir,
        snapshot_interval_s=None,
    )
    config = dataclasses.replace(
        base, agents=agents, image=CLAUDE_CODE_IMAGE, network=NetworkPolicy("provider_only")
    )
    result = Session(config).run()
    layout = result.layout

    assert result.outcome == "completed", result
    manifest = json.loads(layout.manifest.read_text())
    assert [a["termination_reason"] for a in manifest["agents"]] == ["completed", "completed"]
    caps = json.loads(layout.capabilities("claude_code").read_text())
    assert caps["provider_version"] == "2.1.332"
    for agent_id, (name, line) in TASKS.items():
        agent = layout.agent(agent_id)
        events = trace_events(agent)
        kinds = [e["kind"] for e in events]
        assert {"instruction", "message", "tool_call", "tool_result", "usage"} <= set(kinds)
        assert events[-1]["kind"] == "termination"
        usage = [e for e in events if e["kind"] == "usage"]
        assert all(e["payload"]["cost_usd"] >= 0 for e in usage)
        assert all("cost_usd" not in e["unavailable"] for e in usage)
        tree = checkout_base(layout, tmp_path / f"base-{agent_id}")
        assert agent.final_patch is not None
        apply_patch(tree, agent.final_patch)
        assert (tree / name).read_text().strip() == line
        audit = read_audit(agent.audit)
        launch = next(r for r in audit if r["event"] == "launch")
        assert launch["network"]["allowed_hosts"] == ["api.anthropic.com"]
        assert launch["credential_env"] == [CREDENTIAL_ENV]
        summary = next(r for r in audit if r["event"] == "egress_summary")
        assert summary["denied"] == 0, [r for r in audit if r["event"] == "egress_denied"]
    assert _key_absent(layout.root, os.environ[CREDENTIAL_ENV])
    label = f"label=weave.run={config.run_id}"
    assert cli.run("ps", "-aq", "--filter", label).stdout.split() == []
    assert cli.run("network", "ls", "-q", "--filter", label).stdout.split() == []
