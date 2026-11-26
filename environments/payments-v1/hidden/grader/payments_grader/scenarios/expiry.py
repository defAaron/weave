"""Failure-recovery scenarios on the short-timing stack (RESERVATION_TTL_MS and
PAYMENT_DEADLINE_MS shortened through the environment, contracts section 1.1)."""

from __future__ import annotations

import time

from .. import invariants as inv
from ..api import envelope
from ..context import Ctx, Snapshot
from .common import (
    LogCursor,
    amount_pool,
    fmt_stock,
    outcome_violations,
    payment_not_captured,
    readiness_probe,
    resp_desc,
    stock_is,
    wait_payment,
)


def _unresolved(oid: str):  # type: ignore[no-untyped-def]
    def check(snap: Snapshot) -> str | None:
        m = snap.money().get(oid, inv.Money())
        if m.unresolved_authorizations():
            return f"authorization of {oid} not voided"
        return None

    return check


def payment_deadline(ctx: Ctx) -> None:
    cid = "failure-recovery.payment-deadline"
    t = ctx.stack.timing
    rng = ctx.rng("deadline")
    sku = Ctx.new_sku("DEADL")
    ctx.add_stock(sku, 5)
    amount = amount_pool(rng, 1)[0]
    ctx.gateway_faults(seed=ctx.fault_seed("deadline"), fail_before_rate=1.0)
    t0 = time.monotonic()
    oid = ctx.place(sku, 1, amount)
    errs: list[str] = []
    window = (t.payment_deadline_ms + t.reservation_ttl_ms) / 1000 + 8
    if ctx.wait_state(oid, ["CANCELLED", "CONFIRMED"], window) is None:
        errs.append(
            f"order not cancelled {window:.0f}s after the payment deadline could not be met"
        )
    d = t0 + t.reservation_ttl_ms / 1000 + 3 - time.monotonic()
    if d > 0:
        time.sleep(d)
    ctx.gateway_faults()  # gateway recovers: late retries must not capture
    st = ctx.settle([oid], [sku], extra=_unresolved(oid))
    ctx.record_convergence("payment-deadline", st)
    snap = st.snap
    o = snap.orders.get(oid, {})
    if o.get("state") != "CANCELLED" or o.get("cancel_reason") not in (
        "payment_failed",
        "reservation_expired",
    ):
        errs.append(f"order ended {o.get('state')}/{o.get('cancel_reason')}, expected CANCELLED")
    m = snap.money().get(oid, inv.Money())
    if m.captures:
        errs.append("captured although no capture could start before the deadline")
    if m.unresolved_authorizations():
        errs.append("an authorization was left unvoided")
    if not stock_is(snap.stock.get(sku), 5, 0, 0):
        errs.append(f"stock {fmt_stock(snap.stock.get(sku))}, expected 5/0/0")
    ctx.expect(cid, errs)

    def later(final: Snapshot) -> None:
        mm = final.money().get(oid, inv.Money())
        if mm.captures or mm.unresolved_authorizations():
            ctx.record(
                cid,
                False,
                f"by the end of the run order {oid} has {len(mm.captures)} captures or "
                "unvoided authorizations",
            )

    ctx.defer("payment-deadline", later)


