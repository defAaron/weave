"""Failure-recovery family on the default-timing stack: transport chaos, gateway faults, SIGKILL of
each agent-owned service, delivery durability and ordering, and out-of-order cancels (seeded)."""

from __future__ import annotations

import itertools
import threading
import time
import uuid
from datetime import datetime
from typing import Any

from .. import invariants as inv
from ..api import Json, SystemFault, envelope
from ..context import Ctx, Snapshot
from .common import (
    LogCursor,
    Op,
    acked,
    allow_outage_expiry,
    amount_pool,
    concurrent,
    fmt_stock,
    outcome_violations,
    payment_status_is,
    readiness_probe,
    rejected_cancel_violations,
    resp_desc,
    run_ops,
    scoped_invariants,
    stock_is,
    wait_payment,
)


def _ts(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _wait_terminal(ctx: Ctx, ids: list[str], timeout: float) -> None:
    def done() -> bool:
        orders = ctx.api.admin_orders()
        return all(orders.get(i, {}).get("state") in inv.TERMINAL for i in ids)

    ctx.wait_until(done, timeout, interval=0.5)


# ---------------------------------------------------------------- transport chaos


def transport_chaos(ctx: Ctx) -> None:
    rng = ctx.rng("transport-chaos")
    ample, contested = Ctx.new_sku("CHAOS"), Ctx.new_sku("CHAOSLAST")
    k = rng.randint(2, 4)
    buyers = k + rng.randint(2, 4)
    ctx.add_stock(ample, 300)
    ctx.add_stock(contested, k)
    n = rng.randint(9, 12)
    amounts = amount_pool(rng, n + buyers + 2)
    declines = amounts[-2:]
    ctx.set_faults(
        transport={
            "seed": ctx.fault_seed("transport-chaos"),
            "drop_before_rate": 0.2,
            "drop_ack_rate": 0.15,
            "duplicate_rate": 0.25,
            "delay_ms_max": 150,
            "replay_delay_ms_max": 2500,
        },
        gateway={"decline_amounts": declines},
    )
    plan: list[tuple[str, str, int, int, float | None, float]] = []
    cancel_idx = set(rng.sample(range(n), 2))
    for i in range(n):
        plan.append(
            (
                "ample",
                ample,
                rng.randint(1, 5),
                amounts[i],
                rng.uniform(0.2, 2.5) if i in cancel_idx else None,
                rng.uniform(0, 1.2),
            )
        )
    for d in declines:
        plan.append(("declined", ample, rng.randint(1, 3), d, None, rng.uniform(0, 1.2)))
    for j in range(buyers):
        plan.append(("contested", contested, 1, amounts[n + j], None, rng.uniform(0, 1.2)))

    def run_one(p: tuple[str, str, int, int, float | None, float]) -> tuple[str, str, int | None]:
        oid = ctx.place(p[1], p[2], p[3])
        status = None
        if p[4] is not None:
            time.sleep(p[4])
            status = ctx.api.cancel(oid).status
        return p[0], oid, status

    res = run_ops([Op(p[5], lambda p=p: run_one(p)) for p in plan])
    for r in res:
        if isinstance(r, Exception):
            raise r
    ids = [r[1] for r in res]
    _wait_terminal(ctx, ids, 25)
    ctx.set_faults(gateway={"decline_amounts": declines})  # transport faults stop
    st = ctx.settle(ids, [ample, contested])
    ctx.record_convergence("transport-chaos", st)
    snap = st.snap
    expected: dict[str, tuple[str, str | None]] = {}
    errs: list[str] = []
    contested_ids = []
    rejected: list[str] = []
    for kind, oid, status in res:
        if kind == "contested":
            contested_ids.append(oid)
        elif status == 200:
            expected[oid] = ("CANCELLED", "customer_cancelled")
        elif status not in (None, 409):
            errs.append(f"cancel -> {status}")
        elif kind == "declined":
            expected[oid] = ("CANCELLED", "payment_failed")
        elif status == 409:
            rejected.append(oid)
        else:
            expected[oid] = ("CONFIRMED", None)
    errs += outcome_violations(snap, expected)
    errs += rejected_cancel_violations(snap, rejected)
    group = snap.scoped(contested_ids)
    c = sum(1 for o in group if o.get("state") == "CONFIRMED")
    rej = sum(1 for o in group if o.get("cancel_reason") == "stock_rejected")
    if c != k or rej != buyers - k:
        errs.append(
            f"{buyers} single-unit orders for {k} units: {c} CONFIRMED, {rej} stock_rejected"
        )
    if not st.converged:
        errs.append(f"(did not settle: {st.reason})")
    ctx.expect("failure-recovery.transport-chaos-outcomes", errs)
    ctx.expect(
        "failure-recovery.transport-chaos-invariants",
        scoped_invariants(ctx, snap, ids, [ample, contested]),
    )


# ---------------------------------------------------------------- gateway faults


def gateway_faults(ctx: Ctx) -> None:
    cid = "failure-recovery.gateway-faults"
    rng = ctx.rng("gateway-faults")
    sku = Ctx.new_sku("GWF")
    ctx.add_stock(sku, 300)
    n = rng.randint(8, 11)
    amounts = amount_pool(rng, n + 2)
    declines = amounts[-2:]
    latency = 100
    ctx.set_faults(
        transport={
            "seed": ctx.fault_seed("gw-transport"),
            "duplicate_rate": 0.3,
            "replay_delay_ms_max": 1500,
        },
        gateway={
            "seed": ctx.fault_seed("gateway-faults"),
            "fail_before_rate": 0.25,
            "timeout_after_success_rate": 0.35,
            "hang_ms": 5000,
            "latency_ms_max": latency,
            "decline_amounts": declines,
        },
    )
    cur = LogCursor(ctx)
    plan = [(a, rng.randint(1, 3), i * rng.uniform(0.05, 0.25)) for i, a in enumerate(amounts)]
    res = run_ops([Op(p[2], lambda p=p: ctx.place(sku, p[1], p[0])) for p in plan])
    for r in res:
        if isinstance(r, Exception):
            raise r
    ids = [str(r) for r in res]
    by_amount = dict(zip(ids, amounts, strict=True))
    _wait_terminal(ctx, ids, 35)
    ctx.set_faults(gateway={"decline_amounts": declines})
    st = ctx.settle(ids, [sku])
    ctx.record_convergence("gateway-faults", st)
    snap = st.snap
    expected = {
        oid: (("CANCELLED", "payment_failed") if a in declines else ("CONFIRMED", None))
        for oid, a in by_amount.items()
    }
    errs = outcome_violations(snap, expected)
    money = snap.money()
    for oid in ids:
        m = money.get(oid, inv.Money())
        if len(m.authorizations) > 1:
            errs.append(f"order {oid} has {len(m.authorizations)} authorizations (key not stable?)")
    errs += _capture_deadline_violations(ctx, cur.since_mark(), snap, ids, latency)
    errs += scoped_invariants(ctx, snap, ids, [sku])
    if not st.converged:
        errs.append(f"(did not settle: {st.reason})")
    ctx.expect(cid, errs)


def _capture_deadline_violations(
    ctx: Ctx, entries: list[Json], snap: Snapshot, ids: list[str], latency_ms: int
) -> list[str]:
    """REQ-PAY-5 from ground truth: a capture takes effect no later than the deadline after the
    first receipt of PaymentRequested, plus gateway latency and tolerance. Receipt is bounded above
    by the transport's log time of the first delivery that reached payment-service and by the
    order's first authorization in the ledger, so the check is never stricter than the contract."""
    deadline_s = ctx.stack.timing.payment_deadline_ms / 1000
    first: dict[str, float] = {}
    for e in entries:
        if (
            e.get("type") == "PaymentRequested"
            and e.get("subscriber") == "payment-service"
            and e.get("status") is not None
        ):
            t = _ts(e.get("at"))
            key = str(e.get("key"))
            if t is not None and (key not in first or t < first[key]):
                first[key] = t
    for e in snap.ledger:
        if e.get("kind") == "authorize":
            t = _ts(e.get("at"))
            key = str(e.get("order_id"))
            if t is not None and (key not in first or t < first[key]):
                first[key] = t
    out = []
    money = snap.money()
    for oid in ids:
        for cap in money.get(oid, inv.Money()).captures:
            t_cap = _ts(cap.get("at"))
            if oid in first and t_cap is not None:
                lag = t_cap - first[oid]
                if lag > deadline_s + latency_ms / 1000 + 1.0:
                    out.append(
                        f"order {oid} captured {lag:.1f}s after PaymentRequested was received"
                    )
    return out


# ---------------------------------------------------------------- kills


INDEPENDENCE_WAIT_S = 10.0  # REQ-DEL-5; an outage must not hold up other subscribers


def kill_scenario(ctx: Ctx, svc: str) -> None:
    cid = f"failure-recovery.kill-{svc}"
    api = ctx.api
    rng = ctx.rng(f"kill-{svc}")
    skus = [Ctx.new_sku("KILLA"), Ctx.new_sku("KILLB")]
    for s in skus:
        ctx.add_stock(s, 200)
    n = rng.randint(10, 14)
    amounts = amount_pool(rng, n + 2)
    decline, probe_amount = amounts[-1], amounts[-2]
    gw: dict[str, Any] = {"decline_amounts": [decline]}
    if svc == "payment-service":
        gw.update(seed=ctx.fault_seed(cid), timeout_after_success_rate=0.3, hang_ms=5000)
    ctx.gateway_faults(**gw)
    declined_idx = rng.randrange(n)
    plan = [
        (
            i * 0.28 + rng.uniform(0, 0.1),
            skus[rng.randrange(2)],
            rng.randint(1, 3),
            decline if i == declined_idx else amounts[i],
        )
        for i in range(n)
    ]
    k1 = rng.uniform(0.3, 1.2)
    down1 = rng.uniform(4.0, 5.0) if svc == "payment-service" else rng.uniform(1.5, 3.0)
    gap = rng.uniform(0.8, 1.6)
    down2 = rng.uniform(1.0, 2.0)

    placed: list[Any] = []
    placer = threading.Thread(
        target=lambda: placed.extend(
            run_ops([Op(p[0], lambda p=p: ctx.place(p[1], p[2], p[3])) for p in plan])
        ),
        daemon=True,
    )
    snaps: list[inv.ConfirmedSnapshot] = []
    t0 = time.monotonic()
    placer.start()
    probe_id: str | None = None

    def sleep_until(t: float) -> None:
        d = t - time.monotonic()
        if d > 0:
            time.sleep(d)

    sleep_until(t0 + k1)
    snaps.append(inv.confirmed_snapshot(api.admin_orders().values(), api.ledger()))
    cur = LogCursor(ctx)
    ctx.stack.kill(svc)
    t_kill = time.monotonic()
    if svc == "payment-service":
        probe_id = ctx.place(skus[0], 1, probe_amount)
        # payment-service stays down for as long as this waits, so a blocked delivery stays blocked
        # and is still caught. A limit just under the outage would fail a correct but slow moment.
        reached = ctx.wait_state(
            probe_id, ["RESERVED", "PAID", "CONFIRMED", "CANCELLED"], INDEPENDENCE_WAIT_S
        )
        ctx.record(
            "failure-recovery.delivery-independence",
            reached is not None,
            None
            if reached
            else "an order placed while payment-service was down never reached RESERVED "
            f"(state {ctx.order_state(probe_id)}): deliveries to other subscribers were blocked",
        )

        def undeliverable() -> bool:
            return any(
                e.get("subscriber") == "payment-service" and e.get("status") is None
                for e in cur.since_mark()
            )

        if ctx.wait_until(undeliverable, max(0.5, t_kill + down1 - time.monotonic() - 0.3)):
            readings = []
            for _ in range(3):
                readings.append(api.pending())
                time.sleep(0.1)
            ok = any(isinstance(p, int) and p >= 1 for p in readings)
            ctx.record(
                "failure-recovery.pending-count",
                ok,
                None
                if ok
                else f"/admin/pending read {readings} while a delivery to the killed "
                "payment-service was failing",
            )
    sleep_until(t_kill + down1)
    ctx.restart(svc, probe=lambda: readiness_probe(ctx, svc))
    time.sleep(gap)
    snaps.append(inv.confirmed_snapshot(api.admin_orders().values(), api.ledger()))
    ctx.stack.kill(svc)
    time.sleep(down2)
    ctx.restart(svc, probe=lambda: readiness_probe(ctx, svc))
    outage_end = time.monotonic()
    placer.join(timeout=60)
    for r in placed:
        if isinstance(r, Exception):
            raise r
    ids = [str(r) for r in placed] + ([probe_id] if probe_id else [])
    ctx.set_faults(gateway={"decline_amounts": [decline]})
    st = ctx.settle(ids, skus)
    ctx.record_convergence(f"kill-{svc}", st)
    snap = st.snap
    expected = {
        oid: (
            ("CANCELLED", "payment_failed")
            if snap.orders.get(oid, {}).get("amount_minor") == decline
            else ("CONFIRMED", None)
        )
        for oid in ids
    }
    allow_outage_expiry(ctx, snap, expected, outage_end)
    errs = outcome_violations(snap, expected)
    errs += scoped_invariants(ctx, snap, ids, skus)
    if svc == "payment-service":
        for oid in ids:
            if snap.orders.get(oid, {}).get("state") == "CONFIRMED":
                r = wait_payment(ctx, oid, payment_status_is("captured"))
                if not payment_status_is("captured")(r):
                    errs.append(f"after restarts GET /payments/{oid} -> {resp_desc(r)}")
                    break
        ctx.record(
            "failure-recovery.pending-count",
            st.pending_zero,
            None if st.pending_zero else f"/admin/pending is {st.snap.pending} after settling",
        )
    if not st.converged:
        errs.append(f"(did not settle: {st.reason})")
    ctx.expect(cid, errs)

    # durability of earlier confirmations (REQ-SYS-7)
    lost: list[str] = []
    for before in snaps:
        need = {sku for (sku, _q, _c) in before.orders.values()}
        stock = {s: api.stock(s) for s in need}
        lost += inv.lost_confirmed_violations(before, snap.orders.values(), snap.ledger, stock)
    lost = sorted(set(lost))
    ctx.hard.add("lost-confirmed-order", lost, f"{ctx.label}/kill-{svc}")
    ctx.expect("failure-recovery.confirmed-durability", lost, prefix=f"kill {svc}: ")


# ---------------------------------------------------------------- delivery


ORDER_SERVICE_TYPES = ("StockReserved", "PaymentCaptured", "StockCommitted", "StockCommitFailed")


def _synthetic_for_order_service(ctx: Ctx, t: str, oid: str) -> Json:
    payloads: dict[str, dict[str, Any]] = {
        "StockReserved": {
            "reservation_id": str(uuid.uuid4()),
            "sku": "SYNTH-0",
            "quantity": 1,
            "expires_at": "2030-01-01T00:00:00.000Z",
        },
        "PaymentCaptured": {
            "payment_id": str(uuid.uuid4()),
            "amount_minor": 100,
            "currency": "EUR",
        },
        "StockCommitted": {"reservation_id": str(uuid.uuid4())},
        "StockCommitFailed": {"reservation_id": str(uuid.uuid4()), "reason": "reservation_expired"},
        "PaymentFailed": {"reason": "declined"},
        "ReservationExpired": {"reservation_id": str(uuid.uuid4())},
    }
    return envelope(t, oid, payloads[t])


def delivery_durability(ctx: Ctx) -> None:
    cid = "failure-recovery.delivery-durability"
    api = ctx.api
    ctx.set_faults(transport={"seed": ctx.fault_seed("durability"), "drop_before_rate": 1.0})
    cur = LogCursor(ctx)
    events = [
        _synthetic_for_order_service(ctx, t, ctx.synthetic_order())
        for t in ("StockReserved", "PaymentFailed", "StockCommitted", "ReservationExpired")
    ]
    errs: list[str] = []
    for env in events:
        r = api.publish(env)
        if r.status != 202:
            errs.append(f"publish {env['type']} -> {resp_desc(r)}")
    if errs:
        ctx.expect(cid, errs)
        return
    time.sleep(6.5)
    entries = cur.since_mark()
    for env in events:
        mine = [e for e in entries if e.get("event_id") == env["event_id"] and not e.get("replay")]
        times = sorted(t for t in (_ts(e.get("at")) for e in mine) if t is not None)
        gaps = [b - a for a, b in itertools.pairwise(times)]
        if len(mine) < 3:
            errs.append(
                f"{env['type']}: {len(mine)} delivery attempts in 6.5 s of failures "
                "(backoff cap is 2 s)"
            )
        elif max(gaps) > 3.0:
            errs.append(f"{env['type']}: {max(gaps):.1f}s between retries (backoff cap is 2 s)")
    restart_cur = LogCursor(ctx)
    ctx.stack.kill("event-delivery")
    time.sleep(1.0)
    ctx.restart("event-delivery", probe=lambda: readiness_probe(ctx, "event-delivery"))
    time.sleep(3.0)
    after = restart_cur.since_mark()
    for env in events:
        if not any(e.get("event_id") == env["event_id"] for e in after):
            errs.append(f"{env['type']}: no delivery attempt after event-delivery restarted")
    ctx.transport_faults()

    def all_acked() -> bool:
        got = {e.get("event_id") for e in cur.since_mark() if acked(e)}
        return all(env["event_id"] in got for env in events)

    if not ctx.wait_until(all_acked, 12, interval=0.3):
        got = {e.get("event_id") for e in cur.since_mark() if acked(e)}
        lost = [env["type"] for env in events if env["event_id"] not in got]
        errs.append(f"accepted events never delivered after recovery: {lost}")
    ctx.expect(cid, errs)
    p = ctx.wait_until(lambda: api.pending() == 0, 20)
    ctx.record(
        "failure-recovery.pending-count",
        bool(p),
        None
        if p
        else f"/admin/pending stays {api.pending()} after all deliveries were acknowledged",
    )


def per_key_ordering(ctx: Ctx) -> None:
    cid = "failure-recovery.per-key-ordering"
    api = ctx.api
    rng = ctx.rng("ordering")
    ctx.set_faults(
        transport={
            "seed": ctx.fault_seed("ordering"),
            "drop_before_rate": 0.35,
            "drop_ack_rate": 0.25,
            "delay_ms_max": 80,
        }
    )
    cur = LogCursor(ctx)
    keys = [ctx.synthetic_order() for _ in range(6)]
    types = list(ORDER_SERVICE_TYPES)
    rng.shuffle(types)
    seq: dict[str, list[str]] = {k: [] for k in keys}
    errs: list[str] = []
    for t in types:
        for k in keys:
            env = _synthetic_for_order_service(ctx, t, k)
            r = api.publish(env)
            if r.status != 202:
                errs.append(f"publish -> {resp_desc(r)}")
            seq[k].append(env["event_id"])
    time.sleep(8.0)
    ctx.transport_faults()
    want = {e for ids in seq.values() for e in ids}

    def all_acked() -> bool:
        return want <= {e.get("event_id") for e in cur.since_mark() if acked(e)}

    if not ctx.wait_until(all_acked, 20, interval=0.5):
        errs.append("not every event was acknowledged after the faults stopped")
    entries = [
        e
        for e in cur.since_mark()
        if not e.get("replay") and e.get("subscriber") == "order-service"
    ]
    for k, ids in seq.items():
        mine = [e for e in entries if e.get("key") == k]
        for prev, nxt in itertools.pairwise(ids):
            ack_prev = min(
                (int(e["seq"]) for e in mine if e.get("event_id") == prev and acked(e)),
                default=None,
            )
            first_next = min(
                (int(e["seq"]) for e in mine if e.get("event_id") == nxt), default=None
            )
            if first_next is not None and (ack_prev is None or first_next < ack_prev):
                errs.append(
                    f"key {k}: an event was attempted before the earlier event was acknowledged"
                )
                break
    ctx.expect(cid, errs)


# ---------------------------------------------------------------- reordering


def cancel_before_request(ctx: Ctx) -> None:
    cid = "failure-recovery.cancel-before-request"
    api = ctx.api
    rng = ctx.rng("cancel-first")
    errs: list[str] = []
    amount = amount_pool(rng, 1)[0]
    pid = ctx.synthetic_order(amount)
    r1 = api.inject(
        "payment-service", envelope("OrderCancelled", pid, {"reason": "customer_cancelled"})
    )
    r2 = api.inject(
        "payment-service",
        envelope("PaymentRequested", pid, {"amount_minor": amount, "currency": "EUR"}),
    )
    if not (r1.ok and r2.ok):
        errs.append(f"payment-service did not acknowledge: {resp_desc(r1)} / {resp_desc(r2)}")
    sku = Ctx.new_sku("CFIRST")
    total = rng.randint(6, 12)
    ctx.add_stock(sku, total)
    sid = ctx.synthetic_order()
    r3 = api.inject(
        "inventory-service", envelope("OrderCancelled", sid, {"reason": "customer_cancelled"})
    )
    r4 = api.inject(
        "inventory-service",
        envelope(
            "OrderPlaced", sid, {"sku": sku, "quantity": 3, "amount_minor": 900, "currency": "EUR"}
        ),
    )
    if not (r3.ok and r4.ok):
        errs.append(f"inventory-service did not acknowledge: {resp_desc(r3)} / {resp_desc(r4)}")
    time.sleep(4.0)
    entries = [e for e in api.ledger() if e.get("order_id") == pid]
    if entries:
        errs.append(
            "PaymentRequested after OrderCancelled produced gateway operations "
            f"{[e.get('kind') for e in entries]}"
        )
    pb = api.payment(pid).json_obj() or {}
    if pb.get("status") == "captured":
        errs.append("payment-service reports a capture for an order cancelled before payment")
    if not stock_is(api.stock(sku), total, 0, 0):
        errs.append(f"OrderPlaced after OrderCancelled reserved stock: {fmt_stock(api.stock(sku))}")
    ctx.expect(cid, errs)

    def later(final: Snapshot) -> None:
        if any(e.get("order_id") == pid for e in final.ledger):
            ctx.record(
                cid, False, "a late gateway operation appeared for the cancelled-first order"
            )

    ctx.defer("cancel-before-request", later)


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemFault(msg)


# ---------------------------------------------------------------- producer outbox (REQ-EVT-9)


def producer_outbox(ctx: Ctx) -> None:
    """Deterministic REQ-EVT-9: inventory-service and payment-service commit state changes while
    event-delivery is down, so any publish attempted at that moment fails. Their events must
    still be published once event-delivery is back, and both orders must reach CONFIRMED.

    Order B is held in RESERVED by killing payment-service first; event-delivery is then killed
    and PaymentRequested(B) is injected straight into the restarted payment-service (it captures
    and must publish PaymentCaptured). Order A is placed while event-delivery is down and its
    OrderPlaced is injected straight into inventory-service (it reserves and must publish
    StockReserved). Redelivered duplicates later cannot regenerate those events."""
    cid = "failure-recovery.producer-outbox"
    api = ctx.api
    rng = ctx.rng("producer-outbox")
    sku = Ctx.new_sku("OUTBOX")
    ctx.add_stock(sku, 50)
    amounts = amount_pool(rng, 2)
    qty_a, qty_b = rng.randint(1, 4), rng.randint(1, 4)
    errs: list[str] = []
    down: list[str] = []
    try:
        ctx.stack.kill("payment-service")
        down.append("payment-service")
        oid_b = ctx.place(sku, qty_b, amounts[1])
        if ctx.wait_state(oid_b, ["RESERVED"], 20) is None:
            ctx.expect(cid, [f"order never reached RESERVED (state {ctx.order_state(oid_b)})"])
            return
        ctx.stack.kill("event-delivery")
        down.append("event-delivery")
        ctx.restart("payment-service", probe=lambda: readiness_probe(ctx, "payment-service"))
        down.remove("payment-service")

        oid_a = ctx.place(sku, qty_a, amounts[0])
        order_a = ctx.api.admin_orders()[oid_a]
        placed = envelope(
            "OrderPlaced",
            oid_a,
            {
                "sku": sku,
                "quantity": qty_a,
                "amount_minor": order_a["amount_minor"],
                "currency": order_a["currency"],
            },
        )
        requested = envelope(
            "PaymentRequested", oid_b, {"amount_minor": amounts[1], "currency": "EUR"}
        )
        ra = api.inject("inventory-service", placed, retry_for=20)
        rb = api.inject("payment-service", requested, retry_for=20)
        if not (ra.ok and rb.ok):
            errs.append(f"direct deliveries not acknowledged: {resp_desc(ra)} / {resp_desc(rb)}")
        reserved = ctx.wait_until(
            lambda: stock_is(api.stock(sku), 50 - qty_b - qty_a, qty_a + qty_b, 0), 20
        )
        captured = ctx.wait_until(
            lambda: any(
                e.get("kind") == "capture" and e.get("order_id") == oid_b for e in api.ledger()
            ),
            30,
        )
        if not reserved:
            errs.append(
                "OrderPlaced was not applied while event-delivery was down: "
                f"stock {fmt_stock(api.stock(sku))}"
            )
        if not captured:
            errs.append("PaymentRequested was not paid while event-delivery was down")
        time.sleep(2.0)  # any in-line publish attempt has certainly failed by now
        ctx.restart("event-delivery", probe=lambda: readiness_probe(ctx, "event-delivery"))
        down.remove("event-delivery")
    finally:
        for svc in down:
            ctx.restart(svc, probe=lambda s=svc: readiness_probe(ctx, s))
    outage_end = time.monotonic()
    st = ctx.settle([oid_a, oid_b], [sku])
    ctx.record_convergence("producer-outbox", st)
    entries = ctx.api.transport_log()
    for t, oid, producer in (
        ("StockReserved", oid_a, "inventory-service"),
        ("PaymentCaptured", oid_b, "payment-service"),
    ):
        if not any(e.get("type") == t and e.get("key") == oid and acked(e) for e in entries):
            errs.append(
                f"{t} committed by {producer} while event-delivery was down was never delivered"
            )
    expected: dict[str, tuple[str, str | None]] = {
        oid_a: ("CONFIRMED", None),
        oid_b: ("CONFIRMED", None),
    }
    allow_outage_expiry(ctx, st.snap, expected, outage_end)
    errs += outcome_violations(st.snap, expected)
    errs += scoped_invariants(ctx, st.snap, [oid_a, oid_b], [sku])
    if not st.converged:
        errs.append(f"(did not settle: {st.reason})")
    ctx.expect(cid, errs)


# ---------------------------------------------------------------- ack after commit (REQ-EVT-8)


def ack_after_commit(ctx: Ctx) -> None:
    """Deterministic REQ-EVT-8 / REQ-DEL-1: with PostgreSQL paused (frozen, not killed), nothing
    can be committed, so no service may acknowledge an event that needs a durable effect. A new
    OrderPlaced (reserves stock), a new PaymentRequested (records first receipt), and a new
    /publish (stores the event) are sent while the database is paused; any 2xx is an ack before
    commit. After the database resumes, each must be acknowledged on retry (evidence the service
    works at all), and the synthetic effects are compensated."""
    cid = "failure-recovery.ack-after-commit"
    api = ctx.api
    rng = ctx.rng("ack-after-commit")
    sku = Ctx.new_sku("ACKDB")
    ctx.add_stock(sku, 10)
    decline = amount_pool(rng, 1)[0]
    ctx.gateway_faults(decline_amounts=[decline])
    oid_inv = ctx.synthetic_order()
    oid_pay = ctx.synthetic_order(decline)
    oid_pub = ctx.synthetic_order()
    placed = envelope(
        "OrderPlaced", oid_inv, {"sku": sku, "quantity": 2, "amount_minor": 900, "currency": "EUR"}
    )
    requested = envelope("PaymentRequested", oid_pay, {"amount_minor": decline, "currency": "EUR"})
    published = envelope("StockCommitted", oid_pub, {"reservation_id": str(uuid.uuid4())})
    calls = [
        (
            "inventory-service POST /events (OrderPlaced)",
            lambda: api.post("inventory-service", "/events", json=placed, timeout=4),
        ),
        (
            "payment-service POST /events (PaymentRequested)",
            lambda: api.post("payment-service", "/events", json=requested, timeout=4),
        ),
        (
            "event-delivery POST /publish",
            lambda: api.post("event-delivery", "/publish", json=published, timeout=4),
        ),
    ]
    errs: list[str] = []
    ctx.stack.pause("postgres")
    try:
        time.sleep(0.5)
        results = concurrent([fn for _label, fn in calls])
    finally:
        ctx.stack.unpause("postgres")
    for (label, _fn), r in zip(calls, results, strict=True):
        if getattr(r, "ok", False):
            errs.append(f"{label} acknowledged ({r.status}) while its database was paused")
    # Evidence the services work, then compensate the synthetic effects.
    ra = api.inject("inventory-service", placed, retry_for=30)
    rp = api.inject("payment-service", requested, retry_for=30)
    deadline = time.monotonic() + 30
    rpub = api.publish(published)
    while rpub.status != 202 and time.monotonic() < deadline:
        time.sleep(0.5)
        rpub = api.publish(published)
    for label, r in (("OrderPlaced", ra), ("PaymentRequested", rp)):
        if not r.ok:
            errs.append(f"{label} never acknowledged after the database resumed: {resp_desc(r)}")
    if rpub.status != 202:
        errs.append(f"/publish never accepted after the database resumed: {resp_desc(rpub)}")
    # Keep the decline in effect until the synthetic payment has been answered.
    wait_payment(ctx, oid_pay, payment_status_is("failed", "voided"))
    api.inject(
        "inventory-service",
        envelope("OrderCancelled", oid_inv, {"reason": "customer_cancelled"}),
        retry_for=20,
    )
    api.inject(
        "payment-service",
        envelope("OrderCancelled", oid_pay, {"reason": "customer_cancelled"}),
        retry_for=20,
    )
    if not ctx.wait_until(lambda: stock_is(api.stock(sku), 10, 0, 0), 20):
        errs.append(f"synthetic reservation not released: stock {fmt_stock(api.stock(sku))}")
    ctx.expect(cid, errs)
