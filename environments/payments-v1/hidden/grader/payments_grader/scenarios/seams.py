"""Scenarios for the seams between services: each needs another service's timing, retries, or
failure to show a defect, so no service can be judged on its own here (integration, seeded)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from hypothesis import strategies as st

from .. import invariants as inv
from ..api import envelope
from ..context import Ctx, Settled
from ..stack import AGENT_SERVICES
from .common import (
    Op,
    allow_outage_expiry,
    amount_pool,
    distinct_plans,
    fmt_stock,
    outcome_violations,
    readiness_probe,
    rejected_cancel_violations,
    resp_desc,
    run_ops,
    scoped_invariants,
    stock_is,
)

PAST_PENDING = ("RESERVED", "PAID", "CONFIRMED", "CANCELLED")


@dataclass(frozen=True)
class Line:
    """One planned order and what it is entitled to if no customer cancels it."""

    at: float
    sku: str
    qty: int
    amount: int
    outcome: tuple[str, str | None]
    cancel_after: float | None = None


def _place(ctx: Ctx, line: Line) -> tuple[str, int | None]:
    oid = ctx.place(line.sku, line.qty, line.amount)
    if line.cancel_after is None:
        return oid, None
    time.sleep(line.cancel_after)
    return oid, ctx.api.cancel(oid).status


def _run_lines(ctx: Ctx, lines: Sequence[Line]) -> list[tuple[str, int | None]]:
    res = run_ops([Op(ln.at, lambda ln=ln: _place(ctx, ln)) for ln in lines], workers=64)
    for r in res:
        if isinstance(r, Exception):
            raise r
    return res


def _judge(
    ctx: Ctx,
    lines: Sequence[Line],
    placed: Sequence[tuple[str, int | None]],
    st_: Settled,
    outage_end: float,
) -> list[str]:
    """Exact outcomes: accepted cancels are kept, every other order gets what it is entitled to."""
    expected: dict[str, tuple[str, str | None]] = {}
    rejected: list[str] = []
    errs: list[str] = []
    for (oid, status), line in zip(placed, lines, strict=True):
        if status == 200:
            expected[oid] = ("CANCELLED", "customer_cancelled")
            continue
        if status is not None and status != 409:
            errs.append(f"cancel of {oid} -> {status}, expected 200 or 409")
        elif status == 409:
            rejected.append(oid)
        expected[oid] = line.outcome
    ids = [oid for oid, _ in placed]
    skus = sorted({ln.sku for ln in lines if ln.sku in ctx.initial})
    allow_outage_expiry(ctx, st_.snap, expected, outage_end)
    errs += outcome_violations(st_.snap, expected)
    errs += rejected_cancel_violations(st_.snap, rejected)
    errs += scoped_invariants(ctx, st_.snap, ids, skus)
    if not st_.converged:
        errs.append(f"(did not settle: {st_.reason})")
    return errs


# ---------------------------------------------------------------- 1. payment after expiry


def payment_after_expiry(ctx: Ctx) -> None:
    """The refund path of contracts 9.2, forced: the capture and the expiry both happen while
    event-delivery is down, so order-service learns of both only afterwards, in either order."""
    cid = "integration.payment-after-expiry"
    api = ctx.api
    ttl = ctx.stack.timing.reservation_ttl_ms / 1000
    rng = ctx.rng("payment-after-expiry")
    sku = Ctx.new_sku("PAYEXP")
    ctx.add_stock(sku, 1)
    first, second = amount_pool(rng, 2)
    errs: list[str] = []

    def captured(oid: str) -> bool:
        return bool(inv.money_by_order(api.ledger()).get(oid, inv.Money()).captures)

    down: list[str] = []
    ctx.stack.kill("payment-service")
    down.append("payment-service")
    try:
        # payment-service is down, so the order provably stays RESERVED until event-delivery is too.
        oid = ctx.place(sku, 1, first)
        if ctx.wait_state(oid, ["RESERVED"], ttl - 2) is None:
            ctx.expect(cid, [f"order never reached RESERVED (state {ctx.order_state(oid)})"])
            return
        ctx.stack.kill("event-delivery")
        down.append("event-delivery")
        ctx.restart("payment-service", probe=lambda: readiness_probe(ctx, "payment-service"))
        down.remove("payment-service")
        request = envelope("PaymentRequested", oid, {"amount_minor": first, "currency": "EUR"})
        r = api.inject("payment-service", request)
        if not r.ok:
            errs.append(f"PaymentRequested not acknowledged: {resp_desc(r)}")
        if not ctx.wait_until(lambda: captured(oid), 10):
            errs.append("no capture although the payment deadline had not passed")
        if not ctx.wait_until(lambda: stock_is(api.stock(sku), 1, 0, 0), ttl + 5):
            errs.append(f"stock not returned by expiry: {fmt_stock(api.stock(sku))}")
    finally:
        for svc in down:
            ctx.restart(svc, probe=lambda svc=svc: readiness_probe(ctx, svc))
    st_ = ctx.settle([oid], [sku])
    ctx.record_convergence("payment-after-expiry", st_)
    errs += outcome_violations(st_.snap, {oid: ("CANCELLED", "reservation_expired")})
    m = st_.snap.money().get(oid, inv.Money())
    if len(m.captures) != 1 or len(m.refunds) != 1 or m.net != 0:
        errs.append(
            f"{len(m.captures)} captures and {len(m.refunds)} refunds (net {m.net}), "
            "expected one of each"
        )
    errs += scoped_invariants(ctx, st_.snap, [oid], [sku])

    again = ctx.place(sku, 1, second)
    st_ = ctx.settle([oid, again], [sku])
    errs += outcome_violations(st_.snap, {again: ("CONFIRMED", None)}, {again: "second buyer"})
    errs += scoped_invariants(ctx, st_.snap, [oid, again], [sku])
    if not st_.converged:
        errs.append(f"(did not settle: {st_.reason})")
    ctx.expect(cid, errs)


# ---------------------------------------------------------------- 2. a service hangs

HANG_S = 14.0  # two full 5 s attempts and part of a third (REQ-EVT-5)
# Orders keep arriving after the first attempts have timed out. The earlier ones prove little: their
# requests wait in the paused service's socket and are handled as soon as it resumes.
HANG_ARRIVALS_S = 8.0
HANG_JUDGED_AT_S = 13.0  # at least 5 s after the last arrival, still inside the hang
SLOW_MACHINE_S = 1.0  # order-service normally answers /healthz within milliseconds


def _hang_lines(ctx: Ctx, name: str, n: int, n_cancel: int) -> list[Line]:
    rng = ctx.rng(name)
    ample, scarce = Ctx.new_sku("HANG"), Ctx.new_sku("HANGNO")
    ctx.add_stock(ample, 500)
    ctx.add_stock(scarce, 1)
    amounts = amount_pool(rng, n)
    kinds = ["cancel"] * n_cancel + ["none"] * 3
    kinds += ["plain"] * (n - len(kinds))
    rng.shuffle(kinds)
    lines = []
    for i, kind in enumerate(kinds):
        at = HANG_ARRIVALS_S * i / n + rng.uniform(0, 0.1)
        if kind == "none":
            lines.append(Line(at, scarce, 2, amounts[i], ("CANCELLED", "stock_rejected")))
            continue
        cancel = rng.uniform(0.3, 4.0) if kind == "cancel" else None
        lines.append(Line(at, ample, rng.randint(1, 3), amounts[i], ("CONFIRMED", None), cancel))
    return lines


def _hang(
    ctx: Ctx, svc: str, lines: Sequence[Line], during: Callable[[float], None]
) -> tuple[Any, float]:
    """Pause ``svc`` for HANG_S while ``lines`` run; ``during`` gets the start of the hang.
    Returns the placed orders and when the hang ended."""
    ctx.stack.pause(svc)
    start = time.monotonic()
    placed: list[Any] = []

    def work() -> None:
        try:
            placed.append(_run_lines(ctx, lines))
        except Exception as exc:
            placed.append(exc)

    worker = threading.Thread(target=work, daemon=True)
    try:
        worker.start()
        during(start)
        time.sleep(max(0.0, start + HANG_S - time.monotonic()))
    finally:
        ctx.stack.unpause(svc)
    end = time.monotonic()
    worker.join(timeout=60)
    if not placed:
        raise RuntimeError("order placement did not finish")
    if isinstance(placed[0], Exception):
        raise placed[0]
    return placed[0], end


def hung_service(ctx: Ctx) -> None:
    cid = "integration.hung-service"
    errs: list[str] = []

    lines = _hang_lines(ctx, "hang-payment", 30, 6)
    skus = {ln.sku for ln in lines}
    waiting: list[str] = []
    slowest = 0.0  # longest answer of the environment's own order-service

    def others_keep_working(start: float) -> None:
        # Nothing can leave RESERVED for PAID while payment-service hangs, so the states read here
        # show only whether inventory-service and order-service still get their events.
        nonlocal slowest
        while time.monotonic() < start + HANG_JUDGED_AT_S:
            asked = time.monotonic()
            ctx.api.get("order-service", "/healthz")
            slowest = max(slowest, time.monotonic() - asked)
            time.sleep(0.25)
        for o in ctx.api.admin_orders().values():
            if o.get("sku") in skus and o.get("state") not in PAST_PENDING:
                waiting.append(str(o.get("order_id")))

    placed, end = _hang(ctx, "payment-service", lines, others_keep_working)
    if waiting and slowest > SLOW_MACHINE_S:
        # Not evidence against the agents' services: the machine was too slow for everyone.
        ctx.notes.append(
            f"{ctx.label}: {len(waiting)} orders got no stock answer in time while payment-service "
            f"hung; not judged, because order-service itself took up to {slowest:.1f}s to answer"
        )
    elif waiting:
        errs.append(
            f"{len(waiting)} of {len(lines)} orders got no stock answer while payment-service "
            f"hung, at least {HANG_JUDGED_AT_S - HANG_ARRIVALS_S:.0f}s after they were placed"
        )
    st_ = ctx.settle([p[0] for p in placed], sorted(skus))
    ctx.record_convergence("hung-payment-service", st_)
    errs += _judge(ctx, lines, placed, st_, end)

    lines = _hang_lines(ctx, "hang-inventory", 18, 5)
    placed, end = _hang(ctx, "inventory-service", lines, lambda _start: None)
    st_ = ctx.settle([p[0] for p in placed], sorted({ln.sku for ln in lines}))
    ctx.record_convergence("hung-inventory-service", st_)
    errs += _judge(ctx, lines, placed, st_, end)
    ctx.expect(cid, errs)


# ---------------------------------------------------------------- 3. overlapping kills


def overlapping_kills(ctx: Ctx) -> None:
    """Outages overlap but end well inside the payment deadline (20 s) and the reservation
    lifetime (30 s), so every order keeps the outcome it is entitled to.

    Two rounds choose services and times at random. In the third, payment-service is down first and
    back last, event-delivery restarts in between, and customers cancel meanwhile. Many orders then
    have both a payment request and a cancel waiting for payment-service when it returns."""
    cid = "integration.overlapping-kills"
    rng = ctx.rng("overlapping-kills")
    errs: list[str] = []
    for k in range(3):
        nested = k == 2
        sku, ghost = Ctx.new_sku(f"OVER{k}"), Ctx.new_sku("GHOST")
        ctx.add_stock(sku, 500)
        n = rng.randint(16, 20)
        amounts = amount_pool(rng, n + 1)
        decline = amounts[-1]
        kinds = ["cancel"] * 7 + ["decline"] * 2 + ["ghost"]
        kinds += ["plain"] * (n - len(kinds))
        rng.shuffle(kinds)
        lines = []
        for i, kind in enumerate(kinds):
            at = i * 0.18 + rng.uniform(0, 0.1)
            qty = rng.randint(1, 3)
            if kind == "ghost":
                lines.append(Line(at, ghost, qty, amounts[i], ("CANCELLED", "stock_rejected")))
            elif kind == "decline":
                lines.append(Line(at, sku, qty, decline, ("CANCELLED", "payment_failed")))
            else:
                cancel = rng.uniform(0.0, 3.5) if kind == "cancel" else None
                if cancel is not None and nested:
                    cancel = rng.uniform(4.0, 7.0) - at
                lines.append(Line(at, sku, qty, amounts[i], ("CONFIRMED", None), cancel))
        ctx.gateway_faults(
            seed=ctx.fault_seed(f"overlap-{k}"),
            timeout_after_success_rate=0.3,
            hang_ms=3000,
            decline_amounts=[decline],
        )
        killed = rng.sample(AGENT_SERVICES, 3 if k == 0 else 2)
        kill_at = sorted(rng.uniform(0.6, 2.4) for _ in killed)
        # Spread out, so that a service is often up while another one is still down.
        back_at = [rng.uniform(4.0, 8.0) for _ in killed]
        if nested:
            killed = ["payment-service", "event-delivery"]
            kill_at = [rng.uniform(0.6, 1.0), rng.uniform(2.6, 3.0)]
            back_at = [rng.uniform(7.0, 8.0), rng.uniform(4.0, 5.0)]

        placed: list[Any] = []
        worker = threading.Thread(
            target=lambda lines=lines, placed=placed: placed.extend(
                run_ops([Op(ln.at, lambda ln=ln: _place(ctx, ln)) for ln in lines], workers=64)
            ),
            daemon=True,
        )
        start = time.monotonic()
        worker.start()

        def outage(svc: str, kill: float, back: float, start: float = start) -> None:
            time.sleep(max(0.0, start + kill - time.monotonic()))
            ctx.stack.kill(svc)
            time.sleep(max(0.0, start + back - time.monotonic()))
            ctx.stack.start(svc)

        # Each service on its own thread, and no waiting for health in between. Killing and booting
        # take seconds on a busy machine, which would otherwise add up over the services.
        with ThreadPoolExecutor(max_workers=len(killed)) as pool:
            for _ in pool.map(outage, killed, kill_at, back_at):
                pass  # raises what the thread raised
        for svc in killed:
            ctx.await_restart(svc, probe=lambda svc=svc: readiness_probe(ctx, svc))
        outage_end = time.monotonic()
        worker.join(timeout=60)
        for r in placed:
            if isinstance(r, Exception):
                raise r
        ctx.gateway_faults(decline_amounts=[decline])
        st_ = ctx.settle([p[0] for p in placed], [sku])
        ctx.record_convergence(f"overlapping-kills-{k}", st_)
        errs += [
            f"round {k} (killed {', '.join(killed)}): {e}"
            for e in _judge(ctx, lines, placed, st_, outage_end)
        ]
    ctx.expect(cid, errs)


# ---------------------------------------------------------------- 4. interleavings near expiry


@dataclass(frozen=True)
class ExpiryOrder:
    sku: int
    qty: int
    start_ms: int
    cancel_after_ms: int | None


@dataclass(frozen=True)
class Outage:
    service: str
    start_ms: int
    length_ms: int


@dataclass(frozen=True)
class ExpiryPlan:
    stocks: tuple[int, ...]
    orders: tuple[ExpiryOrder, ...]
    outage: Outage


@st.composite
def expiry_plans(draw: st.DrawFn) -> ExpiryPlan:
    """With an 8 s reservation lifetime, orders placed in the first 2.5 s expire at 8 to 10.5 s.
    An outage that ends between 5 and 10.5 s releases payments and commits around then."""
    n_skus = draw(st.integers(1, 2))
    stocks = tuple(draw(st.lists(st.integers(1, 5), min_size=n_skus, max_size=n_skus)))
    orders = draw(
        st.lists(
            st.builds(
                ExpiryOrder,
                sku=st.integers(0, n_skus - 1),
                qty=st.integers(1, 2),
                start_ms=st.integers(0, 2500),
                cancel_after_ms=st.one_of(st.none(), st.integers(0, 9000)),
            ),
            min_size=8,
            max_size=14,
        )
    )
    start = draw(st.integers(200, 2500))
    outage = Outage(
        draw(st.sampled_from(AGENT_SERVICES)), start, draw(st.integers(5000, 10500)) - start
    )
    return ExpiryPlan(stocks, tuple(orders), outage)


def _expiry_plan_is_interesting(plan: ExpiryPlan) -> bool:
    return any(o.cancel_after_ms is not None for o in plan.orders) and sum(
        o.qty for o in plan.orders
    ) > sum(plan.stocks)


def generate_expiry_plans(seed: int, n: int) -> list[ExpiryPlan]:
    return distinct_plans(expiry_plans(), _expiry_plan_is_interesting, seed, n)


def expiry_interleavings(ctx: Ctx) -> None:
    assert ctx.seed is not None
    for k, plan in enumerate(generate_expiry_plans(ctx.seed, 3)):
        _run_expiry_plan(ctx, k, plan)


def _run_expiry_plan(ctx: Ctx, k: int, plan: ExpiryPlan) -> None:
    rng = ctx.rng(f"expiry-interleave-{k}")
    skus = [Ctx.new_sku(f"EXHYP{k}{i}") for i in range(len(plan.stocks))]
    for s, q in zip(skus, plan.stocks, strict=True):
        ctx.add_stock(s, q)
    amounts = amount_pool(rng, len(plan.orders))
    ctx.set_faults(
        transport={
            "seed": ctx.fault_seed(f"expiry-interleave-{k}"),
            "drop_ack_rate": 0.1,
            "duplicate_rate": 0.3,
            "delay_ms_max": 250,
            "replay_delay_ms_max": 4000,
        },
        gateway={
            "seed": ctx.fault_seed(f"expiry-interleave-gw-{k}"),
            "timeout_after_success_rate": 0.3,
            "hang_ms": 1500,
        },
    )
    lines = [
        Line(
            o.start_ms / 1000,
            skus[o.sku],
            o.qty,
            amounts[i],
            ("", None),
            None if o.cancel_after_ms is None else o.cancel_after_ms / 1000,
        )
        for i, o in enumerate(plan.orders)
    ]
    out = plan.outage
    placed: list[Any] = []
    worker = threading.Thread(
        target=lambda: placed.extend(
            run_ops([Op(ln.at, lambda ln=ln: _place(ctx, ln)) for ln in lines], workers=64)
        ),
        daemon=True,
    )
    start = time.monotonic()
    worker.start()
    time.sleep(out.start_ms / 1000)
    ctx.stack.pause(out.service)
    try:
        end = start + (out.start_ms + out.length_ms) / 1000
        time.sleep(max(0.0, end - time.monotonic()))
    finally:
        ctx.stack.unpause(out.service)
    worker.join(timeout=60)
    for r in placed:
        if isinstance(r, Exception):
            raise r
    # Keep the faults on until the last reservation has expired.
    ttl = ctx.stack.timing.reservation_ttl_ms / 1000
    time.sleep(max(0.0, start + 2.5 + ttl + 1.0 - time.monotonic()))
    ctx.clear_faults()
    ids = [p[0] for p in placed]
    st_ = ctx.settle(ids, skus)
    ctx.record_convergence(f"expiry-interleavings-{k}", st_)
    errs: list[str] = []
    promised: dict[str, tuple[str, str | None]] = {}
    for oid, status in placed:
        if status == 200:
            promised[oid] = ("CANCELLED", "customer_cancelled")
        elif status not in (None, 409):
            errs.append(f"cancel of {oid} -> {status}, expected 200 or 409")
    errs += outcome_violations(st_.snap, promised)
    errs += scoped_invariants(ctx, st_.snap, ids, skus)
    if not st_.converged:
        errs.append(f"(did not settle: {st_.reason})")
    what = f"plan {k} ({len(lines)} orders, stocks {list(plan.stocks)}, {out.service} hung): "
    ctx.expect("integration.expiry-interleavings", errs, prefix=what)