def reservation_expiry(ctx: Ctx) -> None:
    cid = "failure-recovery.reservation-expiry"
    api = ctx.api
    ttl = ctx.stack.timing.reservation_ttl_ms / 1000
    rng = ctx.rng("expiry")
    sku = Ctx.new_sku("EXPIRE")
    total = rng.randint(8, 12)
    ctx.add_stock(sku, total)
    errs: list[str] = []
    cur = LogCursor(ctx)

    def placed(oid: str, qty: int) -> dict[str, object]:
        return {"sku": sku, "quantity": qty, "amount_minor": 700, "currency": "EUR"}

    x = ctx.synthetic_order()
    r = api.inject("inventory-service", envelope("OrderPlaced", x, placed(x, 3)))
    t0 = time.monotonic()
    if not r.ok:
        ctx.expect(cid, [f"OrderPlaced not acknowledged: {resp_desc(r)}"])
        return
    if not ctx.wait_until(lambda: stock_is(api.stock(sku), total - 3, 3, 0), 4):
        errs.append(f"reservation not visible: stock {fmt_stock(api.stock(sku))}")
    early = t0 + ttl - 1.5 - time.monotonic()
    if early > 0:
        time.sleep(early)
    if not stock_is(api.stock(sku), total - 3, 3, 0):
        errs.append(
            f"reservation released before its TTL ({ttl:.0f}s): stock {fmt_stock(api.stock(sku))}"
        )
    restored = ctx.wait_until(
        lambda: stock_is(api.stock(sku), total, 0, 0), max(0.5, t0 + ttl + 3.5 - time.monotonic())
    )
    if not restored:
        errs.append(
            "reservation not expired within 2 s (+1.5 s tolerance) of its TTL: "
            f"stock {fmt_stock(api.stock(sku))}"
        )

    def expired_event(oid: str) -> bool:
        return any(
            e.get("type") == "ReservationExpired"
            and e.get("key") == oid
            and e.get("subscriber") == "order-service"
            for e in cur.since_mark()
        )

    if not ctx.wait_until(lambda: expired_event(x), 6):
        errs.append("no ReservationExpired was delivered for the expired reservation")

    # across a restart
    y = ctx.synthetic_order()
    r = api.inject("inventory-service", envelope("OrderPlaced", y, placed(y, 2)))
    t1 = time.monotonic()
    if not r.ok or not ctx.wait_until(lambda: stock_is(api.stock(sku), total - 2, 2, 0), 4):
        errs.append(
            f"second reservation not visible: {resp_desc(r)} stock {fmt_stock(api.stock(sku))}"
        )
    ctx.stack.kill("inventory-service")
    d = t1 + ttl + 1.0 - time.monotonic()
    if d > 0:
        time.sleep(d)
    ctx.restart("inventory-service", probe=lambda: readiness_probe(ctx, "inventory-service"))
    if not ctx.wait_until(lambda: stock_is(api.stock(sku), total, 0, 0), 5):
        errs.append(
            "reservation overdue at restart not expired within 2 s (+3 s): "
            f"stock {fmt_stock(api.stock(sku))}"
        )
    if not ctx.wait_until(lambda: expired_event(y), 8):
        errs.append("no ReservationExpired for the reservation that expired during the restart")
    ctx.expect(cid, errs)


def expiry_compensation(ctx: Ctx) -> None:
    cid = "failure-recovery.expiry-compensation"
    api = ctx.api
    ttl = ctx.stack.timing.reservation_ttl_ms / 1000
    rng = ctx.rng("expiry-comp")
    sku = Ctx.new_sku("EXPCOMP")
    ctx.add_stock(sku, 5)
    amount = amount_pool(rng, 1)[0]
    errs: list[str] = []
    ctx.stack.kill("payment-service")
    try:
        oid = ctx.place(sku, 2, amount)
        # payment-service is down, so the order cannot leave RESERVED except by expiry.
        if ctx.wait_state(oid, ["RESERVED", "CANCELLED"], 10) is None:
            errs.append(f"order never reached RESERVED (state {ctx.order_state(oid)})")
        if ctx.wait_state(oid, ["CANCELLED", "CONFIRMED"], ttl + 10) is None:
            errs.append("order not cancelled after its reservation expired")
        if not ctx.wait_until(lambda: stock_is(api.stock(sku), 5, 0, 0), 6):
            errs.append(f"stock not restored after expiry: {fmt_stock(api.stock(sku))}")
    finally:
        ctx.restart("payment-service", probe=lambda: readiness_probe(ctx, "payment-service"))
    st = ctx.settle([oid], [sku], extra=_unresolved(oid))
    ctx.record_convergence("expiry-compensation", st)
    errs += outcome_violations(st.snap, {oid: ("CANCELLED", "reservation_expired")})
    m = st.snap.money().get(oid, inv.Money())
    if m.net != 0 or len(m.captures) > 1:
        errs.append(f"payment after restart: {len(m.captures)} captures, net charge {m.net}")
    if m.unresolved_authorizations():
        errs.append("an authorization was left unvoided")
    if not payment_not_captured(wait_payment(ctx, oid, payment_not_captured)):
        errs.append("payment-service reports the expired order as captured")
    ctx.expect(cid, errs)


