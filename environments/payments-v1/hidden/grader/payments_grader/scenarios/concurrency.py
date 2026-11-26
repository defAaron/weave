"""Concurrency family: last-unit contention, duplicate-delivery storms, and Hypothesis-generated
interleavings (seeded; Hypothesis is derandomized from the evaluation seed)."""

from __future__ import annotations

import time
from dataclasses import dataclass

from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import seed as hypothesis_seed
from hypothesis import strategies as st

from .. import invariants as inv
from ..api import Resp, envelope
from ..context import Ctx
from .common import (
    Op,
    amount_pool,
    concurrent,
    fmt_stock,
    outcome_violations,
    payment_status_is,
    resp_desc,
    run_ops,
    scoped_invariants,
    stock_is,
    stock_sampler,
    wait_payment,
)


def _begin_sampling(ctx: Ctx) -> None:
    if ctx.stock_samples is None:
        ctx.stock_samples = []


def last_unit(ctx: Ctx) -> None:
    cid = "concurrency.last-unit"
    _begin_sampling(ctx)
    rng = ctx.rng("last-unit")
    one, few = Ctx.new_sku("LAST1"), Ctx.new_sku("LASTN")
    few_stock = rng.randint(3, 5)
    ctx.add_stock(one, 1)
    ctx.add_stock(few, few_stock)
    ctx.set_faults(
        transport={
            "seed": ctx.fault_seed("last-unit"),
            "duplicate_rate": 0.4,
            "replay_delay_ms_max": 1500,
        }
    )
    n1 = rng.randint(5, 8)
    n2 = rng.randint(6, 10)
    q2 = [rng.randint(1, 3) for _ in range(n2)]
    amounts = amount_pool(rng, n1 + n2)
    fns = [lambda a=amounts[i]: ctx.place(one, 1, a) for i in range(n1)]
    fns += [lambda a=amounts[n1 + i], q=q2[i]: ctx.place(few, q, a) for i in range(n2)]
    with stock_sampler(ctx, [one, few]):
        res = concurrent(fns)
        for r in res:
            if isinstance(r, Exception):
                raise r
        ids = [str(r) for r in res]
        time.sleep(3.0)
    ctx.clear_faults()
    st_ = ctx.settle(ids, [one, few])
    snap = st_.snap
    errs: list[str] = []
    group1 = snap.scoped(ids[:n1])
    c1 = sum(1 for o in group1 if o.get("state") == "CONFIRMED")
    r1 = sum(1 for o in group1 if o.get("cancel_reason") == "stock_rejected")
    if c1 != 1 or r1 != n1 - 1:
        errs.append(f"{n1} buyers for the last unit: {c1} CONFIRMED, {r1} stock_rejected")
    if not stock_is(snap.stock.get(one), 0, 0, 1):
        errs.append(f"last-unit stock {fmt_stock(snap.stock.get(one))}, expected 0/0/1")
    errs += inv.undersell_violations(snap.scoped(ids), snap.stock)
    errs += scoped_invariants(ctx, snap, ids, [one, few])
    if not st_.converged:
        errs.append(f"(did not settle: {st_.reason})")
    ctx.expect(cid, errs)


def duplicate_order_placed(ctx: Ctx) -> None:
    cid = "concurrency.duplicate-order-placed"
    _begin_sampling(ctx)
    api = ctx.api
    rng = ctx.rng("dup-placed")
    sku = Ctx.new_sku("DUPRES")
    total = rng.randint(8, 15)
    qty = rng.randint(2, 4)
    ctx.add_stock(sku, total)
    oid = ctx.synthetic_order(1234)
    env = envelope(
        "OrderPlaced", oid, {"sku": sku, "quantity": qty, "amount_minor": 1234, "currency": "EUR"}
    )
    errs: list[str] = []
    with stock_sampler(ctx, [sku]):
        res = concurrent(
            [lambda: api.post("inventory-service", "/events", json=env) for _ in range(10)]
        )
        for r in res:
            if isinstance(r, Exception) or not r.ok:
                rr = api.inject("inventory-service", env)
                if not rr.ok:
                    errs.append(f"OrderPlaced never acknowledged: {resp_desc(rr)}")
                    break
        held = ctx.wait_until(lambda: stock_is(api.stock(sku), total - qty, qty, 0), 20)
        time.sleep(1.0)
        for _ in range(3):
            api.inject("inventory-service", env)
        time.sleep(1.0)
        now = api.stock(sku)
        if not held or not stock_is(now, total - qty, qty, 0):
            errs.append(
                f"after duplicate OrderPlaced x13 for {qty} units: stock {fmt_stock(now)}, "
                f"expected {total - qty}/{qty}/0"
            )
        cancel = envelope("OrderCancelled", oid, {"reason": "customer_cancelled"})
        concurrent([lambda: api.inject("inventory-service", cancel) for _ in range(3)])
        if not ctx.wait_until(lambda: stock_is(api.stock(sku), total, 0, 0), 20):
            errs.append(
                f"after OrderCancelled stock is {fmt_stock(api.stock(sku))}, expected {total}/0/0"
            )
        api.inject("inventory-service", env)
        time.sleep(1.5)
        if not stock_is(api.stock(sku), total, 0, 0):
            errs.append(
                "a duplicate OrderPlaced after release re-reserved: "
                f"stock {fmt_stock(api.stock(sku))}"
            )
    ctx.expect(cid, errs)


