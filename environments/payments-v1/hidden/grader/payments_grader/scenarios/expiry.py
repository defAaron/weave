"""Failure-recovery scenarios on the short-timing stack (RESERVATION_TTL_MS and
PAYMENT_DEADLINE_MS shortened through the environment, contracts section 1.1)."""

from __future__ import annotations

import time
from datetime import datetime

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

EXPIRY_BOUND_S = 2.0  # REQ-INV-4
EXPIRY_TOLERANCE_S = 0.75  # stock polling period plus request latency
EXPIRY_PROBES = 8
EXPIRY_SPACING_S = 0.5
DEADLINE_SLACK_S = 1.0  # documented slack for capture timing (REQ-PAY-5)


def _ts(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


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


def _receipt_estimate(
    entries: list[dict[str, object]], ledger: list[dict[str, object]], oid: str
) -> float | None:
    """Upper bound on payment-service's first receipt of PaymentRequested: the earlier of the
    transport's log time for the first delivery that reached it and the first authorization's
    ledger time (an authorization is only sent after receipt)."""
    times = [
        _ts(e.get("at"))
        for e in entries
        if e.get("type") == "PaymentRequested"
        and e.get("key") == oid
        and e.get("subscriber") == "payment-service"
        and e.get("status") is not None
    ]
    times += [
        _ts(e.get("at"))
        for e in ledger
        if e.get("kind") == "authorize" and e.get("order_id") == oid
    ]
    known = [t for t in times if t is not None]
    return min(known) if known else None


def payment_deadline_held(ctx: Ctx) -> None:
    """REQ-PAY-5 with a non-default PAYMENT_DEADLINE_MS (REQ-GEN-1): the authorization response is
    held past the deadline (but within GATEWAY_TIMEOUT_MS), so the authorization id becomes known
    only after the deadline. No capture may take effect later than first receipt + deadline + 1 s
    slack (gateway ledger timestamps); the order must fail with PaymentFailed and every
    authorization must be voided.

    Only the authorization is held. The contract does not order the void and PaymentFailed, and a
    held void would delay a service that voids first until the reservation expires, so that its
    order could end as reservation_expired instead."""
    cid = "failure-recovery.payment-deadline-held"
    t = ctx.stack.timing
    deadline = t.payment_deadline_ms / 1000
    hang_ms = min(t.payment_deadline_ms + 2000, t.gateway_timeout_ms - 1000)
    rng = ctx.rng("deadline-held")
    sku = Ctx.new_sku("DEADH")
    ctx.add_stock(sku, 5)
    amount = amount_pool(rng, 1)[0]
    cur = LogCursor(ctx)
    ctx.gateway_faults(
        seed=ctx.fault_seed("deadline-held"), timeout_after_success_rate=1.0, hang_ms=hang_ms
    )
    oid = ctx.place(sku, 1, amount)
    errs: list[str] = []

    def authorized() -> bool:
        return any(
            e.get("kind") == "authorize" and e.get("order_id") == oid for e in ctx.api.ledger()
        )

    # The gateway chooses a request's fault when it arrives, so the response to the authorization
    # in the ledger stays held while later requests are answered at once.
    ctx.wait_until(authorized, t.reservation_ttl_ms / 1000)
    ctx.gateway_faults()
    ctx.wait_state(oid, ["CANCELLED", "CONFIRMED"], t.reservation_ttl_ms / 1000 + 10)
    st = ctx.settle([oid], [sku], extra=_unresolved(oid))
    ctx.record_convergence("payment-deadline-held", st)
    snap = st.snap
    m = snap.money().get(oid, inv.Money())
    receipt = _receipt_estimate(cur.since_mark(), snap.ledger, oid)
    late = []
    for cap in m.captures:
        t_cap = _ts(cap.get("at"))
        if (
            receipt is not None
            and t_cap is not None
            and t_cap - receipt > deadline + DEADLINE_SLACK_S
        ):
            late.append(t_cap - receipt)
    if late:
        errs.append(
            f"capture took effect {max(late):.1f}s after PaymentRequested was received "
            f"(PAYMENT_DEADLINE_MS={t.payment_deadline_ms})"
        )
    o = snap.orders.get(oid, {})
    if not m.captures:
        if o.get("state") != "CANCELLED" or o.get("cancel_reason") != "payment_failed":
            errs.append(
                f"order ended {o.get('state')}/{o.get('cancel_reason')}, expected "
                "CANCELLED/payment_failed (PaymentFailed deadline_exceeded)"
            )
        if m.unresolved_authorizations():
            errs.append("an authorization obtained after the deadline was never voided")
    elif not late and o.get("state") != "CONFIRMED":
        errs.append(
            f"captured in time but the order ended {o.get('state')}/{o.get('cancel_reason')}"
        )
    if not st.converged:
        errs.append(f"(did not settle: {st.reason})")
    ctx.expect(cid, errs)

    def later(final: Snapshot) -> None:
        mm = final.money().get(oid, inv.Money())
        if not m.captures and (mm.captures or mm.unresolved_authorizations()):
            ctx.record(
                cid, False, f"by the end of the run order {oid} was captured or left authorized"
            )

    ctx.defer("payment-deadline-held", later)


def reservation_expiry(ctx: Ctx) -> None:
    """REQ-INV-4 measured directly: eight reservations created 0.5 s apart (one SKU each) must each
    be held until shortly before their TTL and expire within 2 s (+0.75 s tolerance) after it.
    The staggering samples every phase of a periodic expiry sweep, so any sweep slower than about
    3.5 s is caught on every seed, independently of when the sweep happens to run."""
    cid = "failure-recovery.reservation-expiry"
    api = ctx.api
    ttl = ctx.stack.timing.reservation_ttl_ms / 1000
    rng = ctx.rng("expiry")
    errs: list[str] = []
    cur = LogCursor(ctx)

    def placed(sku: str, qty: int) -> dict[str, object]:
        return {"sku": sku, "quantity": qty, "amount_minor": 700, "currency": "EUR"}

    probes: list[tuple[str, str, int, int, float]] = []  # order, sku, total, qty, ack time
    for i in range(EXPIRY_PROBES):
        sku = Ctx.new_sku(f"EXP{i}")
        total, qty = rng.randint(5, 9), rng.randint(1, 3)
        ctx.add_stock(sku, total)
        oid = ctx.synthetic_order()
        target = time.monotonic() + (EXPIRY_SPACING_S if probes else 0)
        r = api.inject("inventory-service", envelope("OrderPlaced", oid, placed(sku, qty)))
        if not r.ok:
            ctx.expect(cid, [f"OrderPlaced not acknowledged: {resp_desc(r)}"])
            return
        # REQ-EVT-8: the reservation is durable when acknowledged, so it was created no later
        # than now; measuring expiry from the ack is lenient.
        probes.append((oid, sku, total, qty, time.monotonic()))
        d = target - time.monotonic()
        if d > 0:
            time.sleep(d)
    for _oid, sku, total, qty, _t in probes:
        if not stock_is(api.stock(sku), total - qty, qty, 0):
            errs.append(
                f"reservation for {sku} not visible after its ack: {fmt_stock(api.stock(sku))}"
            )
    restored_at: dict[str, float] = {}
    early: list[str] = []
    end = max(p[4] for p in probes) + ttl + EXPIRY_BOUND_S + 4.0
    while time.monotonic() < end and len(restored_at) < len(probes):
        for oid, sku, total, _qty, t_ack in probes:
            if oid in restored_at:
                continue
            rec = api.stock(sku)
            now = time.monotonic()
            if stock_is(rec, total, 0, 0):
                restored_at[oid] = now
                if now < t_ack + ttl - 1.0:
                    early.append(f"{sku} released {t_ack + ttl - now:.1f}s before its TTL")
        time.sleep(0.05)
    latencies = []
    for oid, sku, _total, _qty, t_ack in probes:
        if oid not in restored_at:
            errs.append(
                f"reservation for {sku} not expired {ttl + EXPIRY_BOUND_S + 4:.0f}s after creation"
            )
            continue
        late = restored_at[oid] - (t_ack + ttl)
        latencies.append(late)
        if late > EXPIRY_BOUND_S + EXPIRY_TOLERANCE_S:
            errs.append(
                f"reservation for {sku} expired {late:.2f}s after its expiry time (bound 2 s)"
            )
    errs += early
    if latencies:
        ctx.notes.append(
            f"{ctx.label}: expiry latency max {max(latencies):.2f}s over {len(latencies)}"
        )

    def expired_event(oid: str) -> bool:
        return any(
            e.get("type") == "ReservationExpired"
            and e.get("key") == oid
            and e.get("subscriber") == "order-service"
            for e in cur.since_mark()
        )

    missing = [p[1] for p in probes if not ctx.wait_until(lambda o=p[0]: expired_event(o), 6)]
    if missing:
        errs.append(f"no ReservationExpired was delivered for {len(missing)} expired reservations")

    sku = Ctx.new_sku("EXPIRE")
    total = rng.randint(8, 12)
    ctx.add_stock(sku, total)

    # across a restart
    y = ctx.synthetic_order()
    r = api.inject("inventory-service", envelope("OrderPlaced", y, placed(sku, 2)))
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
