"""Scripted provider: runs ``scripted_agent.py`` with a JSON program. No model, no network, no cost.

Used for harness tests, isolation tests, and dry runs. Every capability is verified by construction
except cost reporting, which this provider does not expose (so traces mark ``cost_usd``
unavailable, exercising that path).
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from weave_core import __version__
from weave_core.adapters.base import AgentLaunchSpec, LaunchCommand, ParsedEvent
from weave_core.capabilities import Capability, CapabilityEntry, CapabilityMatrix, Status

AGENT_SCRIPT = Path(__file__).with_name("scripted_agent.py")
SANDBOX_SCRIPT = PurePosixPath("/weave/agent/scripted_agent.py")


class ScriptedAdapter:
    name = "scripted"

    def capabilities(self) -> CapabilityMatrix:
        ok = CapabilityEntry(status=Status.VERIFIED, evidence="by construction (scripted provider)")
        entries = {cap: ok for cap in Capability}
        entries[Capability.COST_REPORTING] = CapabilityEntry(
            status=Status.UNSUPPORTED, evidence="scripted programs report tokens, never cost"
        )
        entries[Capability.MIDRUN_INJECTION] = CapabilityEntry(
            status=Status.UNSUPPORTED, evidence="programs are fixed at launch"
        )
        return CapabilityMatrix(
            provider=self.name, provider_version=__version__, verified_at=None, entries=entries
        )

    def support_files(self) -> dict[PurePosixPath, Path]:
        """Host files to mount read-only into the sandbox."""
        return {SANDBOX_SCRIPT: AGENT_SCRIPT}

    def build_command(self, spec: AgentLaunchSpec) -> LaunchCommand:
        # For the scripted provider, the "prompt file" is the JSON program.
        return LaunchCommand(argv=["python3", str(SANDBOX_SCRIPT), str(spec.prompt_file)])

    def parse_line(self, line: str) -> list[ParsedEvent]:
        try:
            obj: dict[str, Any] = json.loads(line)
            kind = obj.pop("type")
        except (json.JSONDecodeError, KeyError, AttributeError, TypeError):
            return [ParsedEvent(kind="error", payload={"unparsed": line[:2000]}, source="derived")]
        if kind == "message":
            return [ParsedEvent(kind="message", payload=obj)]
        if kind == "usage":
            tokens = int(obj.get("input_tokens", 0)) + int(obj.get("output_tokens", 0))
            return [
                ParsedEvent(
                    kind="usage", payload=obj, unavailable=("cost_usd",), usage_tokens=tokens
                )
            ]
        if kind == "tool_call":
            return [ParsedEvent(kind="tool_call", payload=obj, is_tool_call=True)]
        if kind == "tool_result":
            return [ParsedEvent(kind="tool_result", payload=obj)]
        if kind == "done":
            return [ParsedEvent(kind="message", payload={"done": True, **obj})]
        return [ParsedEvent(kind="error", payload={"type": kind, **obj})]
