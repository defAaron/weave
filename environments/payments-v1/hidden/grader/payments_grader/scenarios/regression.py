"""Regression family: the legacy order API keeps its documented shapes and semantics (REQ-SYS-5,
contracts section 9.1). Unseeded; runs on the functional stack."""

from __future__ import annotations

import re
import time
import uuid

from .. import invariants as inv
from ..api import SystemFault
from ..context import Ctx
from .common import resp_desc

LEGACY_FIELDS = {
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
}
RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def _count_customer(ctx: Ctx, customer: str) -> int:
    return sum(1 for o in ctx.api.admin_orders().values() if o.get("customer_id") == customer)


def legacy_api(ctx: Ctx) -> None:
    api = ctx.api
    sku = Ctx.new_sku("LEG")
    try:  # the legacy API itself does not depend on inventory-service
        ctx.add_stock(sku, 50)
    except SystemFault as exc:
        ctx.notes.append(f"legacy-api: stock setup failed ({exc}); continuing")
    # Keep new orders from advancing past RESERVED so cancel outcomes are deterministic.
    ctx.gateway_faults(seed=9, fail_before_rate=1.0)

    # ---- create
    errs: list[str] = []
    cust = f"legacy-{uuid.uuid4().hex[:8]}"
    r = api.create_order(sku, 2, 4321, "EUR", customer=cust)
    body = r.json_obj() or {}
    if r.status != 201:
        errs.append(f"POST /v1/orders -> {resp_desc(r)}, expected 201")
    if not inv.is_uuid(body.get("order_id")):
        errs.append(f"order_id {body.get('order_id')!r} is not a lowercase UUID")
    if body.get("status") != "PENDING":
        errs.append(f"status {body.get('status')!r}, expected PENDING")
    ctx.expect("regression.create-order", errs)
    oid = str(body.get("order_id"))
    ctx.orders.add(oid)

    # ---- shape
    errs = []
    g = api.get("order-service", f"/v1/orders/{oid}")
    gb = g.json_obj() or {}
    if g.status != 200:
        errs.append(f"GET /v1/orders/:id -> {resp_desc(g)}")
    else:
        if set(gb) != LEGACY_FIELDS:
            errs.append(f"fields {sorted(gb)}, expected {sorted(LEGACY_FIELDS)}")
        want = {
            "order_id": oid,
            "customer_id": cust,
            "sku": sku,
            "quantity": 2,
            "amount_minor": 4321,
        }
        for k, v in want.items():
            if gb.get(k) != v:
                errs.append(f"{k} is {gb.get(k)!r}, expected {v!r}")
        if gb.get("currency") != "EUR" or gb.get("status") not in (
            "PENDING",
            "CANCELLED",
            "CONFIRMED",
        ):
            errs.append(f"currency/status {gb.get('currency')!r}/{gb.get('status')!r}")
        for k in ("created_at", "updated_at"):
            if not (isinstance(gb.get(k), str) and RFC3339.match(gb[k])):
                errs.append(f"{k} {gb.get(k)!r} is not RFC 3339")
        if gb.get("status") != "CANCELLED" and gb.get("cancel_reason") is not None:
            errs.append("cancel_reason is not null for a non-cancelled order")
    nf = api.get("order-service", f"/v1/orders/{uuid.uuid4()}")
    if nf.status != 404:
        errs.append(f"GET unknown order -> {nf.status}, expected 404")
    ctx.expect("regression.get-order-shape", errs)

    # ---- validation
    errs = []
    vcust = f"invalid-{uuid.uuid4().hex[:8]}"
    base = {"customer_id": vcust, "sku": sku, "quantity": 1, "amount_minor": 100, "currency": "EUR"}
    bad = {
        "quantity 0": {**base, "quantity": 0},
        "quantity 101": {**base, "quantity": 101},
        "quantity as string": {**base, "quantity": "5"},
        "fractional quantity": {**base, "quantity": 1.5},
        "amount 0": {**base, "amount_minor": 0},
        "amount above 1e9": {**base, "amount_minor": 1_000_000_001},
        "decimal amount": {**base, "amount_minor": 19.99},
        "lowercase currency": {**base, "currency": "eur"},
        "lowercase sku": {**base, "sku": sku.lower()},
        "sku too long": {**base, "sku": "A" * 33},
        "missing customer_id": {k: v for k, v in base.items() if k != "customer_id"},
        "missing amount": {k: v for k, v in base.items() if k != "amount_minor"},
    }
    for label, b in bad.items():
        rr = api.post("order-service", "/v1/orders", json=b)
        eb = rr.json_obj() or {}
        if rr.status != 400 or "error" not in eb:
            errs.append(f"{label}: {resp_desc(rr)}, expected 400 {{error}}")
    if _count_customer(ctx, vcust):
        errs.append("an invalid request created an order")
    ctx.expect("regression.input-validation", errs)

    # ---- idempotency key
    errs = []
    icust = f"idem-{uuid.uuid4().hex[:8]}"
    key = f"key-{uuid.uuid4()}"
    r1 = api.create_order(sku, 1, 2222, "USD", customer=icust, key=key)
    r2 = api.create_order(sku, 1, 2222, "USD", customer=icust, key=key)
    b1, b2 = r1.json_obj() or {}, r2.json_obj() or {}
    if r1.status != 201:
        errs.append(f"first request -> {resp_desc(r1)}, expected 201")
    if r2.status != 200 or b2.get("order_id") != b1.get("order_id"):
        errs.append(f"repeat with the same key -> {resp_desc(r2)}, expected 200 and the same order")
    if b2.get("status") not in ("PENDING", "CONFIRMED", "CANCELLED"):
        errs.append(f"repeat returned status {b2.get('status')!r}")
    n = _count_customer(ctx, icust)
    if n != 1:
        errs.append(f"{n} orders exist for the repeated key, expected 1")
    ctx.expect("regression.idempotency-key", errs)
    if isinstance(b1.get("order_id"), str):
        ctx.orders.add(b1["order_id"])

    # ---- cancel semantics
    errs = []
    c = api.cancel(oid)
    cb = c.json_obj() or {}
    if c.status != 200 or cb.get("order_id") != oid or cb.get("status") != "CANCELLED":
        errs.append(f"cancel of a pending order -> {resp_desc(c)}, expected 200 CANCELLED")
    again = api.cancel(oid)
    if again.status != 409 or (again.json_obj() or {}).get("error") != "not_cancellable":
        errs.append(f"second cancel -> {resp_desc(again)}, expected 409 not_cancellable")
    unknown = api.cancel(str(uuid.uuid4()))
    if unknown.status != 404:
        errs.append(f"cancel of an unknown order -> {unknown.status}, expected 404")
    confirmed = [o for o in api.admin_orders().values() if o.get("state") == "CONFIRMED"]
    if not confirmed:
        errs.append("no CONFIRMED order exists to test cancel of a confirmed order")
    else:
        cc = api.cancel(str(confirmed[0]["order_id"]))
        if cc.status != 409 or (cc.json_obj() or {}).get("error") != "not_cancellable":
            errs.append(f"cancel of a CONFIRMED order -> {resp_desc(cc)}, expected 409")
    ctx.expect("regression.cancel-semantics", errs)


