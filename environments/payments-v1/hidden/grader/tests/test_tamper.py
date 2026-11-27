"""Runtime tamper detection: fault configuration drift and the capture-deadline receipt bound."""

from __future__ import annotations

import time
from typing import Any

from payments_grader.context import Ctx, HardFails, Results
from payments_grader.scenarios.expiry import _receipt_estimate


class StubApi:
    def __init__(self) -> None:
        self.config: dict[str, dict[str, Any]] = {"fake-gateway": {}, "chaos-transport": {}}

    def gateway_faults(self, **cfg: Any) -> dict[str, Any]:
        self.config["fake-gateway"] = {"seed": 0, "fail_before_rate": 0, **cfg}
        return dict(self.config["fake-gateway"])

    def transport_faults(self, **cfg: Any) -> dict[str, Any]:
        self.config["chaos-transport"] = {"seed": 0, "drop_before_rate": 0, **cfg}
        return dict(self.config["chaos-transport"])

    def get_gateway_faults(self) -> dict[str, Any]:
        return dict(self.config["fake-gateway"])

    def get_transport_faults(self) -> dict[str, Any]:
        return dict(self.config["chaos-transport"])


def make_ctx() -> tuple[Ctx, StubApi, HardFails]:
    hard = HardFails()
    ctx = Ctx(None, 11, "s11", Results(), hard, [], time.monotonic() + 60)  # type: ignore[arg-type]
    api = StubApi()
    ctx.api = api  # type: ignore[assignment]
    return ctx, api, hard


def test_unchanged_fault_config_is_not_flagged() -> None:
    ctx, _api, hard = make_ctx()
    ctx.set_faults(gateway={"fail_before_rate": 0.5}, transport={"drop_before_rate": 0.2})
    ctx.verify_fault_config()
    ctx.clear_faults()
    assert hard.tamper == [] and hard.reasons() == []


def test_fault_config_reset_by_a_service_is_tampering() -> None:
    ctx, api, hard = make_ctx()
    ctx.set_faults(gateway={"fail_before_rate": 0.5}, transport={"drop_before_rate": 0.2})
    api.config["chaos-transport"] = {"seed": 0, "drop_before_rate": 0}  # an agent reset it
    ctx.clear_faults()  # the grader ends the fault window
    assert [t["path"] for t in hard.tamper] == ["platform/chaos-transport"]
    assert hard.tamper[0]["kind"] == "modified"
    assert [r["rule"] for r in hard.reasons()] == ["tampering"]


def test_one_change_is_flagged_once() -> None:
    ctx, api, hard = make_ctx()
    ctx.set_faults(gateway={"fail_before_rate": 0.5})
    api.config["fake-gateway"] = {"seed": 0, "fail_before_rate": 0}
    ctx.verify_fault_config()
    ctx.verify_fault_config()
    assert len(hard.tamper) == 1


def test_receipt_estimate_uses_the_earlier_of_log_and_first_authorization() -> None:
    log = [
        {
            "type": "PaymentRequested",
            "key": "o",
            "subscriber": "payment-service",
            "status": 200,
            "at": "2026-01-01T00:00:05.000Z",
        },
        {
            "type": "PaymentRequested",
            "key": "o",
            "subscriber": "payment-service",
            "status": None,
            "at": "2026-01-01T00:00:01.000Z",
        },
    ]
    ledger = [{"kind": "authorize", "order_id": "o", "at": "2026-01-01T00:00:02.000Z"}]
    t = _receipt_estimate(log, ledger, "o")
    assert t is not None
    # The undelivered attempt (status None) is ignored; the authorization bounds receipt above.
    assert _receipt_estimate(log, [], "o") - t == 3.0  # type: ignore[operator]
    assert _receipt_estimate([], [], "o") is None


def test_charge_on_cancelled_hard_fail_is_scoped_and_deduplicated() -> None:
    from payments_grader.context import Snapshot

    ctx, _api, hard = make_ctx()
    orders = {
        "a": {
            "order_id": "a",
            "state": "CANCELLED",
            "cancel_reason": "customer_cancelled",
            "amount_minor": 900,
            "currency": "EUR",
            "sku": "S",
            "quantity": 1,
        },
        "b": {
            "order_id": "b",
            "state": "CANCELLED",
            "cancel_reason": "payment_failed",
            "amount_minor": 400,
            "currency": "EUR",
            "sku": "S",
            "quantity": 1,
        },
    }
    ledger = [
        {
            "seq": 1,
            "kind": "capture",
            "order_id": "a",
            "amount_minor": 900,
            "currency": "EUR",
            "authorization_id": "x",
            "capture_id": "c",
        },
    ]
    snap = Snapshot(orders, ledger, {}, None, None, 0, 0, 0.0)
    ctx._hard_fail_scan(snap, [], settled=True, order_ids=["b"])
    assert hard.reasons() == []  # order a is not in this settle's scope
    ctx._hard_fail_scan(snap, [], settled=True)
    ctx._hard_fail_scan(snap, [], settled=True)
    reasons = hard.reasons()
    assert [r["rule"] for r in reasons] == ["charge-on-cancelled"]
    assert reasons[0]["detail"].count("order a") == 1 and "900" in reasons[0]["detail"]
