"""Budget enforcement: per-agent limits plus a shared total pool (docs/EVALUATION.md §7).

Accounting rules:

- ``ParsedEvent.usage_tokens`` and ``ParsedEvent.cost_usd`` are *deltas* (what that event
  reports), summed over the run. Every ``is_tool_call`` event counts as one tool call.
- A limit is exceeded when usage is **strictly greater** than the limit; reaching it exactly is
  allowed. Exceeding tokens, cost, or tool calls returns ``budget_exhausted``; exceeding wall-clock
  time returns ``timeout``.
- A dimension is enforced only if the provider's capability matrix marks the matching capability
  ``verified`` (tokens: ``usage_reporting``, cost: ``cost_reporting``, tool calls:
  ``tool_call_visibility``). A limit on any other dimension is listed by ``unenforceable()`` and is
  never estimated, even if some events happen to carry the value. Wall-clock time is measured by the
  harness and is always enforceable.
- The **total** budget is a :class:`SharedBudget` that every agent enforcer (and, later, the
  coordination engine, whose LLM spend counts toward the total) charges. Once the total is
  exhausted, every enforcer attached to it returns the stop reason on its next ``observe`` or
  ``check_time`` call, so the run stops all agents.
- The first violation is sticky: after it, the enforcer keeps returning the same reason, and
  ``last_violation`` says which limit (agent or total) was hit, for the trace. Usage reported after
  the violation is still accounted, because it was really spent.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from weave_contracts.models import Budget
from weave_core.adapters.base import ParsedEvent
from weave_core.budget.base import TerminationReason
from weave_core.capabilities import Capability, CapabilityMatrix

Dimension = Literal["tokens", "cost_usd", "tool_calls", "wall_clock_s"]
Scope = Literal["agent", "total"]

COUNTED_DIMENSIONS: Final[tuple[Dimension, ...]] = ("tokens", "cost_usd", "tool_calls")
"""Dimensions accumulated from provider events (wall-clock time is measured by the harness)."""

REQUIRED_CAPABILITY: Final[Mapping[Dimension, Capability]] = {
    "tokens": Capability.USAGE_REPORTING,
    "cost_usd": Capability.COST_REPORTING,
    "tool_calls": Capability.TOOL_CALL_VISIBILITY,
}


@dataclass(frozen=True)
class BudgetLimits:
    """Resource limits; ``None`` means no limit on that dimension."""

    tokens: int | None = None
    cost_usd: float | None = None
    wall_clock_s: float | None = None
    tool_calls: int | None = None

    def __post_init__(self) -> None:
        for dim in ("tokens", "cost_usd", "tool_calls"):
            value = getattr(self, dim)
            if value is not None and (value < 0 or not math.isfinite(value)):
                raise ValueError(f"budget limit {dim} must be a finite number >= 0, got {value}")
        if self.wall_clock_s is not None and not (
            self.wall_clock_s > 0 and math.isfinite(self.wall_clock_s)
        ):
            raise ValueError(f"budget limit wall_clock_s must be > 0, got {self.wall_clock_s}")

    @classmethod
    def from_contract(cls, budget: Budget) -> BudgetLimits:
        return cls(
            tokens=budget.tokens,
            cost_usd=budget.cost_usd,
            wall_clock_s=budget.wall_clock_s,
            tool_calls=budget.tool_calls,
        )

    def limit(self, dim: Dimension) -> float | None:
        value: float | None = getattr(self, dim)
        return value

    def as_dict(self) -> dict[str, Any]:
        return {
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
            "wall_clock_s": self.wall_clock_s,
            "tool_calls": self.tool_calls,
        }


@dataclass(frozen=True)
class Violation:
    """Which limit stopped an agent, recorded in the trace's termination event."""

    scope: Scope
    dimension: Dimension
    limit: float
    used: float
    reason: TerminationReason

    def as_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "dimension": self.dimension,
            "limit": self.limit,
            "used": self.used,
            "reason": self.reason,
        }


def unreportable_dimensions(capabilities: CapabilityMatrix) -> set[Dimension]:
    """Counted dimensions this provider is not verified to report."""
    return {dim for dim, cap in REQUIRED_CAPABILITY.items() if not capabilities.supports(cap)}


def _reason(dim: Dimension) -> TerminationReason:
    return "timeout" if dim == "wall_clock_s" else "budget_exhausted"


