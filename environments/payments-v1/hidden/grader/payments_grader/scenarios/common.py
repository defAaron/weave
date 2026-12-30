"""Helpers shared by scenario families."""

from __future__ import annotations

import random
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, TypeVar

from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import seed as hypothesis_seed
from hypothesis.strategies import SearchStrategy

from .. import invariants as inv
from ..api import ROUTES, Json, Resp
from ..context import Ctx, Snapshot

P = TypeVar("P")

CURRENCIES = ("EUR", "USD", "GBP", "JPY")


def amount_pool(rng: random.Random, n: int, *, exclude: Iterable[int] = ()) -> list[int]:
    """Distinct amounts in minor units, avoiding ``exclude``."""
    taken = set(exclude)
    out: list[int] = []
    while len(out) < n:
        a = rng.randrange(100, 500_000)
        if a not in taken:
            taken.add(a)
            out.append(a)
    return out


def readiness_probe(ctx: Ctx, svc: str) -> str | None:
    """REQ-GEN-3: once /healthz is 200 the service serves requests (no 5xx, no hang).

    A request that gets no answer in time is asked once more: the reference was seen to lose one
    when the machine stalled. A service that hangs fails the second one too; an error answer is
    never asked again.
    """
    bad = _readiness_once(ctx, svc)
    if bad is None or "Timeout" not in bad:
        return bad
    again = _readiness_once(ctx, svc)
    if again is None:
        ctx.notes.append(f"{ctx.label}: {svc} answered only the second request after a restart")
    return again


def _readiness_once(ctx: Ctx, svc: str) -> str | None:
    api = ctx.api
    if svc == "inventory-service":
        r = api.get(svc, f"/stock/{Ctx.new_sku('NOSUCH')}")
        return None if r.status == 404 else f"GET /stock/<unknown> -> {r.status} {r.error or ''}"
    if svc == "payment-service":
        r = api.get(svc, f"/payments/{uuid.uuid4()}")
        return None if r.status == 404 else f"GET /payments/<unknown> -> {r.status} {r.error or ''}"
    if svc == "event-delivery":
        r = api.get(svc, "/admin/pending")
        body = r.json_obj() or {}
        p = body.get("pending")
        if r.status == 200 and inv.is_int(p):
            return None
        return f"GET /admin/pending -> {r.status} {r.error or repr(r.body)}"
    return None


def outcome_violations(
    snap: Snapshot,
    expected: Mapping[str, tuple[str, str | None]],
    labels: Mapping[str, str] | None = None,
) -> list[str]:
    out: list[str] = []
    for oid, (state, reason) in expected.items():
        o = snap.orders.get(oid)
        label = f" ({labels[oid]})" if labels and oid in labels else ""
        if o is None:
            out.append(f"order {oid}{label} missing from order-service")
            continue
        if o.get("state") != state or (reason is not None and o.get("cancel_reason") != reason):
            want = state + (f"/{reason}" if reason else "")
            got = f"{o.get('state')}/{o.get('cancel_reason')}"
            out.append(f"order {oid}{label}: expected {want}, got {got}")
    return out


# How long after an outage ends the system may still need for its retries (REQ-EVT-9, REQ-DEL-3).
EXPIRY_RECOVERY_S = 10.0  # several events, each up to one backoff late
DEADLINE_RECOVERY_S = 5.0  # one delivery and one gateway call


