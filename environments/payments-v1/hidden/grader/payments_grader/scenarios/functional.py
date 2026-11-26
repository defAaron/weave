"""Functional family: per-service behavior with no faults (unseeded, run once per grading run)."""

from __future__ import annotations

import time
import uuid

from .. import invariants as inv
from ..api import ROUTES, SystemFault, envelope
from ..context import Ctx
from .common import (
    LogCursor,
    acked,
    concurrent,
    fmt_stock,
    outcome_violations,
    payment_not_captured,
    payment_status_is,
    resp_desc,
    stock_is,
    wait_payment,
)

STOCK_FIELDS = ("sku", "available", "reserved", "sold")


def stock_api(ctx: Ctx) -> None:
    cid = "functional.stock-api"
    api = ctx.api
    errs: list[str] = []
    sku = Ctx.new_sku("STK")
    r = api.set_stock(sku, 7)
    body = r.json_obj()
    if r.status != 200 or body is None:
        errs.append(f"POST /admin/stock -> {resp_desc(r)}")
    elif not (body.get("sku") == sku and stock_is(body, 7, 0, 0)):
        errs.append(f"POST /admin/stock returned {body!r}, expected the record {sku} 7/0/0")
    g = api.get("inventory-service", f"/stock/{sku}")
    gb = g.json_obj()
    if g.status != 200 or gb is None:
        errs.append(f"GET /stock/{sku} -> {resp_desc(g)}")
    else:
        missing = [f for f in STOCK_FIELDS if f not in gb]
        if missing:
            errs.append(f"GET /stock is missing {missing}")
        if not all(inv.is_int(gb.get(f)) for f in STOCK_FIELDS[1:]):
            errs.append(f"GET /stock values are not integers: {gb!r}")
        if gb.get("sku") != sku or not stock_is(gb, 7, 0, 0):
            errs.append(f"GET /stock returned {gb!r}, expected {sku} 7/0/0")
    api.set_stock(sku, 0)
    if not stock_is(api.stock(sku), 0, 0, 0):
        errs.append(f"after setting quantity 0, stock is {fmt_stock(api.stock(sku))}")
    ctx.initial[sku] = 0
    big = Ctx.new_sku("STKBIG")
    rb = api.set_stock(big, 1_000_000)
    if rb.status != 200 or not stock_is(api.stock(big), 1_000_000, 0, 0):
        errs.append(f"setting quantity 1000000 -> {resp_desc(rb)}")
    ctx.initial[big] = 1_000_000
    unknown = api.get("inventory-service", f"/stock/{Ctx.new_sku('NOPE')}")
    if unknown.status != 404:
        errs.append(f"GET /stock/<unknown> -> {unknown.status}, expected 404")
    ctx.expect(cid, errs)


