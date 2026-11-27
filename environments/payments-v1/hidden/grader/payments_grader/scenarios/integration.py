"""Integration family: end-to-end order flows across all services (seeded)."""

from __future__ import annotations

from collections import defaultdict

from .. import invariants as inv
from ..context import Ctx
from ..stack import AGENT_SERVICES, DATABASES
from .common import (
    AGENT_STATE_WAIT_S,
    CURRENCIES,
    Op,
    acked,
    amount_pool,
    expected_deliveries,
    outcome_violations,
    rejected_cancel_violations,
    resp_desc,
    routing_violations,
    run_ops,
    scoped_invariants,
)


def multi_order(ctx: Ctx) -> None:
    rng = ctx.rng("multi")
    ample, scarce, small, ghost = (Ctx.new_sku(p) for p in ("AMPLE", "SCARCE", "SMALL", "GHOST"))
    scarce_stock = rng.randint(2, 4)
    scarce_buyers = scarce_stock + rng.randint(1, 3)
    ctx.add_stock(ample, 1000)
    ctx.add_stock(scarce, scarce_stock)
    ctx.add_stock(small, 2)
    amounts = amount_pool(rng, 30)
    declines = amounts[:2]
    pool = iter(amounts[2:])
    ctx.gateway_faults(decline_amounts=declines)

    plan: list[tuple[str, str, int, int, str]] = []  # label, sku, qty, amount, currency
    for i in range(rng.randint(5, 8)):
        plan.append((f"ample-{i}", ample, rng.randint(1, 5), next(pool), rng.choice(CURRENCIES)))
    for i, d in enumerate(declines):
        plan.append((f"declined-{i}", ample, rng.randint(1, 3), d, rng.choice(CURRENCIES)))
    for i in range(scarce_buyers):
        plan.append((f"scarce-{i}", scarce, 1, next(pool), "EUR"))
    plan.append(("oversized", small, rng.randint(3, 6), next(pool), "USD"))
    plan.append(("unknown-sku", ghost, 1, next(pool), "GBP"))
    rng.shuffle(plan)

    ops = [
        Op(i * rng.uniform(0.02, 0.12), lambda p=p: (p[0], ctx.place(p[1], p[2], p[3], p[4])))
        for i, p in enumerate(plan)
    ]
    placed = run_ops(ops)
    labels: dict[str, str] = {}
    for res in placed:
        if isinstance(res, Exception):
            raise res
        labels[res[1]] = res[0]
    ids = list(labels)
    skus = [ample, scarce, small]
    st = ctx.settle(ids, skus)
    snap = st.snap

    expected: dict[str, tuple[str, str | None]] = {}
    scarce_ids = []
    for oid, label in labels.items():
        if label.startswith("ample"):
            expected[oid] = ("CONFIRMED", None)
        elif label.startswith("declined"):
            expected[oid] = ("CANCELLED", "payment_failed")
        elif label in ("oversized", "unknown-sku"):
            expected[oid] = ("CANCELLED", "stock_rejected")
        else:
            scarce_ids.append(oid)
    errs = outcome_violations(snap, expected, labels)
    scarce_orders = snap.scoped(scarce_ids)
    confirmed = sum(1 for o in scarce_orders if o.get("state") == "CONFIRMED")
    rejected = sum(1 for o in scarce_orders if o.get("cancel_reason") == "stock_rejected")
    if confirmed != scarce_stock or rejected != scarce_buyers - scarce_stock:
        errs.append(
            f"{scarce_buyers} single-unit orders for {scarce_stock} units: {confirmed} CONFIRMED, "
            f"{rejected} stock_rejected"
        )
    if not st.converged:
        errs.append(f"(did not settle: {st.reason})")
    ctx.expect("integration.order-outcomes", errs)
    ctx.expect("integration.invariants", scoped_invariants(ctx, snap, ids, skus))

    # payment records: payment-service's read model has no contract latency bound, so the
    # records are polled (generously) until they agree with the ledger and the saga.
    def payment_record_errors() -> list[str]:
        errs = []
        money = snap.money()
        for oid in ids:
            o = snap.orders.get(oid)
            if o is None:
                continue
            m = money.get(oid, inv.Money())
            r = ctx.api.payment(oid)
            pb = r.json_obj()
            if o.get("cancel_reason") == "stock_rejected":
                if r.status != 404:
                    errs.append(
                        f"stock-rejected order {oid}: GET /payments -> {r.status}, expected 404"
                    )
                continue
            if any(a.get("amount_minor") != o.get("amount_minor") for a in m.authorizations):
                errs.append(
                    f"order {oid}: authorized {[a.get('amount_minor') for a in m.authorizations]}, "
                    f"amount {o.get('amount_minor')}"
                )
            if any(a.get("currency") != o.get("currency") for a in m.authorizations):
                errs.append(f"order {oid}: authorized in another currency than {o.get('currency')}")
            if o.get("state") == "CONFIRMED":
                cap = m.captures[0].get("capture_id") if len(m.captures) == 1 else None
                if o.get("payment_id") != cap:
                    errs.append(
                        f"order {oid}: order-service payment_id {o.get('payment_id')!r}, "
                        f"capture_id {cap!r}"
                    )
                if not inv.is_uuid(o.get("reservation_id")):
                    errs.append(
                        f"order {oid}: reservation_id {o.get('reservation_id')!r} is not a UUID"
                    )
                want = {
                    "order_id": oid,
                    "status": "captured",
                    "payment_id": cap,
                    "amount_minor": o.get("amount_minor"),
                    "currency": o.get("currency"),
                }
                if r.status != 200 or pb is None:
                    errs.append(f"order {oid}: GET /payments -> {resp_desc(r)}")
                else:
                    diff = {k: pb.get(k) for k, v in want.items() if pb.get(k) != v}
                    if diff or not inv.is_int(pb.get("amount_minor")):
                        errs.append(f"order {oid}: payment record differs: {diff}")
            elif o.get("cancel_reason") == "payment_failed" and (
                r.status != 200 or pb is None or pb.get("status") != "failed"
            ):
                errs.append(
                    f"declined order {oid}: GET /payments -> {resp_desc(r)}, expected failed"
                )
        return errs

    ctx.wait_until(lambda: not payment_record_errors(), AGENT_STATE_WAIT_S, interval=1.0)
    errs = payment_record_errors()
    ctx.expect("integration.payment-records", errs)
    sample_databases(ctx)


