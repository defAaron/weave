"""An expiry is accepted only if the grader's own outage used up the order's time."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from payments_grader.context import Ctx, Snapshot
from payments_grader.scenarios.common import allow_outage_expiry
from payments_grader.stack import DEFAULT_TIMING

CONFIRMED = ("CONFIRMED", None)
EXPIRED = ("CANCELLED", "reservation_expired")
FAILED = ("CANCELLED", "payment_failed")
REJECTED = ("CANCELLED", "stock_rejected")
CUSTOMER = ("CANCELLED", "customer_cancelled")


@pytest.mark.parametrize(
    ("want", "got", "outage_end", "allowed"),
    [
        (CONFIRMED, EXPIRED, 19.0, False),  # enough of the 30 s was left
        (CONFIRMED, EXPIRED, 21.0, True),
        (CONFIRMED, FAILED, 14.0, False),  # enough of the 20 s was left
        (CONFIRMED, FAILED, 16.0, True),
        (FAILED, EXPIRED, 21.0, True),  # a declined order can expire first
        (CONFIRMED, REJECTED, 60.0, False),
        (REJECTED, EXPIRED, 60.0, False),
        (CUSTOMER, EXPIRED, 60.0, False),
        (CONFIRMED, ("RESERVED", None), 60.0, False),
    ],
)
def test_allowed_only_when_the_outage_used_up_the_time(
    want: Any, got: Any, outage_end: float, allowed: bool
) -> None:
    c = Ctx.__new__(Ctx)
    c.stack = SimpleNamespace(timing=DEFAULT_TIMING)  # type: ignore[assignment]
    c.label, c.notes, c.placed_at = "s1-default", [], {"o1": 0.0}
    orders = {"o1": {"order_id": "o1", "state": got[0], "cancel_reason": got[1]}}
    expected = {"o1": want}
    allow_outage_expiry(c, Snapshot(orders, [], {}, {}, {}, 0, 0, 0.0), expected, outage_end)
    assert expected == {"o1": got if allowed else want}
    assert len(c.notes) == int(allowed)