def _check_negative(tokens: int | None, cost_usd: float | None, tool_calls: int) -> None:
    if (tokens is not None and tokens < 0) or (cost_usd is not None and cost_usd < 0):
        raise ValueError(f"reported usage must be >= 0 (tokens={tokens}, cost_usd={cost_usd})")
    if tool_calls < 0:
        raise ValueError(f"tool_calls must be >= 0, got {tool_calls}")


class _Tally:
    """Running usage; a dimension stays ``None`` until something reports it."""

    def __init__(self) -> None:
        self.tokens: int | None = None
        self.cost_usd: float | None = None
        self.tool_calls: int | None = None

    def add(self, tokens: int | None, cost_usd: float | None, tool_calls: int) -> None:
        if tokens is not None:
            self.tokens = (self.tokens or 0) + tokens
        if cost_usd is not None:
            self.cost_usd = (self.cost_usd or 0.0) + cost_usd
        if tool_calls:
            self.tool_calls = (self.tool_calls or 0) + tool_calls

    def get(self, dim: Dimension) -> float | None:
        value: float | None = getattr(self, dim)
        return value

    def as_dict(self, measured: set[Dimension]) -> dict[str, Any]:
        """Values for the manifest/trace: measured dimensions default to 0, others to ``None``."""
        out: dict[str, Any] = {}
        for dim in COUNTED_DIMENSIONS:
            value = self.get(dim)
            if value is None and dim in measured:
                value = 0.0 if dim == "cost_usd" else 0
            out[dim] = value
        return out


class SharedBudget:
    """Thread-safe total budget pool shared by every agent (and the coordination engine).

    Participants register the capability matrix of the provider they charge for; a total limit on a
    dimension that any participant cannot report is unenforceable (a partial sum would understate
    the total) and is skipped, never estimated.
    """

    def __init__(self, limits: BudgetLimits, start_monotonic: float) -> None:
        self.limits = limits
        self.start_monotonic = start_monotonic
        self._lock = threading.Lock()
        self._used = _Tally()
        self._by_source: dict[str, _Tally] = {}
        self._capabilities: dict[str, CapabilityMatrix] = {}
        self._violation: Violation | None = None

    def register(self, source: str, capabilities: CapabilityMatrix) -> None:
        """Declare a participant (agent id, or e.g. ``"coordination"``) and what it can report."""
        with self._lock:
            if source in self._capabilities:
                raise ValueError(f"budget participant {source!r} is already registered")
            self._capabilities[source] = capabilities
            self._by_source[source] = _Tally()

    def _unenforceable_locked(self) -> list[Dimension]:
        missing: set[Dimension] = set()
        for caps in self._capabilities.values():
            missing |= unreportable_dimensions(caps)
        return [d for d in COUNTED_DIMENSIONS if d in missing and self.limits.limit(d) is not None]

    def unenforceable(self) -> list[str]:
        with self._lock:
            return list(self._unenforceable_locked())

    def charge(
        self,
        source: str,
        *,
        tokens: int | None = None,
        cost_usd: float | None = None,
        tool_calls: int = 0,
    ) -> Violation | None:
        """Add usage for a registered participant; return the total's violation, if any."""
        _check_negative(tokens, cost_usd, tool_calls)
        with self._lock:
            tally = self._by_source.get(source)
            if tally is None:
                raise KeyError(f"budget participant {source!r} is not registered")
            tally.add(tokens, cost_usd, tool_calls)
            self._used.add(tokens, cost_usd, tool_calls)
            if self._violation is None:
                skip = set(self._unenforceable_locked())
                for dim in COUNTED_DIMENSIONS:
                    limit, used = self.limits.limit(dim), self._used.get(dim)
                    if dim in skip or limit is None or used is None:
                        continue
                    if used > limit:
                        self._violation = Violation("total", dim, limit, used, _reason(dim))
                        break
            return self._violation

    def check_time(self, now_monotonic: float) -> Violation | None:
        with self._lock:
            limit = self.limits.wall_clock_s
            elapsed = now_monotonic - self.start_monotonic
            if self._violation is None and limit is not None and elapsed > limit:
                self._violation = Violation("total", "wall_clock_s", limit, elapsed, "timeout")
            return self._violation

    @property
    def violation(self) -> Violation | None:
        with self._lock:
            return self._violation

    def snapshot(self, now_monotonic: float) -> dict[str, Any]:
        """Total and per-source usage (agents and coordination engine reported separately)."""
        with self._lock:
            measured_all: set[Dimension] = set(COUNTED_DIMENSIONS)
            by_source: dict[str, Any] = {}
            for source, tally in sorted(self._by_source.items()):
                measured = set(COUNTED_DIMENSIONS) - unreportable_dimensions(
                    self._capabilities[source]
                )
                measured_all &= measured
                by_source[source] = tally.as_dict(measured)
            return {
                "limits": self.limits.as_dict(),
                "used": {
                    **self._used.as_dict(measured_all),
                    "wall_clock_s": now_monotonic - self.start_monotonic,
                },
                "by_source": by_source,
                "unenforceable": list(self._unenforceable_locked()),
                "violation": self._violation.as_dict() if self._violation else None,
            }


