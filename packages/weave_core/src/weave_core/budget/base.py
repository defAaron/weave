"""Budget enforcement and termination reasons.

Dimensions: tokens and tool calls (from parsed events), cost (only if the provider reports it;
otherwise the limit is recorded as unenforceable, never estimated), and wall-clock time.
Exceeding tokens, cost, or tool calls ends the agent with ``budget_exhausted``; exceeding wall-clock
time ends it with ``timeout``.
"""

from __future__ import annotations

from typing import Literal, Protocol

from weave_core.adapters.base import ParsedEvent

TerminationReason = Literal[
    "completed", "budget_exhausted", "timeout", "error", "killed", "environment_failure"
]


class BudgetEnforcer(Protocol):
    def observe(self, event: ParsedEvent) -> TerminationReason | None:
        """Account for an event; return a reason if the agent must be stopped now."""
        ...

    def check_time(self, now_monotonic: float) -> TerminationReason | None: ...

    def unenforceable(self) -> list[str]:
        """Budget dimensions that have a limit but no provider data to enforce it."""
        ...