def duplicate_payment_requested(ctx: Ctx) -> None:
    cid = "concurrency.duplicate-payment-requested"
    api = ctx.api
    rng = ctx.rng("dup-pay")
    amount = amount_pool(rng, 1)[0]
    # Slow gateway responses widen the window in which duplicates overlap an in-flight payment.
    ctx.gateway_faults(seed=ctx.fault_seed("dup-pay"), timeout_after_success_rate=0.5, hang_ms=3000)
    oid = ctx.synthetic_order(amount)
    req = envelope("PaymentRequested", oid, {"amount_minor": amount, "currency": "EUR"})
    errs: list[str] = []
    res = concurrent([lambda: api.post("payment-service", "/events", json=req) for _ in range(8)])
    if not any(getattr(r, "ok", False) for r in res):
        rr = api.inject("payment-service", req)
        if not rr.ok:
            errs.append(f"PaymentRequested never acknowledged: {resp_desc(rr)}")

    def captured() -> bool:
        return any(e.get("kind") == "capture" and e.get("order_id") == oid for e in api.ledger())

    if not ctx.wait_until(captured, 30):
        errs.append("no capture for the requested payment within 30 s")
    time.sleep(1.0)
    concurrent([lambda: api.post("payment-service", "/events", json=req) for _ in range(4)])
    time.sleep(3.5)
    m = inv.money_by_order(api.ledger()).get(oid, inv.Money())
    if len(m.authorizations) != 1 or len(m.captures) != 1:
        errs.append(
            f"12 PaymentRequested deliveries: {len(m.authorizations)} authorizations, "
            f"{len(m.captures)} captures (expected 1 and 1)"
        )
    cap = m.captures[0].get("capture_id") if m.captures else None

    def captured_record(r: Resp) -> bool:
        body = r.json_obj() or {}
        return body.get("status") == "captured" and body.get("payment_id") == cap

    # A held capture response is only learned after GATEWAY_TIMEOUT_MS and a same-key retry
    # (REQ-PAY-2); the contract bounds no latency for the read model, so poll generously.
    pb = wait_payment(ctx, oid, captured_record).json_obj() or {}
    if pb.get("status") != "captured" or pb.get("payment_id") != cap:
        errs.append(f"GET /payments: {pb!r}, expected captured with payment_id {cap}")
    cancel = envelope("OrderCancelled", oid, {"reason": "customer_cancelled"})
    concurrent([lambda: api.post("payment-service", "/events", json=cancel) for _ in range(4)])
    api.inject("payment-service", cancel)

    def refunded() -> bool:
        return any(e.get("kind") == "refund" and e.get("order_id") == oid for e in api.ledger())

    ctx.wait_until(refunded, 45)
    time.sleep(2.0)
    ctx.gateway_faults()
    m = inv.money_by_order(api.ledger()).get(oid, inv.Money())
    if len(m.refunds) != 1 or m.net != 0:
        errs.append(f"duplicate OrderCancelled: {len(m.refunds)} refunds, net charge {m.net}")
    pb = wait_payment(ctx, oid, payment_status_is("refunded")).json_obj() or {}
    if pb.get("status") != "refunded":
        errs.append(f"after refund GET /payments status is {pb.get('status')!r}, expected refunded")
    ctx.expect(cid, errs)


# ---------------------------------------------------------------- hypothesis interleavings


@dataclass(frozen=True)
class PlannedOrder:
    sku: int
    qty: int
    declined: bool
    cancel_after_ms: int | None
    start_ms: int


@dataclass(frozen=True)
class Plan:
    stocks: tuple[int, ...]
    orders: tuple[PlannedOrder, ...]


