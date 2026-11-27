from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest

from weave_core.adapters.base import AgentLaunchSpec
from weave_core.adapters.scripted import AGENT_SCRIPT, ScriptedAdapter
from weave_core.capabilities import Capability, Status
from weave_core.layout import RunLayout
from weave_core.sandbox.base import Mount, MountViolation, check_mounts


def test_run_layout_paths(tmp_path: Path) -> None:
    layout = RunLayout.for_run(tmp_path, "run-1")
    assert layout.manifest == tmp_path / "run-1" / "run.json"
    assert (
        layout.agent("payment").trace == tmp_path / "run-1" / "agents" / "payment" / "trace.jsonl"
    )
    with pytest.raises(ValueError):
        RunLayout.for_run(tmp_path, "../escape")
    with pytest.raises(ValueError):
        layout.agent("Bad/Id")


def test_check_mounts_rejects_hidden_paths(tmp_path: Path) -> None:
    env = tmp_path / "env"
    (env / "hidden").mkdir(parents=True)
    (env / "repo").mkdir()
    ok = [Mount(env / "repo", PurePosixPath("/workspace"), read_only=False)]
    check_mounts(ok, [env / "hidden"])
    for bad in (env / "hidden", env, env / "hidden" / "x"):
        with pytest.raises(MountViolation):
            check_mounts([Mount(bad, PurePosixPath("/x"))], [env / "hidden"])


def test_scripted_capabilities() -> None:
    caps = ScriptedAdapter().capabilities()
    assert caps.supports(Capability.HEADLESS_RUN)
    assert caps.status(Capability.COST_REPORTING) is Status.UNSUPPORTED


def test_scripted_agent_end_to_end_without_sandbox(tmp_path: Path) -> None:
    program = {
        "steps": [
            {"message": "hi"},
            {"usage": {"input_tokens": 10, "output_tokens": 5}},
            {"write": {"path": "out/a.txt", "content": "x"}},
            {"run": "cat out/a.txt"},
        ]
    }
    (tmp_path / "program.json").write_text(json.dumps(program))
    proc = subprocess.run(
        [sys.executable, str(AGENT_SCRIPT), "program.json"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    adapter = ScriptedAdapter()
    events = [e for line in proc.stdout.splitlines() for e in adapter.parse_line(line)]
    kinds = [e.kind for e in events]
    assert kinds == [
        "message",
        "usage",
        "tool_call",
        "tool_result",
        "tool_call",
        "tool_result",
        "message",
    ]
    assert events[1].usage_tokens == 15 and events[1].unavailable == ("cost_usd",)
    assert sum(e.is_tool_call for e in events) == 2
    assert events[5].payload["stdout"] == "x"
    assert adapter.parse_line("not json")[0].kind == "error"


def test_scripted_command_uses_sandbox_paths() -> None:
    spec = AgentLaunchSpec(
        agent_id="a", role="r", model="none", prompt_file=PurePosixPath("/weave/input/p.json")
    )
    cmd = ScriptedAdapter().build_command(spec)
    assert cmd.argv[-1] == "/weave/input/p.json"
    assert all(str(k).startswith("/weave/") for k in ScriptedAdapter().support_files())
