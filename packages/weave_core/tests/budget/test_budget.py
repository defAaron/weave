from __future__ import annotations

import threading

import pytest

from weave_contracts.models import Budget
from weave_core.adapters.base import ParsedEvent
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.budget import AgentBudget, BudgetEnforcer, BudgetLimits, SharedBudget
from weave_core.capabilities import Capability, CapabilityEntry, CapabilityMatrix, Status


def matrix(*unsupported: Capability) -> CapabilityMatrix:
    entries = {cap: CapabilityEntry(status=Status.VERIFIED, evidence="test") for cap in Capability}
    for cap in unsupported:
        entries[cap] = CapabilityEntry(status=Status.UNSUPPORTED, evidence="test")
    return CapabilityMatrix(
        provider="test", provider_version="0", verified_at=None, entries=entries
    )


FULL = matrix()


def tokens(n: int) -> ParsedEvent:
    return ParsedEvent(kind="usage", payload={}, usage_tokens=n)


def cost(c: float) -> ParsedEvent:
    return ParsedEvent(kind="usage", payload={}, cost_usd=c)


TOOL = ParsedEvent(kind="tool_call", payload={}, is_tool_call=True)


def test_agent_budget_satisfies_protocol() -> None:
    enforcer: BudgetEnforcer = AgentBudget(BudgetLimits(), FULL, 0.0)
    assert enforcer.observe(tokens(10**9)) is None
    assert enforcer.check_time(10**9) is None
    assert enforcer.unenforceable() == []


def test_limits_from_contract() -> None:
    limits = BudgetLimits.from_contract(Budget(tokens=5, wall_clock_s=2.5))
    assert limits == BudgetLimits(tokens=5, cost_usd=None, wall_clock_s=2.5, tool_calls=None)
    with pytest.raises(ValueError):
        BudgetLimits(tokens=-1)
    with pytest.raises(ValueError):
        BudgetLimits(wall_clock_s=0)


@pytest.mark.parametrize(("used", "expected"), [(99, None), (100, None), (101, "budget_exhausted")])
def test_token_limit_is_strictly_greater(used: int, expected: str | None) -> None:
    budget = AgentBudget(BudgetLimits(tokens=100), FULL, 0.0)
    assert budget.observe(tokens(used - 1)) is None
    assert budget.observe(tokens(1)) == expected
    if expected:
        v = budget.last_violation
        assert v is not None
        assert (v.scope, v.dimension, v.limit, v.used) == ("agent", "tokens", 100, 101)


@pytest.mark.parametrize(
    ("used", "expected"), [(0.99, None), (1.0, None), (1.01, "budget_exhausted")]
)
def test_cost_limit(used: float, expected: str | None) -> None:
    budget = AgentBudget(BudgetLimits(cost_usd=1.0), FULL, 0.0)
    assert budget.observe(cost(used)) == expected


@pytest.mark.parametrize(("calls", "expected"), [(2, None), (3, None), (4, "budget_exhausted")])
def test_tool_call_limit(calls: int, expected: str | None) -> None:
    budget = AgentBudget(BudgetLimits(tool_calls=3), FULL, 0.0)
    results = [budget.observe(TOOL) for _ in range(calls)]
    assert results[:-1] == [None] * (calls - 1)
    assert results[-1] == expected


def test_zero_tool_call_limit_stops_first_call() -> None:
    budget = AgentBudget(BudgetLimits(tool_calls=0), FULL, 0.0)
    assert budget.observe(ParsedEvent(kind="message", payload={})) is None
    assert budget.observe(TOOL) == "budget_exhausted"


@pytest.mark.parametrize(("now", "expected"), [(109.9, None), (110.0, None), (110.1, "timeout")])
def test_timeout(now: float, expected: str | None) -> None:
    budget = AgentBudget(BudgetLimits(wall_clock_s=10), FULL, 100.0)
    assert budget.check_time(now) == expected
    if expected:
        v = budget.last_violation
        assert v is not None
        assert (v.scope, v.dimension) == ("agent", "wall_clock_s")


def test_violation_is_sticky_and_usage_still_counted() -> None:
    budget = AgentBudget(BudgetLimits(tokens=10, wall_clock_s=5), FULL, 0.0)
    assert budget.observe(tokens(11)) == "budget_exhausted"
    assert budget.observe(tokens(5)) == "budget_exhausted"
    assert budget.check_time(100.0) == "budget_exhausted"
    snap = budget.snapshot(1.0)
    assert snap["used"]["tokens"] == 16
    assert snap["violation"]["dimension"] == "tokens"


def test_negative_usage_rejected() -> None:
    budget = AgentBudget(BudgetLimits(), FULL, 0.0)
    with pytest.raises(ValueError):
        budget.observe(tokens(-1))


def test_scripted_matrix_cost_unenforceable() -> None:
    caps = ScriptedAdapter().capabilities()
    budget = AgentBudget(BudgetLimits(tokens=10, cost_usd=0.01, tool_calls=5), caps, 0.0)
    assert budget.unenforceable() == ["cost_usd"]
    # Even a reported cost is never used for enforcement on an unverified dimension.
    assert budget.observe(cost(5.0)) is None
    assert budget.observe(tokens(11)) == "budget_exhausted"
    snap = budget.snapshot(2.0)
    assert snap["unenforceable"] == ["cost_usd"]
    assert snap["used"]["tool_calls"] == 0
    assert snap["used"]["wall_clock_s"] == 2.0


def test_scripted_snapshot_marks_cost_unavailable() -> None:
    budget = AgentBudget(BudgetLimits(), ScriptedAdapter().capabilities(), 0.0)
    budget.observe(tokens(3))
    snap = budget.snapshot(0.0)
    assert snap["used"]["cost_usd"] is None
    assert snap["unavailable"] == ["cost_usd"]
    assert snap["unenforceable"] == []