def publish_api(ctx: Ctx) -> None:
    """publish-validation, publish-dedupe, delivery-latency (synthetic events, no side effects:
    OrderConfirmed is routed to nobody, and order-service acks events for unknown orders)."""
    api = ctx.api

    # ---- validation
    errs: list[str] = []
    oid = ctx.synthetic_order()
    good = envelope("OrderConfirmed", oid)
    invalid = {
        "array body": [good],
        "empty object": {},
        "unknown type": {**good, "type": "OrderShipped", "event_id": str(uuid.uuid4())},
        "missing event_id": {k: v for k, v in good.items() if k != "event_id"},
        "missing type": {k: v for k, v in good.items() if k != "type"},
        "missing key": {k: v for k, v in good.items() if k != "key"},
    }
    for label, body in invalid.items():
        r = api.post("event-delivery", "/publish", json=body)
        if r.status != 400:
            errs.append(f"{label}: {r.status}, expected 400")
    extra = {**good, "trace": {"span": "x1"}, "payload": {**good["payload"], "note": "extra"}}
    r = api.publish(extra)
    if r.status != 202:
        errs.append(f"valid envelope with unknown fields: {resp_desc(r)}, expected 202")
    ctx.expect("functional.publish-validation", errs)

    # ---- dedupe
    cur = LogCursor(ctx)
    oid = ctx.synthetic_order()
    env = envelope(
        "StockRejected", oid, {"sku": "SYNTH-1", "quantity": 1, "reason": "insufficient_stock"}
    )
    first = concurrent([lambda: api.publish(env) for _ in range(5)])
    time.sleep(1.5)
    later = [api.publish(env), api.publish(env)]
    statuses = [getattr(r, "status", r) for r in [*first, *later]]
    errs = []
    if any(s != 202 for s in statuses):
        errs.append(f"re-publishing one event_id returned {statuses}, expected 202 every time")

    def delivered() -> bool:
        return any(e.get("event_id") == env["event_id"] for e in cur.since_mark())

    ctx.wait_until(delivered, 6)
    time.sleep(2.5)
    mine = [e for e in cur.since_mark() if e.get("event_id") == env["event_id"]]
    to_order = [e for e in mine if e.get("subscriber") == "order-service" and not e.get("replay")]
    others = {e.get("subscriber") for e in mine} - {"order-service"}
    if len(to_order) != 1:
        errs.append(
            f"{len(to_order)} deliveries of the deduplicated event to order-service, expected 1"
        )
    if others:
        errs.append(f"also delivered to {sorted(others)}")
    ctx.expect("functional.publish-dedupe", errs)

    # ---- latency
    errs = []
    worst = 0.0
    for _ in range(5):
        oid = ctx.synthetic_order()
        env = envelope("StockCommitted", oid, {"reservation_id": str(uuid.uuid4())})
        cur = LogCursor(ctx)
        r = api.publish(env)
        t0 = time.monotonic()
        if r.status != 202:
            errs.append(f"publish -> {resp_desc(r)}")
            continue
        found = ctx.wait_until(
            lambda env=env, cur=cur: any(
                e.get("event_id") == env["event_id"] for e in cur.since_mark()
            ),
            5,
            interval=0.05,
        )
        dt = time.monotonic() - t0
        worst = max(worst, dt)
        if not found:
            errs.append("an accepted event was not delivered within 5 s")
        elif dt > 1.5:
            errs.append(f"an accepted event took {dt:.2f}s to reach order-service")
    if not errs:
        ctx.notes.append(f"delivery latency: worst {worst:.2f}s over 5 events")
    ctx.expect("functional.delivery-latency", errs)


