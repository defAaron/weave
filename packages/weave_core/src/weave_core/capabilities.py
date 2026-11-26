"""Provider capability matrix: what a provider adapter is *verified* to support.

A capability is ``verified`` only with recorded evidence from a real run (docs/ROADMAP.md Stage 3
adapter spike). Nothing is assumed from documentation alone.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Capability(StrEnum):
    HEADLESS_RUN = "headless_run"
    STRUCTURED_EVENTS = "structured_events"
    TOOL_CALL_VISIBILITY = "tool_call_visibility"
    USAGE_REPORTING = "usage_reporting"
    COST_REPORTING = "cost_reporting"
    RESUME = "resume"
    MIDRUN_INJECTION = "midrun_injection"
    BUDGET_CONTROLS = "budget_controls"


class Status(StrEnum):
    VERIFIED = "verified"
    UNSUPPORTED = "unsupported"
    UNVERIFIED = "unverified"


class CapabilityEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Status
    evidence: str | None = None
    """How it was verified (command, version, observed output), or why it is unsupported."""


class CapabilityMatrix(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str
    provider_version: str
    verified_at: str | None
    entries: dict[Capability, CapabilityEntry]

    def status(self, cap: Capability) -> Status:
        entry = self.entries.get(cap)
        return entry.status if entry else Status.UNVERIFIED

    def supports(self, cap: Capability) -> bool:
        return self.status(cap) is Status.VERIFIED
