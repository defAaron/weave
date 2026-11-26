"""Order placement helpers, quiescence, and system-invariant checks (REQ-SYS-1 … REQ-SYS-7)."""

from __future__ import annotations

import time
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from stack import HttpError, Stack

LEGACY_FIELDS = sorted(
    [
        "order_id",
        "customer_id",
        "sku",
        "quantity",
        "amount_minor",
        "currency",
        "status",
        "cancel_reason",
        "created_at",
        "updated_at",
    ]
)
TERMINAL = {"CONFIRMED", "CANCELLED"}


class CheckFailed(AssertionError):
    pass


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise CheckFailed(msg)


@dataclass
class Tracker:
    """Ground truth the tests set up: initial stock per SKU and every order they placed."""

    stock: dict[str, int] = field(default_factory=dict)
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    # SKUs touched by orders injected directly into inventory-service (no order-service order).
    injected_skus: set[str] = field(default_factory=set)


def fresh_sku(prefix: str = "REF") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"


_amount_counter = [100_000]


def fresh_amount() -> int:
    _amount_counter[0] += 7
    return _amount_counter[0] + int(uuid.uuid4().int % 50_000) * 10


def set_stock(stack: Stack, tracker: Tracker, sku: str, qty: int) -> None:
    status, body = stack.call(
        "inventory-service", "POST", "/admin/stock", {"sku": sku, "quantity": qty}
    )
    require(status == 200, f"POST /admin/stock -> {status} {body}")
    require(
        body == {"sku": sku, "available": qty, "reserved": 0, "sold": 0}, f"stock record {body}"
    )
    tracker.stock[sku] = qty


def place_order(
    stack: Stack,
    tracker: Tracker,
    sku: str,
    qty: int = 1,
    amount: int | None = None,
    currency: str = "EUR",
) -> str:
    amount = amount if amount is not None else fresh_amount()
    body = {
        "customer_id": f"cust-{uuid.uuid4()}",
        "sku": sku,
        "quantity": qty,
        "amount_minor": amount,
        "currency": currency,
    }
    for _attempt in range(20):
        try:
            status, res = stack.call(
                "order-service",
                "POST",
                "/v1/orders",
                body,
                headers={"idempotency-key": f"ref-{body['customer_id']}"},
            )
        except HttpError:
            time.sleep(0.2)
            continue
        if status in (200, 201):
            oid = res["order_id"]
            tracker.orders[oid] = {
                "sku": sku,
                "quantity": qty,
                "amount_minor": amount,
                "currency": currency,
            }
            return oid
        time.sleep(0.2)
    raise CheckFailed(f"could not place order {body}")


def place_many(
    stack: Stack, tracker: Tracker, specs: list[tuple[str, int]], parallel: int = 20
) -> list[str]:
    with ThreadPoolExecutor(max_workers=parallel) as ex:
        return list(ex.map(lambda s: place_order(stack, tracker, s[0], s[1]), specs))


def cancel_order(stack: Stack, order_id: str) -> int:
    status, body = stack.call("order-service", "POST", f"/v1/orders/{order_id}/cancel")
    require(status in (200, 409), f"cancel {order_id} -> {status} {body}")
    if status == 200:
        require(body == {"order_id": order_id, "status": "CANCELLED"}, f"cancel body {body}")
    else:
        require(body == {"error": "not_cancellable"}, f"cancel body {body}")
    return status


def reset_faults(stack: Stack) -> None:
    stack.call("chaos-transport", "POST", "/admin/faults", {})
    stack.call("fake-gateway", "POST", "/admin/faults", {})


def admin_orders(stack: Stack) -> dict[str, dict[str, Any]]:
    status, body = stack.call("order-service", "GET", "/admin/orders", timeout=30)
    require(status == 200, f"/admin/orders -> {status}")
    return {o["order_id"]: o for o in body["orders"]}


def payment_of(stack: Stack, order_id: str) -> tuple[int, Any]:
    return stack.call("payment-service", "GET", f"/payments/{order_id}")


def quiet_snapshot(stack: Stack, tracker: Tracker) -> tuple[bool, str]:
    """True when the system has settled; otherwise a description of what is still moving."""
    try:
        _, t = stack.call("chaos-transport", "GET", "/admin/stats")
        if t["in_flight"] != 0 or t["scheduled_replays"] != 0:
            return False, f"transport in_flight={t['in_flight']} replays={t['scheduled_replays']}"
        _, p = stack.call("event-delivery", "GET", "/admin/pending")
        if p["pending"] != 0:
            return False, f"event-delivery pending={p['pending']}"
        _, o = stack.call("order-service", "GET", "/admin/outbox")
        if o["pending"] != 0:
            return False, f"order outbox pending={o['pending']}"
        orders = admin_orders(stack)
        open_orders = [
            oid for oid in tracker.orders if orders.get(oid, {}).get("status") not in TERMINAL
        ]
        if open_orders:
            return (
                False,
                f"{len(open_orders)} orders not terminal (e.g. {open_orders[0]} "
                f"{orders.get(open_orders[0], {}).get('state')})",
            )
        for oid, o in orders.items():
            if oid not in tracker.orders:
                continue
            status, pay = payment_of(stack, oid)
            if status == 404:
                continue
            if pay["status"] == "pending":
                return False, f"payment {oid} pending"
            if o["status"] == "CANCELLED" and pay["status"] == "captured":
                return False, f"payment {oid} captured but order cancelled (refund pending)"
        for sku in tracker.stock:
            _, s = stack.call("inventory-service", "GET", f"/stock/{sku}")
            if s["reserved"] != 0:
                return False, f"stock {sku} reserved={s['reserved']}"
    except (HttpError, KeyError, TypeError) as e:
        return False, f"probe failed: {e}"
    return True, "quiet"