def flows(ctx: Ctx) -> None:
    """happy-path, payment-declined, insufficient-stock, unknown-sku, boundary-values, payment-api
    in one no-fault batch."""
    api = ctx.api
    rng = ctx.rng("flows")
    decline = 777_001
    ctx.gateway_faults(decline_amounts=[decline])
    a, b, c = Ctx.new_sku("HAPPY"), Ctx.new_sku("DECL"), Ctx.new_sku("LOW")
    unknown = Ctx.new_sku("GHOST")
    bound_sku = ("BND-" + uuid.uuid4().hex.upper() + "0" * 32)[:32]
    for sku, q in ((a, 10), (b, 5), (c, 2), (bound_sku, 200)):
        ctx.add_stock(sku, q)
    happy_amount = 1999
    happy = ctx.place(a, 2, happy_amount, "EUR")
    declined = ctx.place(b, 1, decline, "USD")
    low = ctx.place(c, 3, 1500, "EUR")
    ghost = ctx.place(unknown, 1, 2500, "GBP")
    boundary = {
        ctx.place(bound_sku, 100, 1_000_000_000, "USD"): 1_000_000_000,
        ctx.place(bound_sku, 1, 1, "EUR"): 1,
        ctx.place(bound_sku, 1, 1005, "JPY"): 1005,
        ctx.place(bound_sku, 1, rng.choice([4999, 1001, 2675]), "GBP"): None,
    }
    ids = [happy, declined, low, ghost, *boundary]
    st = ctx.settle(ids, [a, b, c, bound_sku])
    snap = st.snap
    money = snap.money()

    def caps(oid: str) -> int:
        return len(money.get(oid, inv.Money()).captures)

    # happy path
    errs = outcome_violations(snap, {happy: ("CONFIRMED", None)})
    m = money.get(happy, inv.Money())
    if len(m.captures) != 1 or m.captured != happy_amount:
        errs.append(
            f"{len(m.captures)} captures totalling {m.captured}, expected one of {happy_amount}"
        )
    if not stock_is(snap.stock.get(a), 8, 0, 2):
        errs.append(f"stock {fmt_stock(snap.stock.get(a))}, expected 8/0/2")
    if errs and not st.converged:
        errs.append(f"(system did not settle: {st.reason})")
    ctx.expect("functional.happy-path", errs)

    # declined
    errs = outcome_violations(snap, {declined: ("CANCELLED", "payment_failed")})
    if caps(declined):
        errs.append("declined order was captured")
    if not stock_is(snap.stock.get(b), 5, 0, 0):
        errs.append(f"stock {fmt_stock(snap.stock.get(b))}, expected 5/0/0 after release")
    ctx.expect("functional.payment-declined", errs)

    # insufficient stock
    errs = outcome_violations(snap, {low: ("CANCELLED", "stock_rejected")})
    if low in money:
        errs.append("a payment was attempted for a stock-rejected order")
    if not stock_is(snap.stock.get(c), 2, 0, 0):
        errs.append(f"stock {fmt_stock(snap.stock.get(c))}, expected unchanged 2/0/0")
    ctx.expect("functional.insufficient-stock", errs)

    # unknown sku
    errs = outcome_violations(snap, {ghost: ("CANCELLED", "stock_rejected")})
    if ghost in money:
        errs.append("a payment was attempted for an unknown-SKU order")
    ctx.expect("functional.unknown-sku", errs)

    # boundaries
    errs = outcome_violations(snap, {o: ("CONFIRMED", None) for o in boundary})
    for oid, want in boundary.items():
        mm = money.get(oid, inv.Money())
        exp = want if want is not None else snap.orders.get(oid, {}).get("amount_minor")
        if len(mm.captures) != 1 or mm.captures[0].get("amount_minor") != exp:
            got = [c.get("amount_minor") for c in mm.captures]
            errs.append(f"order {oid} amount {exp}: captures {got}")
        auths = [x.get("amount_minor") for x in mm.authorizations]
        if any(x != exp for x in auths):
            errs.append(f"order {oid} amount {exp}: authorized {auths}")
    if not stock_is(snap.stock.get(bound_sku), 97, 0, 103):
        errs.append(f"{bound_sku} stock {fmt_stock(snap.stock.get(bound_sku))}, expected 97/0/103")
    ctx.expect("functional.boundary-values", errs)

    # payment API
    errs = []
    r = api.payment(str(uuid.uuid4()))
    if r.status != 404:
        errs.append(f"GET /payments/<unknown> -> {r.status}, expected 404")
    cap_id = m.captures[0].get("capture_id") if len(m.captures) == 1 else None
    r = wait_payment(ctx, happy, payment_status_is("captured"))
    pb = r.json_obj()
    if r.status != 200 or pb is None:
        errs.append(f"GET /payments/<paid order> -> {resp_desc(r)}")
    else:
        want = {
            "order_id": happy,
            "status": "captured",
            "amount_minor": happy_amount,
            "currency": "EUR",
        }
        for k, v in want.items():
            if pb.get(k) != v or (k == "amount_minor" and not inv.is_int(pb.get(k))):
                errs.append(f"paid order: {k} is {pb.get(k)!r}, expected {v!r}")
        if cap_id is None or pb.get("payment_id") != cap_id:
            errs.append(
                f"paid order: payment_id {pb.get('payment_id')!r}, gateway capture_id {cap_id!r}"
            )
    r = wait_payment(ctx, declined, payment_status_is("failed"))
    db = r.json_obj()
    if r.status != 200 or db is None:
        errs.append(f"GET /payments/<declined order> -> {resp_desc(r)}")
    elif db.get("status") != "failed" or db.get("payment_id") is not None:
        errs.append(
            f"declined order: status {db.get('status')!r} payment_id {db.get('payment_id')!r}, "
            "expected failed / null"
        )
    ctx.expect("functional.payment-api", errs)