class AgentBudget:
    """Per-agent :class:`~weave_core.budget.base.BudgetEnforcer`, optionally charging a total pool.

    ``agent_id`` names the participant in the shared pool and is required when ``shared`` is given.
    """

    def __init__(
        self,
        limits: BudgetLimits,
        capabilities: CapabilityMatrix,
        start_monotonic: float,
        *,
        shared: SharedBudget | None = None,
        agent_id: str | None = None,
    ) -> None:
        if shared is not None and agent_id is None:
            raise ValueError("agent_id is required when charging a shared budget")
        self.limits = limits
        self.capabilities = capabilities
        self.start_monotonic = start_monotonic
        self.shared = shared
        self.agent_id = agent_id
        self._lock = threading.Lock()
        self._used = _Tally()
        self._unreportable = unreportable_dimensions(capabilities)
        self._violation: Violation | None = None
        if shared is not None and agent_id is not None:
            shared.register(agent_id, capabilities)

    @property
    def last_violation(self) -> Violation | None:
        """The limit that stopped this agent (agent or total scope), or ``None``."""
        with self._lock:
            return self._violation

    def unenforceable(self) -> list[str]:
        """Limited dimensions without provider data: ``"<dim>"`` per agent, ``"total.<dim>"``."""
        out: list[str] = [
            d
            for d in COUNTED_DIMENSIONS
            if d in self._unreportable and self.limits.limit(d) is not None
        ]
        if self.shared is not None:
            total = self.shared.limits
            out += [
                f"total.{d}"
                for d in COUNTED_DIMENSIONS
                if d in self._unreportable and total.limit(d) is not None
            ]
        return out

    def _set(self, violation: Violation | None) -> TerminationReason | None:
        if self._violation is None and violation is not None:
            self._violation = violation
        return self._violation.reason if self._violation else None

    def observe(self, event: ParsedEvent) -> TerminationReason | None:
        tool_calls = 1 if event.is_tool_call else 0
        _check_negative(event.usage_tokens, event.cost_usd, tool_calls)
        total_violation: Violation | None = None
        if self.shared is not None and self.agent_id is not None:
            total_violation = self.shared.charge(
                self.agent_id,
                tokens=event.usage_tokens,
                cost_usd=event.cost_usd,
                tool_calls=tool_calls,
            )
        with self._lock:
            self._used.add(event.usage_tokens, event.cost_usd, tool_calls)
            if self._violation is None:
                for dim in COUNTED_DIMENSIONS:
                    limit, used = self.limits.limit(dim), self._used.get(dim)
                    if dim in self._unreportable or limit is None or used is None:
                        continue
                    if used > limit:
                        return self._set(Violation("agent", dim, limit, used, _reason(dim)))
            return self._set(total_violation)

    def check_time(self, now_monotonic: float) -> TerminationReason | None:
        total_violation = self.shared.check_time(now_monotonic) if self.shared else None
        with self._lock:
            limit = self.limits.wall_clock_s
            elapsed = now_monotonic - self.start_monotonic
            if self._violation is None and limit is not None and elapsed > limit:
                return self._set(Violation("agent", "wall_clock_s", limit, elapsed, "timeout"))
            return self._set(total_violation)

    def snapshot(self, now_monotonic: float) -> dict[str, Any]:
        """Current usage for the run manifest and trace; unreported dimensions are ``None``."""
        with self._lock:
            measured = set(COUNTED_DIMENSIONS) - self._unreportable
            used = self._used.as_dict(measured)
            unavailable = [d for d in COUNTED_DIMENSIONS if used[d] is None]
            return {
                "limits": self.limits.as_dict(),
                "used": {**used, "wall_clock_s": now_monotonic - self.start_monotonic},
                "unavailable": unavailable,
                "unenforceable": self.unenforceable(),
                "violation": self._violation.as_dict() if self._violation else None,
            }