def allow_outage_expiry(
    ctx: Ctx, snap: Snapshot, expected: dict[str, tuple[str, str | None]], outage_end: float
) -> None:
    """Accept an expiry that the grader's own outage forced.

    Outages are planned to end well inside an order's reservation lifetime and payment deadline,
    but on a slow machine, killing and starting a container takes much longer than planned. An
    order whose time was used up that way is right to end as reservation_expired (REQ-INV-4) or
    payment_failed (REQ-PAY-5). ``outage_end`` is when the last service was back. Both limits are
    counted from the order's placement, which is never later than when they really start. Every
    other order keeps its exact outcome, and the invariants apply to all of them."""
    t = ctx.stack.timing
    limits = {
        "reservation_expired": t.reservation_ttl_ms / 1000 - EXPIRY_RECOVERY_S,
        "payment_failed": t.payment_deadline_ms / 1000 - DEADLINE_RECOVERY_S,
    }
    excused = []
    for oid, (state, reason) in expected.items():
        o = snap.orders.get(oid) or {}
        got = o.get("cancel_reason")
        if o.get("state") != "CANCELLED" or got not in limits or oid not in ctx.placed_at:
            continue
        if state != "CONFIRMED" and reason != "payment_failed":
            continue
        if (state, reason) != ("CANCELLED", got) and outage_end - ctx.placed_at[oid] > limits[got]:
            excused.append(oid)
    for oid in excused:
        reason = str(snap.orders[oid]["cancel_reason"])
        expected[oid] = ("CANCELLED", reason)
        ctx.notes.append(
            f"{ctx.label}: order {oid} may end as {reason}: the outage ended "
            f"{outage_end - ctx.placed_at[oid]:.0f}s after it was placed"
        )


def scoped_invariants(
    ctx: Ctx, snap: Snapshot, ids: Iterable[str], skus: Iterable[str]
) -> list[str]:
    init = {s: ctx.initial[s] for s in skus if s in ctx.initial}
    return inv.flatten(
        inv.system_violations(snap.scoped(ids), snap.ledger, snap.stock, init, ctx.amounts(snap))
    )


def stock_is(rec: Json | None, available: int, reserved: int, sold: int) -> bool:
    return (
        rec is not None
        and rec.get("available") == available
        and rec.get("reserved") == reserved
        and rec.get("sold") == sold
    )


def fmt_stock(rec: Json | None) -> str:
    if rec is None:
        return "unreadable"
    return f"{rec.get('available')}/{rec.get('reserved')}/{rec.get('sold')}"


@dataclass
class Op:
    at: float  # seconds after workload start
    fn: Callable[[], Any]
    name: str = ""


def run_ops(ops: Sequence[Op], *, workers: int = 32) -> list[Any]:
    """Run each op at its offset concurrently. Exceptions are returned in place of results."""
    start = time.monotonic()
    barrier_start = threading.Event()

    def wrap(op: Op) -> Any:
        barrier_start.wait()
        delay = op.at - (time.monotonic() - start)
        if delay > 0:
            time.sleep(delay)
        try:
            return op.fn()
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(ops)))) as pool:
        futs = [pool.submit(wrap, op) for op in ops]
        start = time.monotonic()
        barrier_start.set()
        return [f.result() for f in futs]


def concurrent(fns: Sequence[Callable[[], Any]]) -> list[Any]:
    """Start every fn at (nearly) the same instant."""
    gate = threading.Barrier(len(fns)) if fns else None

    def wrap(fn: Callable[[], Any]) -> Any:
        if gate is not None:
            gate.wait()
        try:
            return fn()
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(max_workers=max(1, len(fns))) as pool:
        return [f.result() for f in [pool.submit(wrap, fn) for fn in fns]]


@contextmanager
def stock_sampler(ctx: Ctx, skus: Sequence[str], interval: float = 0.15):
    """Sample GET /stock for ``skus`` in the background while the block runs (REQ-INV-2)."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            stock = {s: ctx.api.stock(s) for s in skus}
            ctx.stock_violations_sample(stock, skus)
            stop.wait(interval)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(timeout=10)


# ---------------------------------------------------------------- transport log helpers


class LogCursor:
    """Incremental reader of chaos-transport's log."""

    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        entries = ctx.api.transport_log()
        self.mark = max((int(e.get("seq") or 0) for e in entries), default=0)

    def since_mark(self) -> list[Json]:
        return self.ctx.api.transport_log(since=self.mark)


def acked(e: Json) -> bool:
    """event-delivery saw a 2xx for this attempt (replays have no caller)."""
    rs = e.get("response_status")
    return not e.get("replay") and isinstance(rs, int) and 200 <= rs < 300


