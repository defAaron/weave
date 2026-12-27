"""When ``settle`` gives up, and when giving up is a hard fail. A fake clock stands in for time."""

from __future__ import annotations

from typing import Any

import pytest
from payments_grader import context
from payments_grader.context import SETTLE_BOUND_S, STALL_S, Ctx, HardFails, Snapshot


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += s


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(context, "time", c)
    return c


def ctx(clock: Clock, states: dict[str, Any]) -> Ctx:
    """A context whose system never changes: ``states`` maps order id to state."""
    c = Ctx.__new__(Ctx)
    c.hard, c.label, c.initial, c.synthetic = HardFails(), "s1-default", {}, {}
    c.stock_samples, c.stock_readings = None, 0
    orders = {i: {"order_id": i, "state": s, "amount_minor": 5} for i, s in states.items()}
    idle = {"in_flight": 0, "scheduled_replays": 0}

    def snapshot(_skus: object) -> Snapshot:
        return Snapshot(orders, [], {}, idle, {}, 0, 0, clock.now)

    c.snapshot = snapshot  # type: ignore[method-assign]
    c.verify_fault_config = lambda: None  # type: ignore[method-assign]
    return c


def test_an_open_order_gets_the_full_bound_and_is_then_a_hard_fail(clock: Clock) -> None:
    c = ctx(clock, {"o1": "RESERVED"})
    st = c.settle(["o1"], [])
    assert not st.converged and st.elapsed > SETTLE_BOUND_S > STALL_S
    assert [r["rule"] for r in c.hard.reasons()] == ["stuck-order"]


def test_after_one_stuck_order_later_settles_stop_at_the_stall(clock: Clock) -> None:
    c = ctx(clock, {"o1": "RESERVED"})
    c.settle(["o1"], [])
    assert c.settle(["o1"], []).elapsed < STALL_S + 2


def test_broken_invariants_with_terminal_orders_still_stop_at_the_stall(clock: Clock) -> None:
    c = ctx(clock, {"o1": "CONFIRMED"})
    st = c.settle(["o1"], [])
    assert not st.converged and st.elapsed < STALL_S + 2
    assert [r["rule"] for r in c.hard.reasons()] == ["confirmed-without-charge"]