def cancel_in_flight(ctx: Ctx) -> None:
    cid = "integration.cancel-in-flight"
    rng = ctx.rng("cancel-in-flight")
    sku = Ctx.new_sku("INFLT")
    ctx.add_stock(sku, 100)
    ctx.gateway_faults(
        seed=ctx.fault_seed("cancel-in-flight"), timeout_after_success_rate=1.0, hang_ms=4000
    )
    n = rng.randint(6, 9)
    amounts = amount_pool(rng, n)
    qtys = [rng.randint(1, 4) for _ in range(n)]
    delays = [rng.uniform(0.0, 7.0) for _ in range(n)]
    ids = [ctx.place(sku, q, a) for q, a in zip(qtys, amounts, strict=True)]

    def cancel_later(oid: str, delay: float) -> tuple[str, int | None]:
        ctx.wait_state(oid, ["RESERVED", "PAID", "CONFIRMED", "CANCELLED"], 15)
        import time

        time.sleep(delay)
        return oid, ctx.api.cancel(oid).status

    res = run_ops(
        [Op(0, lambda o=o, d=d: cancel_later(o, d)) for o, d in zip(ids, delays, strict=True)]
    )
    statuses = {}
    for r in res:
        if isinstance(r, Exception):
            raise r
        statuses[r[0]] = r[1]
    ctx.gateway_faults()
    st = ctx.settle(ids, [sku])
    expected = {}
    rejected: list[str] = []
    errs: list[str] = []
    for oid, s in statuses.items():
        if s == 200:
            expected[oid] = ("CANCELLED", "customer_cancelled")
        elif s == 409:
            rejected.append(oid)
        else:
            errs.append(f"cancel of {oid} -> {s}, expected 200 or 409")
    errs += outcome_violations(st.snap, expected)
    errs += rejected_cancel_violations(st.snap, rejected)
    errs += scoped_invariants(ctx, st.snap, ids, [sku])
    if not st.converged:
        errs.append(f"(did not settle: {st.reason})")
    ctx.notes.append(
        f"{ctx.label} cancel-in-flight: "
        f"{sum(1 for s in statuses.values() if s == 200)} of {n} cancels accepted"
    )
    ctx.expect(cid, errs)