def test_custom_matrix_unenforceable() -> None:
    caps = matrix(Capability.USAGE_REPORTING, Capability.TOOL_CALL_VISIBILITY)
    limits = BudgetLimits(tokens=1, cost_usd=1.0, tool_calls=0, wall_clock_s=1)
    budget = AgentBudget(limits, caps, 0.0)
    assert budget.unenforceable() == ["tokens", "tool_calls"]
    assert budget.observe(tokens(100)) is None
    assert budget.observe(TOOL) is None
    assert budget.observe(cost(2.0)) == "budget_exhausted"
    # Unverified (not just unsupported) capabilities are also unenforceable.
    unverified = matrix()
    del unverified.entries[Capability.COST_REPORTING]
    assert AgentBudget(limits, unverified, 0.0).unenforceable() == ["cost_usd"]
    # No limit on a dimension means nothing is unenforceable for it.
    assert AgentBudget(BudgetLimits(), caps, 0.0).unenforceable() == []


def test_shared_total_stops_every_agent() -> None:
    shared = SharedBudget(BudgetLimits(tokens=100), 0.0)
    a = AgentBudget(BudgetLimits(tokens=80), FULL, 0.0, shared=shared, agent_id="a")
    b = AgentBudget(BudgetLimits(tokens=80), FULL, 0.0, shared=shared, agent_id="b")
    assert a.observe(tokens(60)) is None
    assert b.observe(tokens(40)) is None  # total exactly at the limit
    assert b.observe(tokens(1)) == "budget_exhausted"
    vb = b.last_violation
    assert vb is not None
    assert (vb.scope, vb.dimension, vb.used) == ("total", "tokens", 101)
    # Agent a is stopped on its next check, even without new usage.
    assert a.check_time(1.0) == "budget_exhausted"
    va = a.last_violation
    assert va is not None
    assert va.scope == "total"
    snap = shared.snapshot(1.0)
    assert snap["used"]["tokens"] == 101
    assert snap["by_source"] == {
        "a": {"tokens": 60, "cost_usd": 0.0, "tool_calls": 0},
        "b": {"tokens": 41, "cost_usd": 0.0, "tool_calls": 0},
    }


def test_agent_limit_reported_before_total() -> None:
    shared = SharedBudget(BudgetLimits(tokens=10), 0.0)
    a = AgentBudget(BudgetLimits(tokens=5), FULL, 0.0, shared=shared, agent_id="a")
    assert a.observe(tokens(20)) == "budget_exhausted"
    v = a.last_violation
    assert v is not None
    assert v.scope == "agent"


def test_shared_total_timeout() -> None:
    shared = SharedBudget(BudgetLimits(wall_clock_s=30), 0.0)
    a = AgentBudget(BudgetLimits(wall_clock_s=100), FULL, 10.0, shared=shared, agent_id="a")
    assert a.check_time(30.0) is None
    assert a.check_time(30.5) == "timeout"
    v = a.last_violation
    assert v is not None
    assert (v.scope, v.dimension) == ("total", "wall_clock_s")


def test_shared_coordination_engine_spend_counts() -> None:
    shared = SharedBudget(BudgetLimits(cost_usd=1.0), 0.0)
    shared.register("coordination", FULL)
    a = AgentBudget(BudgetLimits(), FULL, 0.0, shared=shared, agent_id="a")
    assert a.observe(cost(0.6)) is None
    assert shared.charge("coordination", cost_usd=0.5) is not None
    assert a.check_time(0.0) == "budget_exhausted"
    with pytest.raises(KeyError):
        shared.charge("unknown", tokens=1)
    with pytest.raises(ValueError):
        shared.register("a", FULL)


def test_shared_unenforceable_when_any_participant_cannot_report() -> None:
    shared = SharedBudget(BudgetLimits(cost_usd=0.1, tokens=1000), 0.0)
    a = AgentBudget(
        BudgetLimits(), ScriptedAdapter().capabilities(), 0.0, shared=shared, agent_id="a"
    )
    b = AgentBudget(BudgetLimits(), FULL, 0.0, shared=shared, agent_id="b")
    assert shared.unenforceable() == ["cost_usd"]
    assert a.unenforceable() == ["total.cost_usd"]
    assert b.unenforceable() == []
    assert b.observe(cost(5.0)) is None
    snap = shared.snapshot(0.0)
    assert snap["by_source"]["a"]["cost_usd"] is None
    assert snap["used"]["cost_usd"] == 5.0


def test_agent_id_required_with_shared() -> None:
    with pytest.raises(ValueError):
        AgentBudget(BudgetLimits(), FULL, 0.0, shared=SharedBudget(BudgetLimits(), 0.0))


def test_shared_total_across_threads() -> None:
    limit = 5_000
    shared = SharedBudget(BudgetLimits(tokens=limit), 0.0)
    agents = [
        AgentBudget(BudgetLimits(), FULL, 0.0, shared=shared, agent_id=f"agent-{i}")
        for i in range(2)
    ]
    stopped_at: dict[int, int] = {}
    barrier = threading.Barrier(2)

    def run(i: int) -> None:
        barrier.wait()
        for step in range(10_000):
            if agents[i].observe(tokens(1)) is not None:
                stopped_at[i] = step
                return

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(stopped_at) == {0, 1}
    snap = shared.snapshot(0.0)
    per_source = sum(s["tokens"] for s in snap["by_source"].values())
    assert snap["used"]["tokens"] == per_source
    # The total crossed the limit exactly once; each agent stops on its first event afterwards.
    assert limit < snap["used"]["tokens"] <= limit + 2
    violation = shared.violation
    assert violation is not None
    assert violation.used == limit + 1