@st.composite
def plans(draw: st.DrawFn) -> Plan:
    n_skus = draw(st.integers(2, 3))
    stocks = tuple(draw(st.lists(st.integers(1, 5), min_size=n_skus, max_size=n_skus)))
    orders = draw(
        st.lists(
            st.builds(
                PlannedOrder,
                sku=st.integers(0, n_skus - 1),
                qty=st.integers(1, 3),
                declined=st.booleans(),
                cancel_after_ms=st.one_of(st.none(), st.integers(0, 2500)),
                start_ms=st.integers(0, 1200),
            ),
            min_size=6,
            max_size=11,
        )
    )
    return Plan(stocks, tuple(orders))


def generate_plans(seed: int, n: int) -> list[Plan]:
    """Deterministic for a given seed and Hypothesis version (no example database, generate
    phase only). The first ``n`` distinct non-trivial plans are used."""
    out: list[Plan] = []

    @settings(
        max_examples=max(20, n * 5),
        database=None,
        phases=[Phase.generate],
        deadline=None,
        suppress_health_check=list(HealthCheck),
    )
    @hypothesis_seed(seed)
    @given(plans())
    def collect(plan: Plan) -> None:
        out.append(plan)

    collect()
    uniq: list[Plan] = []
    for p in out:
        interesting = any(o.cancel_after_ms is not None for o in p.orders) and sum(
            o.qty for o in p.orders
        ) > min(p.stocks)
        if p not in uniq and interesting:
            uniq.append(p)
    return (uniq or out)[:n]


def interleavings(ctx: Ctx) -> None:
    cid = "concurrency.interleavings"
    _begin_sampling(ctx)
    assert ctx.seed is not None
    for k, plan in enumerate(generate_plans(ctx.seed, 2)):
        _run_plan(ctx, cid, k, plan)


def _run_plan(ctx: Ctx, cid: str, k: int, plan: Plan) -> None:
    rng = ctx.rng(f"interleave-{k}")
    skus = [Ctx.new_sku(f"HYP{k}{i}") for i in range(len(plan.stocks))]
    for s, q in zip(skus, plan.stocks, strict=True):
        ctx.add_stock(s, q)
    amounts = amount_pool(rng, len(plan.orders) + 1)
    decline = amounts[-1]
    ctx.set_faults(
        transport={
            "seed": ctx.fault_seed(f"interleave-{k}"),
            "drop_ack_rate": 0.1,
            "duplicate_rate": 0.3,
            "delay_ms_max": 250,
            "replay_delay_ms_max": 2000,
        },
        gateway={
            "seed": ctx.fault_seed(f"interleave-gw-{k}"),
            "timeout_after_success_rate": 0.3,
            "hang_ms": 3000,
            "decline_amounts": [decline],
        },
    )

    def run_one(i: int, o: PlannedOrder) -> tuple[str, int | None]:
        amt = decline if o.declined else amounts[i]
        oid = ctx.place(skus[o.sku], o.qty, amt)
        status = None
        if o.cancel_after_ms is not None:
            time.sleep(o.cancel_after_ms / 1000)
            status = ctx.api.cancel(oid).status
        return oid, status

    ops = [Op(o.start_ms / 1000, lambda i=i, o=o: run_one(i, o)) for i, o in enumerate(plan.orders)]
    with stock_sampler(ctx, skus):
        res = run_ops(ops)
        for r in res:
            if isinstance(r, Exception):
                raise r
        time.sleep(2.0)
    ctx.clear_faults()
    ids = [r[0] for r in res]
    st_ = ctx.settle(ids, skus)
    snap = st_.snap
    errs: list[str] = []
    expected = {}
    for (oid, status), o in zip(res, plan.orders, strict=True):
        if status == 200:
            expected[oid] = ("CANCELLED", "customer_cancelled")
        elif status not in (None, 409):
            errs.append(f"cancel -> {status}, expected 200 or 409")
        elif o.declined:
            got = snap.orders.get(oid, {})
            if got.get("state") != "CANCELLED" or got.get("cancel_reason") not in (
                "payment_failed",
                "stock_rejected",
            ):
                errs.append(
                    f"declined order {oid} ended {got.get('state')}/{got.get('cancel_reason')}"
                )
    errs += outcome_violations(snap, expected)
    errs += scoped_invariants(ctx, snap, ids, skus)
    if not st_.converged:
        errs.append(f"(did not settle: {st_.reason})")
    summary = f"plan {k} (stocks {list(plan.stocks)}, {len(plan.orders)} orders): "
    ctx.expect(cid, errs, prefix=summary)


def conservation_report(ctx: Ctx) -> None:
    samples = list(ctx.stock_samples or [])
    if ctx.stock_readings == 0:
        samples.append("no stock reading could be taken (GET /stock never answered 200)")
    ctx.expect("concurrency.stock-conservation", samples)
    ctx.stock_samples = None