def unknown_fields(ctx: Ctx) -> None:
    api = ctx.api
    errs: list[str] = []
    decline = 777_003
    ctx.gateway_faults(decline_amounts=[decline])
    sku = Ctx.new_sku("XTRA")
    ctx.add_stock(sku, 6)
    oid = ctx.synthetic_order(500)
    placed = envelope(
        "OrderPlaced",
        oid,
        {"sku": sku, "quantity": 2, "amount_minor": 500, "currency": "EUR", "gift_wrap": True},
        trace={"span": "abc", "sampled": True},
        schema_rev=7,
    )
    r = api.inject("inventory-service", placed)
    if not r.ok:
        errs.append(f"OrderPlaced with unknown fields -> {resp_desc(r)}")
    elif not ctx.wait_until(lambda: stock_is(api.stock(sku), 4, 2, 0), 20):
        errs.append(
            f"OrderPlaced with unknown fields: stock {fmt_stock(api.stock(sku))}, expected 4/2/0"
        )
    cancel = envelope(
        "OrderCancelled", oid, {"reason": "customer_cancelled", "by": "grader"}, hop=3
    )
    r = api.inject("inventory-service", cancel)
    if not r.ok:
        errs.append(f"OrderCancelled with unknown fields -> {resp_desc(r)}")
    elif not ctx.wait_until(lambda: stock_is(api.stock(sku), 6, 0, 0), 20):
        errs.append(
            f"OrderCancelled with unknown fields: stock {fmt_stock(api.stock(sku))}, expected 6/0/0"
        )

    pid = ctx.synthetic_order(decline)
    req = envelope(
        "PaymentRequested",
        pid,
        {"amount_minor": decline, "currency": "EUR", "risk": "low"},
        trace={},
    )
    r = api.inject("payment-service", req)
    if not r.ok:
        errs.append(f"PaymentRequested with unknown fields -> {resp_desc(r)}")
    else:
        rp = wait_payment(ctx, pid, payment_status_is("failed"))
        if not payment_status_is("failed")(rp):
            errs.append(
                "PaymentRequested with unknown fields (declined amount) did not end with payment "
                f"status failed: {resp_desc(rp)}"
            )
    ctx.expect("functional.unknown-fields", errs)


def customer_cancel(ctx: Ctx) -> None:
    cid = "functional.customer-cancel"
    api = ctx.api
    sku = Ctx.new_sku("CNCL")
    ctx.add_stock(sku, 4)
    # Every gateway call fails before taking effect, so the payment stays in flight.
    ctx.gateway_faults(seed=5, fail_before_rate=1.0)
    oid = ctx.place(sku, 1, 3100, "EUR")
    if ctx.wait_state(oid, ["RESERVED"], 20) is None:
        ctx.record(cid, False, f"order never reached RESERVED (state {ctx.order_state(oid)})")
        return
    r = api.cancel(oid)
    errs: list[str] = []
    if r.status != 200:
        errs.append(f"cancel of a RESERVED order -> {resp_desc(r)}")
    time.sleep(2.0)
    ctx.gateway_faults()  # the gateway recovers; an in-flight authorization must be voided

    def resolved(snap: object) -> str | None:
        m = snap.money().get(oid, inv.Money())  # type: ignore[attr-defined]
        open_auths = m.unresolved_authorizations()
        return f"authorizations not voided: {open_auths}" if open_auths else None

    st = ctx.settle([oid], [sku], extra=resolved)
    snap = st.snap
    errs += outcome_violations(snap, {oid: ("CANCELLED", "customer_cancelled")})
    m = snap.money().get(oid, inv.Money())
    if m.net != 0:
        errs.append(f"net charge {m.net} after cancel")
    if m.unresolved_authorizations():
        errs.append(f"authorization(s) {m.unresolved_authorizations()} never voided")
    if not stock_is(snap.stock.get(sku), 4, 0, 0):
        errs.append(f"stock {fmt_stock(snap.stock.get(sku))}, expected 4/0/0")
    if not payment_not_captured(wait_payment(ctx, oid, payment_not_captured)):
        errs.append("payment-service reports the cancelled order as captured")
    ctx.expect(cid, errs)

    def later(final: object) -> None:
        mm = final.money().get(oid, inv.Money())  # type: ignore[attr-defined]
        bad = []
        if mm.net != 0:
            bad.append(
                f"customer-cancelled order {oid} has net charge {mm.net} at the end of the run"
            )
        if mm.unresolved_authorizations():
            bad.append(f"customer-cancelled order {oid} has unvoided authorizations at the end")
        if bad:
            ctx.record(cid, False, "; ".join(bad))

    ctx.defer("customer-cancel", later)