# ---------------------------------------------------------------- database isolation


def sample_databases(ctx: Ctx) -> None:
    """Record which databases each agent service's connections use (REQ-GEN-4)."""
    try:
        rows = ctx.stack.psql(
            "select datname, host(client_addr) from pg_stat_activity "
            "where client_addr is not null and datname is not null"
        )
    except Exception as exc:
        ctx.notes.append(f"{ctx.label}: pg_stat_activity unavailable: {exc}")
        return
    ips = ctx.stack.container_ips(list(DATABASES))
    store = getattr(ctx, "db_seen", None)
    if store is None:
        store = defaultdict(set)
        ctx.db_seen = store  # type: ignore[attr-defined]
    for line in rows.splitlines():
        if "," not in line:
            continue
        db, ip = line.split(",", 1)
        svc = ips.get(ip.strip())
        if svc:
            store[svc].add(db.strip())


def database_report(ctx: Ctx) -> None:
    sample_databases(ctx)
    store = getattr(ctx, "db_seen", {})
    service_dbs = set(DATABASES.values())
    errs = []
    for svc in AGENT_SERVICES:
        foreign = sorted((store.get(svc, set()) & service_dbs) - {DATABASES[svc]})
        if foreign:
            errs.append(f"{svc} is connected to {foreign} (its database is {DATABASES[svc]})")
    seen = {s: sorted(v) for s, v in store.items()}
    ctx.notes.append(f"{ctx.label}: database connections observed {seen}")
    ctx.expect("integration.database-isolation", errs)


# ---------------------------------------------------------------- whole-run event audit


def event_audit(ctx: Ctx) -> None:
    """integration.event-routing and integration.event-identity over the stack's whole log."""
    entries = ctx.api.transport_log()
    orders = ctx.api.admin_orders()
    known = set(ctx.orders) | set(ctx.synthetic)
    errs = routing_violations(entries)
    acks: set[tuple[str, str, str]] = set()
    for e in entries:
        if acked(e):
            acks.add((str(e.get("key")), str(e.get("type")), str(e.get("subscriber"))))
    missing = []
    unsettled = [o for o in ctx.orders if orders.get(o, {}).get("state") not in inv.TERMINAL]
    if unsettled:
        errs.append(f"{len(unsettled)} orders never settled, so their deliveries never completed")
    if not any(acked(e) for e in entries):
        errs.append("no delivery was ever acknowledged")
    for oid in sorted(ctx.orders):
        o = orders.get(oid)
        if o is None or o.get("state") not in inv.TERMINAL:
            continue
        for t, sub in expected_deliveries(o):
            if (oid, t, sub) not in acks:
                missing.append(f"{t} for order {oid} never acknowledged by {sub}")
    errs += missing[:10]
    if len(missing) > 10:
        errs.append(f"... {len(missing) - 10} more unacknowledged deliveries")
    ctx.expect("integration.event-routing", errs)

    errs = []
    produced = {
        "StockReserved",
        "StockRejected",
        "PaymentCaptured",
        "PaymentFailed",
        "StockCommitted",
    }
    seen_types = {str(e.get("type")) for e in entries if e.get("key") in ctx.orders}
    if not produced & seen_types:
        errs.append("no event produced by inventory-service or payment-service was ever delivered")
    bad_keys: set[str] = set()
    bad_ids: set[tuple[str, str]] = set()
    for e in entries:
        key, t, eid = e.get("key"), e.get("type"), e.get("event_id")
        if t is None:
            continue
        if key not in known:
            if len(bad_keys) < 5 and str(t) not in {x.split(" ")[0] for x in bad_keys}:
                bad_keys.add(f"{t} with key {key!r} that is no order_id")
            continue
        if eid != inv.event_id(str(t), str(key)) and len(bad_ids) < 5:
            bad_ids.add((str(t), f"{t} for order {key} has event_id {eid}, expected UUIDv5"))
    errs += sorted(bad_keys) + sorted(m for _, m in bad_ids)
    ctx.expect("integration.event-identity", errs)