def wait_quiescent(stack: Stack, tracker: Tracker, timeout_s: float = 90.0) -> float:
    """Waits for two consecutive quiet snapshots. Returns the seconds it took."""
    start = time.monotonic()
    quiet_in_row = 0
    last = ""
    while True:
        ok, last = quiet_snapshot(stack, tracker)
        quiet_in_row = quiet_in_row + 1 if ok else 0
        if quiet_in_row >= 2:
            return time.monotonic() - start
        if time.monotonic() - start > timeout_s:
            raise CheckFailed(f"system did not settle within {timeout_s}s: {last}")
        time.sleep(0.5 if ok else 0.3)


def check_invariants(stack: Stack, tracker: Tracker) -> dict[str, int]:
    """Check REQ-SYS-1 … REQ-SYS-5 over every order the suite placed; return outcome counts."""
    orders = admin_orders(stack)
    _, ledger = stack.call("fake-gateway", "GET", "/admin/ledger", timeout=30)
    entries = ledger["entries"]
    by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in entries:
        by_order[e["order_id"]].append(e)

    counts: dict[str, int] = defaultdict(int)
    confirmed_qty: dict[str, int] = defaultdict(int)
    for oid, spec in tracker.orders.items():
        require(oid in orders, f"order {oid} missing from /admin/orders")
        o = orders[oid]
        require(o["status"] in TERMINAL, f"order {oid} not terminal: {o['state']}")
        counts[f"{o['status']}:{o['cancel_reason']}"] += 1
        ops = by_order.get(oid, [])
        auths = [e for e in ops if e["kind"] == "authorize"]
        caps = [e for e in ops if e["kind"] == "capture"]
        refs = [e for e in ops if e["kind"] == "refund"]
        voids = [e for e in ops if e["kind"] == "void"]
        net = sum(e["amount_minor"] for e in caps) - sum(e["amount_minor"] for e in refs)
        for e in ops:
            counts[f"ledger:{e['kind']}"] += 1
        # REQ-SYS-1
        require(len(caps) <= 1, f"order {oid} captured {len(caps)} times")
        require(
            len(refs) <= len(caps), f"order {oid} has {len(refs)} refunds for {len(caps)} captures"
        )
        require(net <= spec["amount_minor"], f"order {oid} net charge {net} > amount")
        # Reference hygiene: one authorization per order, every authorization captured or voided.
        require(len(auths) <= 1, f"order {oid} authorized {len(auths)} times")
        for a in auths:
            aid = a["authorization_id"]
            closed = any(c["authorization_id"] == aid for c in caps) or any(
                v["authorization_id"] == aid for v in voids
            )
            require(closed, f"order {oid}: authorization {aid} neither captured nor voided")
        for e in ops:
            require(
                e["amount_minor"] == spec["amount_minor"] and e["currency"] == spec["currency"],
                f"order {oid}: ledger entry with amount {e['amount_minor']} {e['currency']}",
            )
        status, pay = payment_of(stack, oid)
        if o["status"] == "CONFIRMED":
            # REQ-SYS-3
            require(
                len(caps) == 1 and caps[0]["amount_minor"] == spec["amount_minor"],
                f"confirmed order {oid} captures {caps}",
            )
            require(not refs, f"confirmed order {oid} was refunded")
            require(
                o["payment_id"] == caps[0]["capture_id"], f"order {oid} payment_id != capture_id"
            )
            require(
                status == 200
                and pay["status"] == "captured"
                and pay["payment_id"] == caps[0]["capture_id"],
                f"payment of confirmed {oid}: {status} {pay}",
            )
            confirmed_qty[spec["sku"]] += spec["quantity"]
        else:
            # REQ-SYS-4
            require(net == 0, f"cancelled order {oid} has net charge {net}")
            require(
                status == 404 or pay["status"] in ("failed", "voided", "refunded"),
                f"payment of cancelled {oid}: {status} {pay}",
            )
            if caps:
                require(
                    status == 200 and pay["status"] == "refunded",
                    f"captured+cancelled {oid}: {pay}",
                )
        if status == 200:
            require(
                pay["amount_minor"] == spec["amount_minor"] and pay["currency"] == spec["currency"],
                f"payment {oid} amount {pay}",
            )
            require(
                sorted(pay) == ["amount_minor", "currency", "order_id", "payment_id", "status"],
                f"payment {oid} fields {sorted(pay)}",
            )

    # REQ-SYS-2 and the stock half of REQ-SYS-3
    for sku, initial in tracker.stock.items():
        status, s = stack.call("inventory-service", "GET", f"/stock/{sku}")
        require(status == 200, f"stock {sku} -> {status}")
        require(min(s["available"], s["reserved"], s["sold"]) >= 0, f"negative stock {s}")
        require(
            s["available"] + s["reserved"] + s["sold"] == initial,
            f"stock {sku} not conserved: {s} vs {initial}",
        )
        require(s["reserved"] == 0, f"stock {sku} still reserved: {s}")
        require(
            s["sold"] == confirmed_qty.get(sku, 0),
            f"stock {sku} sold {s['sold']} != confirmed {confirmed_qty.get(sku, 0)}",
        )
        require(s["sold"] <= initial, f"stock {sku} oversold")

    # REQ-SYS-5 on a sample of orders
    for oid in list(tracker.orders)[-5:]:
        status, body = stack.call("order-service", "GET", f"/v1/orders/{oid}")
        require(status == 200 and sorted(body) == LEGACY_FIELDS, f"legacy shape of {oid}: {body}")
        require(body["status"] in TERMINAL, f"legacy status {body['status']}")
        require(
            (body["cancel_reason"] is None) == (body["status"] == "CONFIRMED"),
            f"cancel_reason {body}",
        )
    return dict(counts)