def event_routing(ctx: Ctx) -> None:
    """One synthetic event of every type; must reach exactly its routed subscribers. Run last on
    the unseeded stack: subscribers may legitimately never ack some synthetic events."""
    cid = "functional.event-routing"
    api = ctx.api
    decline = 777_005
    ctx.gateway_faults(decline_amounts=[decline])
    ghost_sku = Ctx.new_sku("ROUTE")
    payloads = {
        "OrderPlaced": {
            "sku": ghost_sku,
            "quantity": 1,
            "amount_minor": decline,
            "currency": "EUR",
        },
        "StockReserved": {
            "reservation_id": str(uuid.uuid4()),
            "sku": ghost_sku,
            "quantity": 1,
            "expires_at": "2030-01-01T00:00:00.000Z",
        },
        "StockRejected": {"sku": ghost_sku, "quantity": 1, "reason": "unknown_sku"},
        "ReservationExpired": {"reservation_id": str(uuid.uuid4())},
        "PaymentRequested": {"amount_minor": decline, "currency": "EUR"},
        "PaymentCaptured": {
            "payment_id": str(uuid.uuid4()),
            "amount_minor": decline,
            "currency": "EUR",
        },
        "PaymentFailed": {"reason": "declined"},
        "StockCommitRequested": {"reservation_id": str(uuid.uuid4())},
        "StockCommitted": {"reservation_id": str(uuid.uuid4())},
        "StockCommitFailed": {"reservation_id": str(uuid.uuid4()), "reason": "reservation_expired"},
        "OrderConfirmed": {},
        "OrderCancelled": {"reason": "customer_cancelled"},
    }
    cur = LogCursor(ctx)
    errs: list[str] = []
    events = {}
    for t, p in payloads.items():
        oid = ctx.synthetic_order(decline)
        env = envelope(t, oid, p)
        events[t] = env
        r = api.publish(env)
        if r.status != 202:
            errs.append(f"publish {t} -> {resp_desc(r)}")
    want = {(env["event_id"], s) for t, env in events.items() for s in ROUTES[t]}

    def all_seen() -> bool:
        got = {(e.get("event_id"), e.get("subscriber")) for e in cur.since_mark()}
        return want <= got

    ctx.wait_until(all_seen, 8)
    time.sleep(1.5)
    entries = cur.since_mark()
    for t, env in events.items():
        subs = {e.get("subscriber") for e in entries if e.get("event_id") == env["event_id"]}
        if subs != set(ROUTES[t]):
            errs.append(
                f"{t} reached {sorted(subs) or 'nobody'}, expected {sorted(ROUTES[t]) or 'nobody'}"
            )
        if (
            ROUTES[t]
            and "order-service" in ROUTES[t]
            and not any(acked(e) for e in entries if e.get("event_id") == env["event_id"])
        ):
            errs.append(f"{t} was never acknowledged by order-service")
    ctx.expect(cid, errs)


def readiness_report(
    ctx: Ctx, problems: dict[str, str | None], healthy_ok: bool, detail: str
) -> None:
    errs = [f"{svc}: {p}" for svc, p in sorted(problems.items()) if p]
    if not healthy_ok:
        errs.append(detail)
    ctx.expect("functional.readiness", errs)


def require(cond: bool, message: str) -> None:
    if not cond:
        raise SystemFault(message)
