"""Provider adapter protocol: how the harness launches an agent and reads what it does.

An adapter is pure translation. It builds the command that runs *inside* the sandbox and parses
the provider's output stream into normalized trace events. It never starts processes itself (the
sandbox runner does) and never invents data: fields the provider does not expose are listed in
``ParsedEvent.unavailable`` (docs/ARCHITECTURE.md principle 9).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Literal, Protocol

from weave_core.capabilities import CapabilityMatrix

EventKind = Literal[
    "instruction",
    "message",
    "tool_call",
    "tool_result",
    "command",
    "file_change",
    "snapshot",
    "error",
    "retry",
    "usage",
    "intervention",
    "termination",
]
EventSource = Literal["provider_native", "derived", "harness"]

# Paths as seen from inside the sandbox.
WORKSPACE = PurePosixPath("/workspace")
INPUT_DIR = PurePosixPath("/weave/input")

PROVIDER_STOP = "provider_stop"
"""Payload key of an event that ends a provider's work: ``None`` if it ended normally, otherwise
``{"detail": <[a-z0-9_]+>, "reason": <TerminationReason>}`` for a stop the provider made itself. The
last one in the stream counts. The session uses it as the agent's termination reason unless the
harness stopped the agent first."""


@dataclass(frozen=True)
class AgentLaunchSpec:
    """Everything an adapter needs to build an agent command. Paths are sandbox-internal."""

    agent_id: str
    role: str
    model: str
    prompt_file: PurePosixPath
    """Instructions, mounted read-only under INPUT_DIR."""
    workdir: PurePosixPath = WORKSPACE
    max_turns: int | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)


SettingValue = str | int | float | bool | None


@dataclass(frozen=True)
class LaunchCommand:
    argv: Sequence[str]
    env: Mapping[str, str] = field(default_factory=dict)
    """Non-secret environment. Credentials are injected by the sandbox runner, never here."""
    credential_env: Sequence[str] = ()
    """Names of credential variables the provider needs (e.g. an API key variable)."""
    allowed_hosts: Sequence[str] = ()
    """Egress allowlist for the provider endpoint when network policy is provider_only."""
    settings: Mapping[str, SettingValue] = field(default_factory=dict)
    """Provider options exactly as ``argv`` carries them, for the run manifest. ``None`` means the
    adapter supports the option but it was not set. Never put a secret here."""


@dataclass(frozen=True)
class ParsedEvent:
    kind: EventKind
    payload: Mapping[str, Any]
    source: EventSource = "provider_native"
    unavailable: Sequence[str] = ()
    usage_tokens: int | None = None
    """Input + output tokens this event reports, for budget accounting (None if not reported)."""
    cost_usd: float | None = None
    is_tool_call: bool = False


class ProviderAdapter(Protocol):
    name: str

    def capabilities(self) -> CapabilityMatrix: ...

    def build_command(self, spec: AgentLaunchSpec) -> LaunchCommand: ...

    def parse_line(self, line: str) -> list[ParsedEvent]:
        """Translate one line of provider stdout. Unparseable lines become ``error`` events."""
        ...
