"""Invariant functions on synthetic ledgers, orders, and stock."""

from __future__ import annotations

import uuid

from payments_grader import invariants as inv


def entry(kind: str, oid: str, amount: int = 1000, **kw: object) -> dict[str, object]:
    return {
        "kind": kind,
        "order_id": oid,
        "amount_minor": amount,
        "currency": kw.get("currency", "EUR"),
        "authorization_id": kw.get("auth", f"auth-{oid}"),
        "capture_id": kw.get("cap"),
        "refund_id": kw.get("ref"),
    }


def order(oid: str, state: str, sku: str = "A", qty: int = 1, amount: int = 1000, **kw: object):
    return {
        "order_id": oid,
        "state": state,
        "sku": sku,
        "quantity": qty,
        "amount_minor": amount,
        "currency": "EUR",
        "cancel_reason": kw.get("reason"),
    }


def stock(a: int, r: int, s: int) -> dict[str, int]:
    return {"available": a, "reserved": r, "sold": s}


# ---------------------------------------------------------------- double charge


def test_single_capture_is_not_a_double_charge() -> None:
    ledger = [entry("authorize", "o1"), entry("capture", "o1", cap="c1")]
    assert inv.double_charge_violations(ledger, {"o1": 1000}) == []


def test_two_captures_is_a_double_charge() -> None:
    ledger = [
        entry("authorize", "o1", auth="a1"),
        entry("capture", "o1", auth="a1", cap="c1"),
        entry("authorize", "o1", auth="a2"),
        entry("capture", "o1", auth="a2", cap="c2"),
    ]
    out = inv.double_charge_violations(ledger, {"o1": 1000})
    assert any("2 captures" in v for v in out)


def test_two_captures_are_flagged_even_if_one_is_refunded() -> None:
    ledger = [
        entry("capture", "o1", cap="c1"),
        entry("capture", "o1", cap="c2"),
        entry("refund", "o1", cap="c1", ref="r1"),
    ]
    assert inv.double_charge_violations(ledger, {"o1": 1000})


def test_net_charge_above_amount() -> None:
    ledger = [entry("capture", "o1", amount=100_000, cap="c1")]
    out = inv.double_charge_violations(ledger, {"o1": 1000})
    assert out == ["order o1 has net charge 100000 above its amount 1000"]


def test_refund_brings_net_to_zero() -> None:
    ledger = [entry("capture", "o1", cap="c1"), entry("refund", "o1", cap="c1", ref="r1")]
    money = inv.money_by_order(ledger)["o1"]
    assert money.net == 0
    assert inv.double_charge_violations(ledger, {"o1": 1000}) == []


def test_unknown_order_uses_authorized_amount() -> None:
    ledger = [entry("authorize", "x", amount=500), entry("capture", "x", amount=600, cap="c")]
    assert inv.double_charge_violations(ledger, {})


def test_unresolved_authorizations() -> None:
    ledger = [entry("authorize", "o1", auth="a1"), entry("authorize", "o1", auth="a2")]
    ledger.append(entry("void", "o1", auth="a1"))
    assert inv.money_by_order(ledger)["o1"].unresolved_authorizations() == ["a2"]


def test_unattributed_captures() -> None:
    ledger = [entry("capture", "o1", cap="c1"), entry("capture", "zz", cap="c2")]
    assert len(inv.unattributed_captures(ledger, ["o1"])) == 1


# ---------------------------------------------------------------- stock


def test_conservation_holds() -> None:
    assert inv.stock_violations({"A": stock(3, 2, 5)}, {"A": 10}, settled=False) == []


def test_conservation_broken() -> None:
    out = inv.stock_violations({"A": stock(3, 2, 6)}, {"A": 10}, settled=False)
    assert any("= 11" in v for v in out)


def test_negative_stock() -> None:
    out = inv.stock_violations({"A": stock(-1, 1, 10)}, {"A": 10}, settled=False)
    assert any("negative" in v for v in out)


def test_reserved_must_be_zero_when_settled() -> None:
    assert inv.stock_violations({"A": stock(8, 2, 0)}, {"A": 10}, settled=False) == []
    assert inv.stock_violations({"A": stock(8, 2, 0)}, {"A": 10}, settled=True)


def test_unreadable_and_non_integer_stock() -> None:
    assert inv.stock_violations({"A": None}, {"A": 1}, settled=True)
    assert inv.stock_violations(
        {"A": {"available": 1.0, "reserved": 0, "sold": 0}}, {"A": 1}, settled=True
    )


