"""The pinned CLI in its image against ``fake_messages_api.py``: what the flags really change.

``--network none`` and a made-up key, so no paid call is possible. The fixture builds the Claude
image, and a failed build fails the tests. Evidence and limits:
``docs/providers/claude-code.md``. The server is fake, so this says nothing about the real API.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from weave_core.adapters.base import INPUT_DIR, AgentLaunchSpec
from weave_core.adapters.claude_code import (
    CLAUDE_CODE_IMAGE,
    CREDENTIAL_ENV,
    TOKEN_KEYS,
    ClaudeCodeAdapter,
)
from weave_core.sandbox.docker import DOCKER_DIR, DockerCli, SandboxOptions

pytestmark = pytest.mark.docker

FAKE_API = Path(__file__).with_name("fake_messages_api.py")
WINDOW = 100_000


@pytest.fixture(scope="module", autouse=True)
def claude_image(docker_images: DockerCli) -> None:
    """Built on the base image from ``docker_images``, so it is never an older build."""
    build = subprocess.run(
        [str(DOCKER_DIR / "build.sh"), "agent-sandbox-claude"],
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if build.returncode != 0:
        pytest.fail(f"{CLAUDE_CODE_IMAGE} build failed:\n{(build.stdout + build.stderr)[-1500:]}")


def run_cli(
    tmp_path: Path, scenario: dict[str, Any], extra: dict[str, Any], model: str = "claude-haiku-5-5"
) -> dict[str, Any]:
    """Run the adapter's own command inside the image and return the fake server's report."""
    (tmp_path / "prompt.md").write_text("Print the filler, then say DONE.\n")
    command = ClaudeCodeAdapter().build_command(
        AgentLaunchSpec("a1", "impl", model, INPUT_DIR / "prompt.md", extra=extra)
    )
    env = {**command.env, CREDENTIAL_ENV: "fake-key-no-network"}
    # As the sandbox does it: on Linux the host's uid, or the prompt file is unreadable.
    options = SandboxOptions()
    argv = [
        "docker", "run", "--rm", "--network", "none", "--label", "weave.test=claude-fake-api",
        "--user", options.user, "-e", f"HOME={options.home}",
        "--tmpfs",
        f"{options.home}:rw,exec,nosuid,nodev,uid={options.uid},gid={options.gid},mode=0700",
        "-v", f"{FAKE_API}:/fake_messages_api.py:ro",
        "-v", f"{tmp_path}:{INPUT_DIR}:ro",
        *(arg for key, value in env.items() for arg in ("-e", f"{key}={value}")),
        CLAUDE_CODE_IMAGE,
        "python3", "/fake_messages_api.py", json.dumps(scenario), *command.argv,
    ]  # fmt: skip
    done = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    report: dict[str, Any] = json.loads(done.stdout)
    assert report["requests"], report["stderr"]
    return report


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-opus-5-5"])
def test_effort_reaches_the_request(tmp_path: Path, model: str) -> None:
    sent = {}
    for effort in (None, "low", "high"):
        report = run_cli(tmp_path, {}, {} if effort is None else {"effort": effort}, model)
        assert report["exit_code"] == 0
        assert {r["body"]["model"] for r in report["requests"]} == {model}
        (sent[effort],) = {r["body"]["output_config"]["effort"] for r in report["requests"]}
    # Without the flag the CLI sends its own default explicitly.
    assert sent == {None: "medium", "low": "low", "high": "high"}


def test_autocompact_compacts_before_the_window(tmp_path: Path) -> None:
    """Context growing by about 7K tokens a turn is compacted well before 100K."""
    scenario = {"steps": 20, "step_chars": 28_000}
    report = run_cli(tmp_path, scenario, {"effort": "low", "autocompact_tokens": WINDOW})
    assert report["exit_code"] == 0
    requests = report["requests"]
    compactions = [r for r in requests if r["kind"] == "compaction"]
    assert compactions
    assert max(r["context_tokens"] for r in requests) < WINDOW
    assert {r["body"]["output_config"]["effort"] for r in requests} == {"low"}

    adapter = ClaudeCodeAdapter()
    events = [e for line in report["stdout"] for e in adapter.parse_line(line)]
    boundaries = [e for e in events if e.payload.get("subtype") == "compact_boundary"]
    assert len(boundaries) == len(compactions)
    assert all(e.payload["trigger"] == "auto" and not e.unavailable for e in boundaries)

    # The recorded tokens are everything the server served, compactions included.
    (usage,) = [e for e in events if e.kind == "usage"]
    served = {k: sum(r["usage"][k] for r in requests) for k in TOKEN_KEYS}
    assert {k: usage.payload[k] for k in TOKEN_KEYS} == served
    assert usage.usage_tokens == sum(served.values()) and not usage.unavailable
    # result.usage is the same sum without the compactions, so it cannot be the total.
    assert usage.payload["main_loop_usage"] == {
        k: sum(r["usage"][k] for r in requests if r["kind"] != "compaction") for k in TOKEN_KEYS
    }

    # Control: without the flag the same conversation passes 100K uncompacted.
    control = run_cli(tmp_path, scenario, {})["requests"]
    assert max(r["context_tokens"] for r in control) > WINDOW
    assert not [r for r in control if r["kind"] == "compaction"]


def test_one_large_turn_still_crosses_the_window(tmp_path: Path) -> None:
    """Known limit: the newest turn is kept verbatim, so a big enough one passes 100K anyway."""
    scenario = {"steps": 4, "step_chars": 28_000, "bursts": {"4": 16}}
    requests = run_cli(tmp_path, scenario, {"autocompact_tokens": WINDOW})["requests"]
    assert [r["kind"] for r in requests[:6]] == [*["step"] * 4, "compaction", "final"]
    assert requests[5]["context_tokens"] > WINDOW