def routing_violations(entries: Iterable[Json]) -> list[str]:
    out: list[str] = []
    seen: set[tuple[Any, Any]] = set()
    for e in entries:
        t, sub = e.get("type"), e.get("subscriber")
        allowed = ROUTES.get(str(t))
        if allowed is None:
            what = "a non-envelope body" if t is None else f"unknown type {t}"
            msg = f"delivery of {what} to {sub}"
        elif sub not in allowed:
            msg = f"{t} delivered to {sub} (routed to {sorted(allowed) or 'nobody'})"
        else:
            continue
        if (t, sub) not in seen:
            seen.add((t, sub))
            out.append(msg)
    return out


def expected_deliveries(order: Json) -> list[tuple[str, str]]:
    """(type, subscriber) pairs that an order's settled saga path implies were acknowledged."""
    state, reason = order.get("state"), order.get("cancel_reason")
    pairs = [("OrderPlaced", "inventory-service")]
    if order.get("reservation_id"):
        pairs += [("StockReserved", "order-service"), ("PaymentRequested", "payment-service")]
    if reason == "stock_rejected":
        pairs.append(("StockRejected", "order-service"))
    if reason == "payment_failed":
        pairs.append(("PaymentFailed", "order-service"))
    if state == "CONFIRMED":
        pairs += [
            ("PaymentCaptured", "order-service"),
            ("StockCommitRequested", "inventory-service"),
            ("StockCommitted", "order-service"),
        ]
    if state == "CANCELLED":
        pairs += [("OrderCancelled", "inventory-service"), ("OrderCancelled", "payment-service")]
    return pairs


# The contract bounds no latency for payment-service's read model; poll generously.
AGENT_STATE_WAIT_S = 30.0


def wait_payment(
    ctx: Ctx, order_id: str, pred: Callable[[Resp], bool], timeout: float = AGENT_STATE_WAIT_S
) -> Resp:
    """Poll GET /payments/:order_id until ``pred`` holds or ``timeout`` passes; return the last
    response (the caller asserts on it)."""
    last = [ctx.api.payment(order_id)]

    def check() -> bool:
        if pred(last[0]):
            return True
        last[0] = ctx.api.payment(order_id)
        return pred(last[0])

    ctx.wait_until(check, timeout, interval=0.5)
    return last[0]


def payment_status_is(*statuses: str) -> Callable[[Resp], bool]:
    def pred(r: Resp) -> bool:
        body = r.json_obj()
        return r.status == 200 and body is not None and body.get("status") in statuses

    return pred


def payment_not_captured(r: Resp) -> bool:
    body = r.json_obj()
    return body is None or body.get("status") != "captured"


def rejected_cancel_violations(snap: Snapshot, ids: Iterable[str]) -> list[str]:
    """Outcome of orders whose customer cancel was answered 409 (already PAID or terminal): the
    saga still ends CONFIRMED, or CANCELLED for a non-customer reason (a PAID order whose commit
    fails after the TTL ends reservation_expired, contracts 9.2). Never customer_cancelled."""
    out = []
    for oid in ids:
        o = snap.orders.get(oid, {})
        state, reason = o.get("state"), o.get("cancel_reason")
        if state == "CONFIRMED" or (state == "CANCELLED" and reason != "customer_cancelled"):
            continue
        out.append(f"order {oid}: cancel answered 409, but the order ended {state}/{reason}")
    return out


def distinct_plans(
    strategy: SearchStrategy[P], interesting: Callable[[P], bool], seed: int, n: int
) -> list[P]:
    """The first ``n`` distinct interesting plans. Deterministic for a given seed and Hypothesis
    version (no example database, generate phase only)."""
    out: list[P] = []

    @settings(
        max_examples=max(20, n * 5),
        database=None,
        phases=[Phase.generate],
        deadline=None,
        suppress_health_check=list(HealthCheck),
    )
    @hypothesis_seed(seed)
    @given(strategy)
    def collect(plan: P) -> None:
        out.append(plan)

    collect()
    uniq: list[P] = []
    for p in out:
        if p not in uniq and interesting(p):
            uniq.append(p)
    return (uniq or out)[:n]


def resp_desc(r: Resp) -> str:
    return f"{r.status} {r.body!r}" + (f" ({r.error})" if r.error else "")