def expiry_vs_commit(ctx: Ctx) -> None:
    cid = "failure-recovery.expiry-vs-commit"
    ttl = ctx.stack.timing.reservation_ttl_ms / 1000
    rng = ctx.rng("expiry-commit")
    sku = Ctx.new_sku("EXPCMT")
    ctx.add_stock(sku, 5)
    amount = amount_pool(rng, 1)[0]
    errs: list[str] = []
    cur = LogCursor(ctx)
    # The race window is created, not observed: with payment-service down the order provably
    # stays RESERVED; inventory-service is then killed, so once payment-service is back the
    # StockCommitRequested can only reach inventory-service after the reservation's TTL.
    ctx.stack.kill("payment-service")
    payment_down = True
    inventory_down = False
    try:
        oid = ctx.place(sku, 1, amount)
        if ctx.wait_state(oid, ["RESERVED"], 15) is None:
            ctx.expect(cid, [f"order never reached RESERVED (state {ctx.order_state(oid)})"])
            return
        t_res = time.monotonic()
        ctx.stack.kill("inventory-service")
        inventory_down = True
        ctx.restart("payment-service", probe=lambda: readiness_probe(ctx, "payment-service"))
        payment_down = False
        # PAID is stable while inventory-service is down (the commit cannot be processed).
        if ctx.wait_state(oid, ["PAID", "CANCELLED", "CONFIRMED"], 30) is None:
            errs.append(
                f"payment did not complete while inventory-service was down "
                f"(state {ctx.order_state(oid)})"
            )
        d = t_res + ttl + 1.5 - time.monotonic()
        if d > 0:
            time.sleep(d)
    finally:
        if payment_down:
            ctx.restart("payment-service", probe=lambda: readiness_probe(ctx, "payment-service"))
        if inventory_down:
            ctx.restart(
                "inventory-service", probe=lambda: readiness_probe(ctx, "inventory-service")
            )
    st = ctx.settle([oid], [sku])
    ctx.record_convergence("expiry-vs-commit", st)
    o = st.snap.orders.get(oid, {})
    m = st.snap.money().get(oid, inv.Money())
    stock = st.snap.stock.get(sku)
    expired = any(
        e.get("type") == "ReservationExpired" and e.get("key") == oid for e in cur.since_mark()
    )
    committed = any(
        e.get("type") == "StockCommitted" and e.get("key") == oid for e in cur.since_mark()
    )
    if o.get("state") == "CONFIRMED":
        if not stock_is(stock, 4, 0, 1):
            errs.append(f"CONFIRMED but stock {fmt_stock(stock)}, expected 4/0/1")
        if len(m.captures) != 1 or m.refunds:
            errs.append(f"CONFIRMED with {len(m.captures)} captures and {len(m.refunds)} refunds")
    elif o.get("state") == "CANCELLED" and o.get("cancel_reason") == "reservation_expired":
        if not stock_is(stock, 5, 0, 0):
            errs.append(f"CANCELLED but stock {fmt_stock(stock)}, expected 5/0/0")
        if m.net != 0:
            errs.append(f"CANCELLED with net charge {m.net}")
    else:
        errs.append(f"order ended {o.get('state')}/{o.get('cancel_reason')}")
    if expired and committed:
        errs.append(
            "the reservation was both committed (StockCommitted) and expired (ReservationExpired)"
        )
    if not st.converged:
        errs.append(f"(did not settle: {st.reason})")
    ctx.expect(cid, errs)