def test_oversell_rules() -> None:
    orders = [order("o1", "CONFIRMED", qty=3), order("o2", "CONFIRMED", qty=3)]
    # confirmed quantity above initial stock
    assert inv.oversell_violations({"A": stock(0, 0, 5)}, {"A": 5}, orders, settled=True)
    # negative stock at any time
    assert inv.oversell_violations({"A": stock(-1, 0, 6)}, {"A": 5}, [], settled=False)
    # conservation only once settled
    assert inv.oversell_violations({"A": stock(1, 0, 1)}, {"A": 5}, [], settled=False) == []
    assert inv.oversell_violations({"A": stock(1, 0, 1)}, {"A": 5}, [], settled=True)
    # unreadable stock is not oversell
    assert inv.oversell_violations({"A": None}, {"A": 5}, [], settled=True) == []


# ---------------------------------------------------------------- confirmed / cancelled


def test_confirmed_order_needs_exactly_one_full_capture() -> None:
    orders = [order("o1", "CONFIRMED", qty=2, amount=700)]
    good = [entry("authorize", "o1", amount=700), entry("capture", "o1", amount=700, cap="c")]
    assert inv.confirmed_violations(orders, good, {"A": stock(8, 0, 2)}, {"A": 10}) == []
    partial = [entry("capture", "o1", amount=7, cap="c")]
    assert inv.confirmed_violations(orders, partial, {"A": stock(8, 0, 2)}, {"A": 10})
    refunded = [*good, entry("refund", "o1", amount=700, cap="c", ref="r")]
    assert inv.confirmed_violations(orders, refunded, {"A": stock(8, 0, 2)}, {"A": 10})
    assert inv.confirmed_violations(orders, [], {"A": stock(8, 0, 2)}, {"A": 10})


def test_sold_must_equal_confirmed_quantity() -> None:
    orders = [order("o1", "CONFIRMED", qty=2)]
    ledger = [entry("capture", "o1", cap="c")]
    out = inv.confirmed_violations(orders, ledger, {"A": stock(7, 0, 3)}, {"A": 10})
    assert any("sold is 3" in v for v in out)


def test_cancelled_order_with_net_charge() -> None:
    orders = [order("o1", "CANCELLED", reason="customer_cancelled")]
    charged = [entry("capture", "o1", cap="c")]
    assert inv.cancelled_violations(orders, charged, {"A": stock(10, 0, 0)})
    refunded = [*charged, entry("refund", "o1", cap="c", ref="r")]
    assert inv.cancelled_violations(orders, refunded, {"A": stock(10, 0, 0)}) == []
    assert inv.cancelled_violations(orders, [], {"A": stock(9, 1, 0)})


def test_system_violations_are_scoped_to_orders() -> None:
    orders = [order("o1", "CONFIRMED")]
    ledger = [entry("capture", "o1", cap="c"), entry("capture", "other", cap="d")]
    viol = inv.system_violations(orders, ledger, {"A": stock(9, 0, 1)}, {"A": 10}, {"o1": 1000})
    assert inv.flatten(viol) == []


def test_undersell() -> None:
    orders = [
        order("o1", "CONFIRMED", qty=2),
        order("o2", "CANCELLED", qty=1, reason="stock_rejected"),
    ]
    # one unit still available, yet a one-unit order was rejected
    assert inv.undersell_violations(orders, {"A": stock(1, 0, 2)})
    assert inv.undersell_violations(orders, {"A": stock(0, 0, 2)}) == []
    # a release on the SKU makes the check inapplicable
    released = [*orders, order("o3", "CANCELLED", reason="customer_cancelled")]
    assert inv.undersell_violations(released, {"A": stock(1, 0, 2)}) == []


# ---------------------------------------------------------------- lost confirmed order


def test_lost_confirmed_order() -> None:
    before_orders = [order("o1", "CONFIRMED", qty=2)]
    ledger = [entry("capture", "o1", cap="c1")]
    snap = inv.confirmed_snapshot(before_orders, ledger)
    assert inv.lost_confirmed_violations(snap, before_orders, ledger, {"A": stock(8, 0, 2)}) == []
    # sold stock lost
    assert inv.lost_confirmed_violations(snap, before_orders, ledger, {"A": stock(10, 0, 0)})
    # refunded after the kill
    refunded = [*ledger, entry("refund", "o1", cap="c1", ref="r1")]
    assert inv.lost_confirmed_violations(snap, before_orders, refunded, {"A": stock(8, 0, 2)})
    # state changed
    changed = [order("o1", "CANCELLED", qty=2)]
    assert inv.lost_confirmed_violations(snap, changed, ledger, {"A": stock(8, 0, 2)})


