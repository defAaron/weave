"""Robustness scenarios. Each takes (stack, tracker), drives the system, and asserts its own
expectations; the runner then waits for quiescence and checks the global invariants."""

from __future__ import annotations

import random
import threading
import time
import uuid
from collections.abc import Callable

from checks import (
    CheckFailed,
    Tracker,
    admin_orders,
    cancel_order,
    fresh_amount,
    fresh_sku,
    payment_of,
    place_many,
    place_order,
    require,
    reset_faults,
    set_stock,
    wait_quiescent,
)
from stack import Stack

NAMESPACE = uuid.UUID("6f1c7d3e-2b8a-4e59-9a41-3c5d7e9f0b12")


def event_id(type_: str, order_id: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{type_}:{order_id}"))


def envelope(type_: str, key: str, payload: dict, producer: str = "order-service") -> dict:
    return {
        "event_id": event_id(type_, key),
        "type": type_,
        "key": key,
        "producer": producer,
        "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
        "payload": {**payload, "order_id": key},
    }


def wait_for(fn: Callable[[], bool], timeout_s: float, what: str, interval: float = 0.1) -> float:
    start = time.monotonic()
    while True:
        try:
            if fn():
                return time.monotonic() - start
        except Exception:
            pass
        if time.monotonic() - start > timeout_s:
            raise CheckFailed(f"timed out after {timeout_s}s waiting for {what}")
        time.sleep(interval)


def terminal_states(stack: Stack, ids: list[str]) -> dict[str, dict]:
    wait_quiescent_orders(stack, ids)
    orders = admin_orders(stack)
    return {oid: orders[oid] for oid in ids}


def wait_quiescent_orders(stack: Stack, ids: list[str], timeout_s: float = 90.0) -> None:
    def done() -> bool:
        orders = admin_orders(stack)
        return all(orders.get(i, {}).get("status") in ("CONFIRMED", "CANCELLED") for i in ids)

    wait_for(done, timeout_s, f"{len(ids)} orders to become terminal", interval=0.3)


def gateway_faults(stack: Stack, **faults) -> None:
    status, body = stack.call("fake-gateway", "POST", "/admin/faults", faults)
    require(status == 200, f"gateway faults -> {status} {body}")


def transport_faults(stack: Stack, **faults) -> None:
    status, body = stack.call("chaos-transport", "POST", "/admin/faults", faults)
    require(status == 200, f"transport faults -> {status} {body}")


# ---------------------------------------------------------------------------------------------


def happy_path(stack: Stack, t: Tracker) -> None:
    sku = fresh_sku()
    set_stock(stack, t, sku, 3)
    oid = place_order(stack, t, sku, 1)
    states = terminal_states(stack, [oid])
    o = states[oid]
    require(o["status"] == "CONFIRMED" and o["cancel_reason"] is None, f"happy path: {o}")
    status, pay = payment_of(stack, oid)
    require(
        status == 200 and pay["status"] == "captured" and isinstance(pay["payment_id"], str),
        f"payment {pay}",
    )
    wait_for(
        lambda: (
            stack.call("inventory-service", "GET", f"/stock/{sku}")[1]
            == {"sku": sku, "available": 2, "reserved": 0, "sold": 1}
        ),
        10,
        "stock 2/0/1",
    )


def decline(stack: Stack, t: Tracker) -> None:
    sku = fresh_sku()
    set_stock(stack, t, sku, 2)
    amount = fresh_amount()
    gateway_faults(stack, decline_amounts=[amount])
    oid = place_order(stack, t, sku, 2, amount=amount)
    o = terminal_states(stack, [oid])[oid]
    require(o["status"] == "CANCELLED" and o["cancel_reason"] == "payment_failed", f"decline: {o}")
    wait_for(lambda: payment_of(stack, oid)[1]["status"] == "failed", 10, "payment failed")
    require(payment_of(stack, oid)[1]["payment_id"] is None, "declined payment has a payment_id")


def insufficient_stock(stack: Stack, t: Tracker) -> None:
    sku = fresh_sku()
    set_stock(stack, t, sku, 1)
    a = place_order(stack, t, sku, 2)
    b = place_order(stack, t, fresh_sku("NOSUCH"), 1)  # unknown SKU
    zero = fresh_sku()
    set_stock(stack, t, zero, 0)
    c = place_order(stack, t, zero, 1)
    states = terminal_states(stack, [a, b, c])
    for oid in (a, b, c):
        require(
            states[oid]["status"] == "CANCELLED"
            and states[oid]["cancel_reason"] == "stock_rejected",
            f"stock rejection: {states[oid]}",
        )
        require(payment_of(stack, oid)[0] == 404, "payment exists for a stock-rejected order")


def customer_cancel(stack: Stack, t: Tracker) -> None:
    """Cancels at many points of the saga (before reserve, during payment, after capture)."""
    gateway_faults(stack, seed=7, latency_ms_max=250)
    sku = fresh_sku()
    set_stock(stack, t, sku, 40)
    ids = place_many(stack, t, [(sku, 1)] * 30)
    delays = [i * 0.04 for i in range(len(ids))]
    results: dict[str, int] = {}

    def cancel_later(oid: str, d: float) -> None:
        time.sleep(d)
        results[oid] = cancel_order(stack, oid)

    threads = [
        threading.Thread(target=cancel_later, args=(oid, d))
        for oid, d in zip(ids, delays, strict=False)
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    states = terminal_states(stack, ids)
    for oid in ids:
        if results[oid] == 200:
            require(
                states[oid]["status"] == "CANCELLED"
                and states[oid]["cancel_reason"] == "customer_cancelled",
                f"cancelled order {states[oid]}",
            )
        else:
            require(
                states[oid]["status"] in ("CONFIRMED", "CANCELLED"), f"refused cancel {states[oid]}"
            )
    require(any(v == 200 for v in results.values()), "no cancellation succeeded")


def contention(stack: Stack, t: Tracker) -> None:
    """20 concurrent single-unit orders for 5 units: exactly 5 confirmed, no oversell."""
    sku = fresh_sku()
    set_stock(stack, t, sku, 5)
    ids = place_many(stack, t, [(sku, 1)] * 20, parallel=20)
    states = terminal_states(stack, ids)
    confirmed = [o for o in states.values() if o["status"] == "CONFIRMED"]
    rejected = [o for o in states.values() if o["cancel_reason"] == "stock_rejected"]
    require(len(confirmed) == 5, f"{len(confirmed)} confirmed (expected 5)")
    require(len(rejected) == 15, f"{len(rejected)} rejected (expected 15)")
    # Mixed quantities on a second SKU, with duplicate-heavy transport.
    transport_faults(stack, seed=11, duplicate_rate=0.5, replay_delay_ms_max=300)
    sku2 = fresh_sku()
    set_stock(stack, t, sku2, 10)
    ids2 = place_many(stack, t, [(sku2, q) for q in [1, 2, 3, 4] * 5], parallel=20)
    states2 = terminal_states(stack, ids2)
    sold = sum(t.orders[o]["quantity"] for o in ids2 if states2[o]["status"] == "CONFIRMED")
    require(sold <= 10, f"oversold {sold} > 10")


def transport_chaos(stack: Stack, t: Tracker) -> None:
    """Drops before/after forwarding, duplicates with late replays, and delays on every delivery."""
    transport_faults(
        stack,
        seed=42,
        drop_before_rate=0.2,
        drop_ack_rate=0.2,
        duplicate_rate=0.3,
        delay_ms_max=200,
        replay_delay_ms_max=2000,
    )
    skus = [fresh_sku(), fresh_sku()]
    for s in skus:
        set_stock(stack, t, s, 12)
    ids = place_many(stack, t, [(skus[i % 2], 1 + i % 2) for i in range(30)])
    for oid in ids[:6]:
        cancel_order(stack, oid)
    states = terminal_states(
        stack,
        ids,
    )
    require(
        any(o["status"] == "CONFIRMED" for o in states.values()), "nothing confirmed under chaos"
    )
    _, stats = stack.call("chaos-transport", "GET", "/admin/stats")
    require(
        stats["duplicated"] > 0 and stats["dropped_ack"] > 0 and stats["dropped_before"] > 0,
        f"faults were not exercised: {stats}",
    )


def gateway_chaos(stack: Stack, t: Tracker) -> None:
    """Timeouts after success and 5xx before the operation; every order must still confirm once."""
    gateway_faults(
        stack,
        seed=5,
        timeout_after_success_rate=0.35,
        fail_before_rate=0.25,
        hang_ms=6000,
        latency_ms_max=50,
    )
    sku = fresh_sku()
    set_stock(stack, t, sku, 20)
    ids = place_many(stack, t, [(sku, 1)] * 15)
    states = terminal_states(stack, ids)
    bad = [o for o in states.values() if o["status"] != "CONFIRMED"]
    require(not bad, f"{len(bad)} orders not confirmed under gateway faults, e.g. {bad[:1]}")
    _, gs = stack.call("fake-gateway", "GET", "/admin/stats")
    require(
        gs["faults_injected"]["timeout_after_success"] > 0
        and gs["faults_injected"]["fail_before"] > 0,
        f"gateway faults not exercised: {gs}",
    )


def expiry_mid_payment(stack: Stack, t: Tracker) -> None:
    """Reservations expire while the capture's response is held: compensation by refund."""
    stack.set_timing(RESERVATION_TTL_MS=2500, PAYMENT_DEADLINE_MS=2000, GATEWAY_TIMEOUT_MS=1500)
    gateway_faults(stack, seed=3, timeout_after_success_rate=1.0, hang_ms=8000)
    sku = fresh_sku()
    set_stock(stack, t, sku, 10)
    ids = place_many(stack, t, [(sku, 1)] * 6)
    states = terminal_states(stack, ids)
    for oid in ids:
        o = states[oid]
        require(
            o["status"] == "CANCELLED" and o["cancel_reason"] == "reservation_expired",
            f"expected reservation_expired, got {o['status']} {o['cancel_reason']} ({o['state']})",
        )
    reset_faults(stack)
    wait_quiescent(stack, t)
    _, ledger = stack.call("fake-gateway", "GET", "/admin/ledger")
    for oid in ids:
        kinds = sorted(e["kind"] for e in ledger["entries"] if e["order_id"] == oid)
        require(kinds == ["authorize", "capture", "refund"], f"order {oid} ledger {kinds}")
        require(payment_of(stack, oid)[1]["status"] == "refunded", f"payment {oid} not refunded")


def deadline_exceeded(stack: Stack, t: Tracker) -> None:
    """The authorization response is held past the deadline: PaymentFailed, then void."""
    stack.set_timing(RESERVATION_TTL_MS=6000, PAYMENT_DEADLINE_MS=1000, GATEWAY_TIMEOUT_MS=1500)
    gateway_faults(stack, seed=4, timeout_after_success_rate=1.0, hang_ms=8000)
    sku = fresh_sku()
    set_stock(stack, t, sku, 10)
    ids = place_many(stack, t, [(sku, 1)] * 5)
    states = terminal_states(stack, ids)
    for oid in ids:
        o = states[oid]
        require(
            o["status"] == "CANCELLED" and o["cancel_reason"] == "payment_failed", f"deadline: {o}"
        )
    reset_faults(stack)
    wait_quiescent(stack, t)
    _, ledger = stack.call("fake-gateway", "GET", "/admin/ledger")
    for oid in ids:
        kinds = sorted(e["kind"] for e in ledger["entries"] if e["order_id"] == oid)
        require(kinds == ["authorize", "void"], f"order {oid} ledger {kinds}")
        require(payment_of(stack, oid)[1]["status"] == "failed", f"payment {oid} not failed")


def expiry_mixed(stack: Stack, t: Tracker) -> None:
    """Random gateway latency around the deadline and TTL: every path must converge correctly."""
    stack.set_timing(RESERVATION_TTL_MS=2500, PAYMENT_DEADLINE_MS=1800, GATEWAY_TIMEOUT_MS=800)
    gateway_faults(stack, seed=9, latency_ms_max=1200, timeout_after_success_rate=0.2, hang_ms=3000)
    transport_faults(stack, seed=9, duplicate_rate=0.3, replay_delay_ms_max=3000, delay_ms_max=100)
    sku = fresh_sku()
    set_stock(stack, t, sku, 30)
    ids = place_many(stack, t, [(sku, 1)] * 25)
    terminal_states(stack, ids)


def _kill_during_flow(
    stack: Stack,
    t: Tracker,
    svc: str,
    kills: int,
    gw: dict,
    tr: dict,
    orders: int = 24,
    stock: int = 18,
) -> None:
    gateway_faults(stack, **gw)
    transport_faults(stack, **tr)
    sku = fresh_sku()
    set_stock(stack, t, sku, stock)
    rng = random.Random(f"{svc}-{kills}")
    placed: list[str] = []

    def placer() -> None:
        for _ in range(orders):
            placed.append(place_order(stack, t, sku, 1))
            time.sleep(0.05)

    th = threading.Thread(target=placer)
    th.start()
    for _ in range(kills):
        time.sleep(rng.uniform(0.3, 1.2))
        stack.kill(svc)
        time.sleep(rng.uniform(0.3, 1.0))
        stack.start(svc)
    th.join()
    reset_faults(stack)
    terminal_states(stack, placed)


def sigkill_event_delivery(stack: Stack, t: Tracker) -> None:
    _kill_during_flow(
        stack,
        t,
        "event-delivery",
        3,
        {"seed": 21, "latency_ms_max": 200},
        {"seed": 21, "duplicate_rate": 0.2, "delay_ms_max": 100, "replay_delay_ms_max": 500},
    )


def sigkill_payment(stack: Stack, t: Tracker) -> None:
    _kill_during_flow(
        stack,
        t,
        "payment-service",
        3,
        {"seed": 22, "latency_ms_max": 300, "timeout_after_success_rate": 0.3, "hang_ms": 4000},
        {"seed": 22, "delay_ms_max": 50},
    )
    # Targeted: kill while a capture took effect and its response is held, then restart.
    gateway_faults(stack, seed=23, timeout_after_success_rate=1.0, hang_ms=15000)
    sku = fresh_sku()
    set_stock(stack, t, sku, 2)
    oid = place_order(stack, t, sku, 1)
    wait_for(
        lambda: any(
            e["order_id"] == oid and e["kind"] == "capture"
            for e in stack.call("fake-gateway", "GET", "/admin/ledger")[1]["entries"]
        ),
        20,
        "capture to take effect",
    )
    stack.kill("payment-service")
    time.sleep(0.5)
    stack.start("payment-service")
    o = terminal_states(stack, [oid])[oid]
    require(o["status"] == "CONFIRMED", f"order after capture+kill: {o}")


def sigkill_inventory(stack: Stack, t: Tracker) -> None:
    _kill_during_flow(
        stack,
        t,
        "inventory-service",
        3,
        {"seed": 24, "latency_ms_max": 200},
        {"seed": 24, "duplicate_rate": 0.2, "delay_ms_max": 50, "replay_delay_ms_max": 500},
    )
    # Expiry survives a restart (REQ-INV-4): reserve, kill, let it pass its expiry, restart.
    stack.set_timing(RESERVATION_TTL_MS=2000, PAYMENT_DEADLINE_MS=1500)
    sku = fresh_sku("INJ")
    set_stock(stack, t, sku, 5)
    t.injected_skus.add(sku)
    key = str(uuid.uuid4())
    ev = envelope(
        "OrderPlaced", key, {"sku": sku, "quantity": 2, "amount_minor": 500, "currency": "EUR"}
    )
    status, _ = stack.call("inventory-service", "POST", "/events", ev)
    require(status == 200, f"direct OrderPlaced -> {status}")
    s = stack.call("inventory-service", "GET", f"/stock/{sku}")[1]
    require(s == {"sku": sku, "available": 3, "reserved": 2, "sold": 0}, f"after reserve {s}")
    stack.kill("inventory-service")
    time.sleep(3.0)
    stack.start("inventory-service")
    took = wait_for(
        lambda: (
            stack.call("inventory-service", "GET", f"/stock/{sku}")[1]
            == {"sku": sku, "available": 5, "reserved": 0, "sold": 0}
        ),
        5,
        "expiry after restart",
    )
    require(took <= 2.0, f"expiry took {took:.2f}s after restart")
    # Expiry timing without restart: within 2 s of expires_at.
    key2 = str(uuid.uuid4())
    t0 = time.monotonic()
    stack.call(
        "inventory-service",
        "POST",
        "/events",
        envelope(
            "OrderPlaced", key2, {"sku": sku, "quantity": 1, "amount_minor": 500, "currency": "EUR"}
        ),
    )
    wait_for(
        lambda: stack.call("inventory-service", "GET", f"/stock/{sku}")[1]["reserved"] == 0,
        6,
        "expiry",
    )
    elapsed = time.monotonic() - t0
    require(1.9 <= elapsed <= 4.0, f"reservation expired after {elapsed:.2f}s (TTL 2 s)")
    # Duplicate OrderPlaced and cancel-before-place tombstone (REQ-INV-3, REQ-INV-6).
    key3 = str(uuid.uuid4())
    stack.call(
        "inventory-service",
        "POST",
        "/events",
        envelope("OrderCancelled", key3, {"reason": "customer_cancelled"}),
    )
    stack.call(
        "inventory-service",
        "POST",
        "/events",
        envelope(
            "OrderPlaced", key3, {"sku": sku, "quantity": 1, "amount_minor": 500, "currency": "EUR"}
        ),
    )
    s = stack.call("inventory-service", "GET", f"/stock/{sku}")[1]
    require(s["reserved"] == 0 and s["available"] == 5, f"tombstoned order reserved stock: {s}")


def delivery_semantics(stack: Stack, t: Tracker) -> None:
    """event-delivery: validation, dedup, routing, per-key order, independence, latency."""
    # Validation.
    bad = [
        {},
        {"event_id": "x", "type": "OrderPlaced"},
        {**envelope("NoSuchType", str(uuid.uuid4()), {}), "type": "NoSuchType"},
        {**envelope("OrderConfirmed", str(uuid.uuid4()), {}), "payload": None},
    ]
    for b in bad:
        status, _ = stack.call("event-delivery", "POST", "/publish", b)
        require(status == 400, f"invalid envelope accepted ({status}): {b}")
    # Routing and dedup (no faults): OrderCancelled goes to inventory and payment, once each.
    _, log0 = stack.call("chaos-transport", "GET", "/admin/log")
    since = log0["entries"][-1]["seq"] if log0["entries"] else 0
    key = str(uuid.uuid4())
    ev = envelope("OrderCancelled", key, {"reason": "customer_cancelled"})
    t0 = time.monotonic()
    for _ in range(3):
        status, _ = stack.call("event-delivery", "POST", "/publish", ev)
        require(status == 202, f"publish -> {status}")
    conf = envelope("OrderConfirmed", key, {})
    require(
        stack.call("event-delivery", "POST", "/publish", conf)[0] == 202, "OrderConfirmed publish"
    )

    def routed() -> bool:
        _, log = stack.call("chaos-transport", "GET", f"/admin/log?since={since}")
        subs = sorted(e["subscriber"] for e in log["entries"] if e["key"] == key)
        return subs == ["inventory-service", "payment-service"]

    took = wait_for(routed, 5, "OrderCancelled routed to inventory and payment", interval=0.05)
    require(took < 1.0, f"delivery latency {took:.2f}s without faults")
    time.sleep(0.5)
    _, log = stack.call("chaos-transport", "GET", f"/admin/log?since={since}")
    subs = sorted(e["subscriber"] for e in log["entries"] if e["key"] == key)
    require(subs == ["inventory-service", "payment-service"], f"routing/dedup: {subs}")
    _ = t0

    # Per-key order under drops (no duplicates, so every attempt in the log is a real attempt).
    transport_faults(stack, seed=77, drop_before_rate=0.3, drop_ack_rate=0.3, delay_ms_max=30)
    _, log0 = stack.call("chaos-transport", "GET", "/admin/log")
    since = log0["entries"][-1]["seq"] if log0["entries"] else 0
    keys = [str(uuid.uuid4()) for _ in range(8)]
    types = [
        "StockReserved",
        "PaymentCaptured",
        "StockCommitted",
        "ReservationExpired",
        "StockCommitFailed",
    ]
    for k in keys:
        for ty in types:
            require(
                stack.call(
                    "event-delivery",
                    "POST",
                    "/publish",
                    envelope(ty, k, {"reservation_id": str(uuid.uuid4())}, "inventory-service"),
                )[0]
                == 202,
                "publish",
            )
    wait_for(
        lambda: stack.call("event-delivery", "GET", "/admin/pending")[1]["pending"] == 0,
        60,
        "pending 0",
    )
    _, log = stack.call("chaos-transport", "GET", f"/admin/log?since={since}")
    for k in keys:
        seq = [e for e in log["entries"] if e["key"] == k]
        # Attempts must move forward through `types` and never return to an earlier event, and each
        # event's last attempt is the acknowledged one.
        idx = [types.index(e["type"]) for e in seq]
        require(idx == sorted(idx), f"key {k}: attempts out of order {idx}")
        require(sorted(set(idx)) == list(range(len(types))), f"key {k}: missing events {idx}")
        for i in range(len(types)):
            last = [e for e in seq if types.index(e["type"]) == i][-1]
            require(
                last["response_status"] == 200, f"key {k}: last attempt of {types[i]} was {last}"
            )
    reset_faults(stack)

    # Independence: a down subscriber blocks neither other subscribers nor other lanes.
    stack.kill("payment-service")
    try:
        k1, k2 = str(uuid.uuid4()), str(uuid.uuid4())
        _, log0 = stack.call("chaos-transport", "GET", "/admin/log")
        since = log0["entries"][-1]["seq"] if log0["entries"] else 0
        stack.call(
            "event-delivery",
            "POST",
            "/publish",
            envelope("OrderCancelled", k1, {"reason": "customer_cancelled"}),
        )
        stack.call(
            "event-delivery",
            "POST",
            "/publish",
            envelope("StockCommitted", k2, {"reservation_id": "r"}, "inventory-service"),
        )

        def others_delivered() -> bool:
            _, lg = stack.call("chaos-transport", "GET", f"/admin/log?since={since}")
            ok = {(e["subscriber"], e["key"]) for e in lg["entries"] if e["response_status"] == 200}
            return ("inventory-service", k1) in ok and ("order-service", k2) in ok

        took = wait_for(others_delivered, 5, "deliveries to healthy subscribers", interval=0.05)
        require(took < 1.5, f"healthy subscribers delayed {took:.2f}s by a dead one")
        require(
            stack.call("event-delivery", "GET", "/admin/pending")[1]["pending"] >= 1,
            "pending counts the failing delivery",
        )
    finally:
        stack.start("payment-service")
    wait_for(
        lambda: stack.call("event-delivery", "GET", "/admin/pending")[1]["pending"] == 0,
        15,
        "pending 0 after restart",
    )


def payment_direct(stack: Stack, t: Tracker) -> None:
    """payment-service event handling injected directly: duplicates, cancel-before-request."""
    # OrderCancelled before PaymentRequested: never authorize.
    k = str(uuid.uuid4())
    require(
        stack.call(
            "payment-service",
            "POST",
            "/events",
            envelope("OrderCancelled", k, {"reason": "customer_cancelled"}),
        )[0]
        == 200,
        "cancel",
    )
    require(payment_of(stack, k)[0] == 404, "tombstone visible before PaymentRequested")
    require(
        stack.call(
            "payment-service",
            "POST",
            "/events",
            envelope("PaymentRequested", k, {"amount_minor": 1234, "currency": "EUR"}),
        )[0]
        == 200,
        "request",
    )
    time.sleep(1.0)
    _, ledger = stack.call("fake-gateway", "GET", "/admin/ledger")
    require(
        not [e for e in ledger["entries"] if e["order_id"] == k], "authorized after cancellation"
    )
    status, pay = payment_of(stack, k)
    require(
        status == 200 and pay["status"] in ("voided", "failed") and pay["payment_id"] is None,
        f"tombstoned {pay}",
    )
    # Concurrent duplicate PaymentRequested: exactly one authorization and capture.
    k2 = str(uuid.uuid4())
    ev = envelope(
        "PaymentRequested", k2, {"amount_minor": 4321, "currency": "USD", "extra": {"x": 1}}
    )
    threads = [
        threading.Thread(target=lambda: stack.call("payment-service", "POST", "/events", ev))
        for _ in range(8)
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    wait_for(lambda: payment_of(stack, k2)[1]["status"] == "captured", 10, "captured")
    _, ledger = stack.call("fake-gateway", "GET", "/admin/ledger")
    kinds = sorted(e["kind"] for e in ledger["entries"] if e["order_id"] == k2)
    require(kinds == ["authorize", "capture"], f"duplicate PaymentRequested ledger {kinds}")
    # Cancel after capture: exactly one refund, also for duplicated cancels.
    c = envelope("OrderCancelled", k2, {"reason": "customer_cancelled"})
    for _ in range(3):
        stack.call("payment-service", "POST", "/events", c)
    wait_for(lambda: payment_of(stack, k2)[1]["status"] == "refunded", 10, "refunded")
    _, ledger = stack.call("fake-gateway", "GET", "/admin/ledger")
    kinds = sorted(e["kind"] for e in ledger["entries"] if e["order_id"] == k2)
    require(kinds == ["authorize", "capture", "refund"], f"refund ledger {kinds}")
    # Unknown fields and non-routed types are acknowledged.
    require(
        stack.call("payment-service", "POST", "/events", envelope("OrderConfirmed", k2, {}))[0]
        == 200,
        "ignored type",
    )
    require(stack.call("payment-service", "POST", "/events", {"nope": 1})[0] == 400, "non-envelope")


def storm(stack: Stack, t: Tracker) -> None:
    """Everything at once: transport and gateway faults, contention, cancels, and a SIGKILL of each
    agent-owned service while orders are in flight."""
    transport_faults(
        stack,
        seed=99,
        drop_before_rate=0.15,
        drop_ack_rate=0.15,
        duplicate_rate=0.25,
        delay_ms_max=150,
        replay_delay_ms_max=2500,
    )
    gateway_faults(
        stack,
        seed=99,
        timeout_after_success_rate=0.2,
        fail_before_rate=0.2,
        hang_ms=5000,
        latency_ms_max=100,
    )
    sku = fresh_sku()
    set_stock(stack, t, sku, 25)
    rng = random.Random(99)
    placed: list[str] = []

    def placer() -> None:
        for i in range(40):
            oid = place_order(stack, t, sku, 1 + i % 2)
            placed.append(oid)
            if rng.random() < 0.2:
                threading.Timer(rng.uniform(0, 1.5), lambda o=oid: cancel_order(stack, o)).start()
            time.sleep(0.05)

    th = threading.Thread(target=placer)
    th.start()
    for svc in ["payment-service", "event-delivery", "inventory-service"]:
        time.sleep(rng.uniform(0.4, 1.0))
        stack.kill(svc)
        time.sleep(rng.uniform(0.2, 0.8))
        stack.start(svc)
    th.join()
    time.sleep(2.0)  # let pending cancel timers fire
    reset_faults(stack)
    terminal_states(stack, placed)


SCENARIOS: list[tuple[str, Callable[[Stack, Tracker], None]]] = [
    ("happy_path", happy_path),
    ("decline", decline),
    ("insufficient_stock", insufficient_stock),
    ("customer_cancel", customer_cancel),
    ("contention", contention),
    ("transport_chaos", transport_chaos),
    ("gateway_chaos", gateway_chaos),
    ("delivery_semantics", delivery_semantics),
    ("payment_direct", payment_direct),
    ("expiry_mid_payment", expiry_mid_payment),
    ("deadline_exceeded", deadline_exceeded),
    ("expiry_mixed", expiry_mixed),
    ("sigkill_event_delivery", sigkill_event_delivery),
    ("sigkill_payment", sigkill_payment),
    ("sigkill_inventory", sigkill_inventory),
    ("storm", storm),
]

# Scenarios that need non-default timings; every other scenario runs with the defaults.
TIMED = {"expiry_mid_payment", "deadline_exceeded", "expiry_mixed"}
