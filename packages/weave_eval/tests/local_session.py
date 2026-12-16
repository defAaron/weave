"""Runs experiments through the real Session with agents that are host processes or canned output.

No container starts and no model is called. Not isolated: for tests of the harness only.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from weave_core.sandbox.base import SandboxRefused, SandboxSpec
from weave_core.sandbox.docker import ImageInfo
from weave_core.session import Session, SessionConfig, SessionResult

Output = tuple[list[str], int | None]
"""Stdout lines and exit code of one agent. No exit code: it hangs until the harness kills it."""
Behavior = Callable[[SandboxSpec, Path], Output]


def scripted(spec: SandboxSpec, workspace: Path) -> Output:
    by_target = {m.target: m.source for m in spec.mounts}

    def on_host(arg: str) -> str:
        path = PurePosixPath(arg)
        for target, source in by_target.items():
            if path == target or target in path.parents:
                return str(source / path.relative_to(target))
        return arg

    argv = [sys.executable, *(on_host(a) for a in spec.argv[1:])]
    env = {**os.environ, **{k: on_host(v) for k, v in spec.env.items()}}
    proc = subprocess.run(argv, cwd=workspace, env=env, capture_output=True, text=True)
    return proc.stdout.splitlines(), proc.returncode


class _Process:
    def __init__(self, lines: list[str], exit_code: int | None) -> None:
        self._lines, self._code = lines, exit_code
        self._hangs = exit_code is None

    def stdout_lines(self) -> Iterator[str]:
        import time

        yield from self._lines
        while self._code is None:
            time.sleep(0.01)

    def wait(self, timeout: float | None = None) -> int | None:
        return self._code

    def kill(self, reason: str) -> None:
        if self._code is None:
            self._code = 137

    def pause(self) -> bool:
        return False

    def unpause(self) -> None:
        pass

    def close(self) -> None:
        self.kill("closed")


@dataclass
class LocalSessions:
    """Use as ``Collaborators.session``. ``behavior`` plays every agent."""

    behavior: Behavior = scripted
    configs: list[SessionConfig] = field(default_factory=list)
    specs: list[SandboxSpec] = field(default_factory=list)
    refuse: set[str] = field(default_factory=set)
    """Agents whose sandbox cannot start."""

    def __call__(self, config: SessionConfig) -> SessionResult:
        self.configs.append(config)
        return Session(
            config,
            runner_factory=lambda _forbidden: _Runner(self),
            image_info=lambda _image: ImageInfo(id="sha256:" + "cd" * 32),
        ).run()


@dataclass
class _Runner:
    sessions: LocalSessions

    def start(self, spec: SandboxSpec, *, audit_log: Path, stderr_log: Path) -> _Process:
        self.sessions.specs.append(spec)
        if spec.labels["agent"] in self.sessions.refuse:
            raise SandboxRefused("refused by the test")
        workspace = next(m.source for m in spec.mounts if m.target == PurePosixPath("/workspace"))
        return _Process(*self.sessions.behavior(spec, workspace))


def claude_result(
    cost: float | None,
    tokens: Sequence[int] = (100, 200, 300, 400),
    *,
    model: str = "claude-test",
    **fields: Any,
) -> str:
    """A Claude Code ``result`` line. Tokens: input, output, cache write, cache read."""
    names = ("inputTokens", "outputTokens", "cacheCreationInputTokens", "cacheReadInputTokens")
    usage: dict[str, Any] = dict(zip(names, tokens, strict=True))
    if cost is not None:
        usage["costUSD"] = cost
    result: dict[str, Any] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "terminal_reason": "completed",
        "result_index": 0,
        "modelUsage": {model: usage},
        "model_usage_since_last_result": {model: usage},
        **fields,
    }
    if cost is not None:
        result["total_cost_usd"] = cost
    return json.dumps(result)


def claude_tool_call() -> str:
    block = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "true"}}
    return json.dumps({"type": "assistant", "message": {"id": "m1", "content": [block]}})


def make_writable(root: Path) -> None:
    for directory, _, files in os.walk(root):
        os.chmod(directory, stat.S_IRWXU)
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def write(path: str, content: str = "42\n") -> Mapping[str, Any]:
    return {"write": {"path": path, "content": content}}