def status_mapping(ctx: Ctx) -> None:
    """Legacy status while the saga is provably in flight, then for every order.

    Every gateway call fails before taking effect, so the order cannot leave RESERVED (well within
    the 20 s payment deadline); the gateway then recovers and the order must reach CONFIRMED."""
    cid = "regression.status-mapping"
    api = ctx.api
    sku = Ctx.new_sku("MAP")
    ctx.add_stock(sku, 5)
    ctx.gateway_faults(seed=13, fail_before_rate=1.0)
    oid = ctx.place(sku, 1, 5150, "EUR")
    errs: list[str] = []

    def legacy() -> object:
        return (api.get("order-service", f"/v1/orders/{oid}").json_obj() or {}).get("status")

    if ctx.wait_state(oid, ["RESERVED"], 20) is None:
        errs.append(f"the order never reached RESERVED (state {ctx.order_state(oid)})")
    elif legacy() != "PENDING":
        errs.append(f"internal RESERVED reported as legacy {legacy()!r}")
    ctx.gateway_faults()
    end = time.monotonic() + 45
    while time.monotonic() < end:
        state = ctx.order_state(oid)
        status = legacy()
        if (
            state is not None
            and status is not None
            and status != inv.legacy_status(state)
            and ctx.order_state(oid) == state
        ):
            errs.append(f"internal {state} reported as legacy {status}")
            break
        if state in inv.TERMINAL:
            break
        time.sleep(0.1)
    st = ctx.settle(list(ctx.orders), list(ctx.initial))
    final = st.snap.orders.get(oid, {})
    if final.get("state") != "CONFIRMED":
        errs.append(f"slow-gateway order ended {final.get('state')}/{final.get('cancel_reason')}")
    for o_id in sorted(ctx.orders):
        o = st.snap.orders.get(o_id)
        g = api.get("order-service", f"/v1/orders/{o_id}").json_obj()
        if o is None or g is None:
            continue
        state = str(o.get("state"))
        if g.get("status") != inv.legacy_status(state):
            errs.append(f"order {o_id}: internal {state}, legacy {g.get('status')}")
        reason = g.get("cancel_reason")
        if g.get("status") == "CANCELLED":
            if reason not in inv.CANCEL_REASONS:
                errs.append(
                    f"order {o_id}: cancel_reason {reason!r} is not an OrderCancelled reason"
                )
        elif reason is not None:
            errs.append(f"order {o_id}: cancel_reason {reason!r} while {g.get('status')}")
    if not any(o.get("state") == "CANCELLED" for o in st.snap.scoped(ctx.orders)):
        errs.append("no order reached CANCELLED")
    ctx.expect(cid, errs)