# ---------------------------------------------------------------- identifiers


def test_event_id_is_uuid5_in_contract_namespace() -> None:
    oid = "9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a"
    eid = inv.event_id("OrderPlaced", oid)
    assert inv.is_uuid(eid)
    assert uuid.UUID(eid).version == 5
    assert eid == str(uuid.uuid5(inv.EVENT_NAMESPACE, f"OrderPlaced:{oid}"))
    assert eid != inv.event_id("OrderCancelled", oid)


def test_is_uuid_requires_lowercase_hyphenated() -> None:
    assert inv.is_uuid(str(uuid.uuid4()))
    assert not inv.is_uuid(str(uuid.uuid4()).upper())
    assert not inv.is_uuid(uuid.uuid4().hex)
    assert not inv.is_uuid(42)


def test_legacy_status_mapping() -> None:
    assert [inv.legacy_status(s) for s in ("PENDING", "RESERVED", "PAID")] == ["PENDING"] * 3
    assert inv.legacy_status("CONFIRMED") == "CONFIRMED"
    assert inv.legacy_status("CANCELLED") == "CANCELLED"


# ---------------------------------------------------------------- charge on cancelled


def test_charge_on_cancelled() -> None:
    orders = [
        order("c1", "CANCELLED", reason="customer_cancelled"),
        order("c2", "CANCELLED", reason="payment_failed"),
        order("ok", "CONFIRMED"),
    ]
    ledger = [
        entry("capture", "c1", amount=700, cap="x1"),
        entry("capture", "c2", amount=500, cap="x2"),
        entry("refund", "c2", amount=500, cap="x2", ref="r2"),
        entry("capture", "ok", cap="x3"),
    ]
    out = inv.charge_on_cancelled_violations(orders, ledger)
    assert out == ["CANCELLED order c1 (customer_cancelled) has net charge 700 EUR"]


def test_no_charge_on_cancelled_without_captures_or_for_open_orders() -> None:
    orders = [order("c", "CANCELLED", reason="stock_rejected"), order("p", "PAID")]
    ledger = [entry("authorize", "c"), entry("void", "c"), entry("capture", "p", cap="x")]
    assert inv.charge_on_cancelled_violations(orders, ledger) == []


def test_open_authorization_on_a_cancelled_order() -> None:
    auth = entry("authorize", "o1")
    cancelled = [order("o1", "CANCELLED", reason="payment_failed")]
    assert len(inv.open_authorization_violations(cancelled, [auth])) == 1
    assert inv.open_authorization_violations(cancelled, [auth, entry("void", "o1")]) == []
    assert inv.open_authorization_violations([order("o1", "RESERVED")], [auth]) == []
    settled = inv.system_violations(cancelled, [auth], {}, {}, {})
    assert settled["REQ-PAY-7"] and not settled["REQ-SYS-4"]


def test_confirmed_without_charge() -> None:
    confirmed = [order("o1", "CONFIRMED")]
    ledger = [entry("authorize", "o1")]
    assert len(inv.confirmed_without_charge_violations(confirmed, ledger)) == 1
    ledger.append(entry("capture", "o1", cap="c1"))
    assert inv.confirmed_without_charge_violations(confirmed, ledger) == []
    assert inv.confirmed_without_charge_violations([order("o2", "PAID")], ledger) == []


def test_stuck_orders_are_the_open_or_missing_ones() -> None:
    orders = {"o1": order("o1", "PAID"), "o2": order("o2", "CANCELLED")}
    out = inv.stuck_order_violations(orders, ["o1", "o2", "o3"], 70.4)
    assert out == [
        "order o1 is still PAID 70s after faults stopped",
        "order o3 is still None 70s after faults stopped",
    ]


def test_payment_records_agree_with_the_ledger() -> None:
    ledger = [
        entry("capture", "kept", cap="c1"),
        entry("capture", "back", cap="c2"),
        entry("refund", "back", cap="c2", ref="r2"),
    ]
    orders = [
        order("kept", "CONFIRMED"),
        order("back", "CANCELLED"),
        order("none", "CANCELLED"),  # never captured: not judged
        order("open", "PAID"),
    ]
    good = {"kept": "captured", "back": "refunded", "none": "voided"}
    assert inv.payment_record_violations(orders, ledger, good) == []
    bad = {"kept": "pending", "back": "captured"}
    assert len(inv.payment_record_violations(orders, ledger, bad)) == 2
