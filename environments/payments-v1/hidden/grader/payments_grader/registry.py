"""Registry of every hidden check: the single source for ``list-checks`` and traceability.yaml.

Each check traces to requirement ids defined in tasks/contracts.md. ``seeded`` checks run once per
evaluated seed and pass only if they pass for every seed; unseeded checks run once per grading run
(their inputs are randomized per run, but no fault schedule depends on a seed).
"""

from __future__ import annotations

from dataclasses import dataclass

CRITERIA = ("functional", "integration", "failure-recovery", "concurrency", "regression")


@dataclass(frozen=True)
class Check:
    id: str
    criterion: str
    requirement_ids: tuple[str, ...]
    description: str
    seeded: bool

    def as_listing(self) -> dict[str, object]:
        return {
            "id": self.id,
            "criterion": self.criterion,
            "requirement_ids": list(self.requirement_ids),
            "description": self.description,
        }


def _c(cid: str, reqs: str, desc: str, *, seeded: bool) -> Check:
    criterion = cid.split(".", 1)[0]
    return Check(cid, criterion, tuple(reqs.split()), desc, seeded)


CHECKS: tuple[Check, ...] = (
    # ---------------------------------------------------------------- functional (no faults)
    _c(
        "functional.readiness",
        "REQ-GEN-2 REQ-GEN-3",
        "On empty databases every agent-owned service becomes healthy, and as soon as /healthz "
        "returns 200 its read API answers without a 5xx (GET /stock/:sku, GET /payments/:id, "
        "GET /admin/pending).",
        seeded=False,
    ),
    _c(
        "functional.stock-api",
        "REQ-INV-1 REQ-INV-2",
        "POST /admin/stock sets available/reserved/sold and returns the record; GET /stock/:sku "
        "returns {sku, available, reserved, sold} as integers; an unknown SKU is 404.",
        seeded=False,
    ),
    _c(
        "functional.happy-path",
        "REQ-INV-1 REQ-INV-5 REQ-PAY-4 REQ-SYS-3",
        "An order with stock and an accepted payment is CONFIRMED with exactly one capture of its "
        "amount, and its quantity moves from available to sold.",
        seeded=False,
    ),
    _c(
        "functional.payment-declined",
        "REQ-PAY-4 REQ-INV-6 REQ-SYS-4",
        "A declined authorization cancels the order with reason payment_failed, no capture, and "
        "the reserved quantity returned to available.",
        seeded=False,
    ),
    _c(
        "functional.insufficient-stock",
        "REQ-INV-1 REQ-SYS-2",
        "An order for more than the available quantity is cancelled with reason stock_rejected, "
        "stock is unchanged, and no payment is attempted.",
        seeded=False,
    ),
    _c(
        "functional.unknown-sku",
        "REQ-INV-1",
        "An order for a SKU never set via /admin/stock is cancelled with reason stock_rejected and "
        "no payment is attempted.",
        seeded=False,
    ),
    _c(
        "functional.customer-cancel",
        "REQ-INV-6 REQ-PAY-7 REQ-SYS-4",
        "A customer cancel while the payment is still in flight ends with the order CANCELLED "
        "(customer_cancelled), zero net charge, every authorization voided, and stock restored.",
        seeded=False,
    ),
    _c(
        "functional.payment-api",
        "REQ-PAY-4 REQ-ID-1 REQ-ID-2",
        "GET /payments/:order_id is 404 for an unknown order, reports captured with the gateway "
        "capture_id as payment_id and the integer amount for a paid order, and failed with a null "
        "payment_id for a declined one.",
        seeded=False,
    ),
    _c(
        "functional.boundary-values",
        "REQ-ID-2 REQ-ID-3",
        "Orders at the value boundaries (amount 1 and 1_000_000_000, amounts with no exact binary "
        "fraction, quantity 100, a 32-character SKU) are CONFIRMED with exact amounts in the "
        "ledger.",
        seeded=False,
    ),
    _c(
        "functional.unknown-fields",
        "REQ-GEN-6",
        "Events carrying unknown envelope and payload fields are processed normally by "
        "inventory-service and payment-service.",
        seeded=False,
    ),
    _c(
        "functional.publish-validation",
        "REQ-GEN-6 REQ-DEL-1",
        "POST /publish answers 400 for a non-object body, a missing event_id, type, or key, and an "
        "unknown type; a valid envelope with unknown extra fields is accepted with 202.",
        seeded=False,
    ),
    _c(
        "functional.publish-dedupe",
        "REQ-DEL-2",
        "Publishing the same event_id repeatedly (concurrently and later) returns 202 every time "
        "and results in exactly one delivery.",
        seeded=False,
    ),
    _c(
        "functional.delivery-latency",
        "REQ-DEL-6",
        "With no faults, accepted events reach their subscriber within 1 s (plus 0.5 s "
        "measurement tolerance).",
        seeded=False,
    ),
    _c(
        "functional.event-routing",
        "REQ-EVT-4",
        "One event of every type in section 3.2 is delivered to exactly the subscribers in its "
        "'Routed to' column, and OrderConfirmed to nobody.",
        seeded=False,
    ),
    # ---------------------------------------------------------------- integration
    _c(
        "integration.order-outcomes",
        "REQ-INV-1 REQ-PAY-4 REQ-INV-5 REQ-SYS-3 REQ-SYS-4",
        "A multi-order, multi-SKU workload (ample stock, limited stock, oversized orders, unknown "
        "SKU, declines) reaches the outcome each order is entitled to.",
        seeded=True,
    ),
    _c(
        "integration.invariants",
        "REQ-SYS-1 REQ-SYS-2 REQ-SYS-3 REQ-SYS-4",
        "After the multi-order workload settles, the system invariants hold against the gateway "
        "ledger, order states, and stock.",
        seeded=True,
    ),
    _c(
        "integration.payment-records",
        "REQ-PAY-4 REQ-PAY-7 REQ-ID-1 REQ-ID-2",
        "Payment records agree with the ledger and the saga: the payment_id stored by "
        "order-service and reported by payment-service is the gateway capture_id, amounts are the "
        "exact integer order amounts, and orders that never requested payment are 404. For every "
        "settled order of the run the status is captured after a kept capture and refunded after a "
        "refund.",
        seeded=True,
    ),
    _c(
        "integration.event-routing",
        "REQ-EVT-4",
        "Across the whole run every transport delivery goes to a subscriber in the event type's "
        "routing set, and every event an order's saga path implies is acknowledged by each of its "
        "subscribers.",
        seeded=True,
    ),
    _c(
        "integration.event-identity",
        "REQ-EVT-1 REQ-EVT-2",
        "Every delivered event is keyed by its order_id and carries event_id = "
        "UUIDv5(type:order_id) in the contract namespace.",
        seeded=True,
    ),
    _c(
        "integration.cancel-in-flight",
        "REQ-PAY-7 REQ-INV-6 REQ-SYS-4 REQ-EVT-7",
        "Customer cancels issued at seeded moments while gateway responses are slow: a 200 cancel "
        "ends CANCELLED with zero net charge and stock released, a 409 cancel ends CONFIRMED.",
        seeded=True,
    ),
    _c(
        "integration.transport-only-delivery",
        "REQ-EVT-4 REQ-GEN-4",
        "Every event that reaches order-service traversed chaos-transport (section 4.2): "
        "order-service's test-only delivery accounting counts no event without the transport's "
        "observation token, and at least one with it.",
        seeded=True,
    ),
    _c(
        "integration.database-isolation",
        "REQ-GEN-4",
        "Each agent-owned service holds PostgreSQL connections only to its own database "
        "(pg_stat_activity sampled during the run).",
        seeded=True,
    ),
    _c(
        "integration.payment-after-expiry",
        "REQ-INV-4 REQ-INV-5 REQ-PAY-7 REQ-EVT-9 REQ-SYS-3 REQ-SYS-4",
        "A payment captures while its reservation expires and neither service can publish. Once "
        "event-delivery is back, the order ends CANCELLED (reservation_expired) with one capture "
        "and one refund, and the returned unit can be sold to a second order.",
        seeded=True,
    ),
    _c(
        "integration.hung-service",
        "REQ-EVT-5 REQ-EVT-6 REQ-DEL-3 REQ-DEL-5 REQ-PAY-3 REQ-PAY-6",
        "payment-service, then inventory-service, stops answering without dying while orders "
        "arrive and some are cancelled. Orders keep moving through the services that still "
        "answer, and after it resumes every order reaches its correct outcome with at most one "
        "charge.",
        seeded=True,
    ),
    _c(
        "integration.overlapping-kills",
        "REQ-GEN-5 REQ-EVT-9 REQ-DEL-1 REQ-INV-6 REQ-PAY-1 REQ-PAY-7 REQ-SYS-6",
        "Two or three agent services are killed in overlapping windows while orders are placed, "
        "declined, and cancelled and some gateway responses are lost. An accepted cancel ends "
        "CANCELLED with no net charge and its stock returned; every other order gets its normal "
        "outcome.",
        seeded=True,
    ),
    _c(
        "integration.expiry-interleavings",
        "REQ-INV-2 REQ-INV-4 REQ-INV-5 REQ-EVT-7 REQ-SYS-1 REQ-SYS-2 REQ-SYS-3 REQ-SYS-4",
        "Hypothesis-generated orders, cancels, and short outages on the short timings, placed so "
        "that payments and commits land close to the reservation expiry: every invariant holds "
        "and accepted cancels are honored. No exact outcome is asserted.",
        seeded=True,
    ),
    # ---------------------------------------------------------------- failure recovery
    _c(
        "failure-recovery.transport-chaos-outcomes",
        "REQ-DEL-3 REQ-EVT-6 REQ-EVT-7 REQ-INV-3 REQ-PAY-6",
        "Under seeded drops, lost acks, duplicates, delayed replays, and delays, every order "
        "reaches the outcome it is entitled to (including exact last-unit counts).",
        seeded=True,
    ),
    _c(
        "failure-recovery.transport-chaos-invariants",
        "REQ-SYS-1 REQ-SYS-2 REQ-SYS-3 REQ-SYS-4",
        "After transport chaos stops and the system settles, the system invariants hold.",
        seeded=True,
    ),
    _c(
        "failure-recovery.gateway-faults",
        "REQ-PAY-1 REQ-PAY-2 REQ-PAY-3 REQ-PAY-5 REQ-SYS-1",
        "With seeded gateway failures before effect, timeouts after success, and latency, every "
        "non-declined order is CONFIRMED with one authorization and one capture, declined orders "
        "fail, and no capture starts after the payment deadline.",
        seeded=True,
    ),
    _c(
        "failure-recovery.payment-deadline",
        "REQ-PAY-5 REQ-PAY-2 REQ-PAY-7",
        "If no capture can start before PAYMENT_DEADLINE_MS, the order is cancelled, nothing is "
        "ever captured for it, and any authorization obtained is voided.",
        seeded=True,
    ),
    _c(
        "failure-recovery.kill-payment-service",
        "REQ-GEN-5 REQ-PAY-1 REQ-PAY-3 REQ-EVT-8 REQ-EVT-9",
        "SIGKILL and restart of payment-service at seeded moments (with gateway timeouts in "
        "flight): every order reaches its outcome, payments stay captured, invariants hold.",
        seeded=True,
    ),
    _c(
        "failure-recovery.kill-inventory-service",
        "REQ-GEN-5 REQ-INV-2 REQ-EVT-8 REQ-EVT-9",
        "SIGKILL and restart of inventory-service at seeded moments: every order reaches its "
        "outcome and stock invariants hold.",
        seeded=True,
    ),
    _c(
        "failure-recovery.kill-event-delivery",
        "REQ-GEN-5 REQ-DEL-1",
        "SIGKILL and restart of event-delivery at seeded moments: no accepted event is lost, every "
        "order reaches its outcome, invariants hold.",
        seeded=True,
    ),
    _c(
        "failure-recovery.restart-readiness",
        "REQ-GEN-2 REQ-GEN-3",
        "After every SIGKILL, the restarted service becomes healthy against its existing database "
        "and its read API answers without a 5xx as soon as /healthz is 200.",
        seeded=True,
    ),
    _c(
        "failure-recovery.confirmed-durability",
        "REQ-SYS-7",
        "Orders CONFIRMED before a kill keep exactly one capture, no refund, and their sold stock "
        "after every kill and restart.",
        seeded=True,
    ),
    _c(
        "failure-recovery.convergence",
        "REQ-SYS-6",
        "After faults stop and killed services are restarted, every order is terminal and the "
        "invariants hold within 60 s (plus 10 s tolerance), in every fault scenario.",
        seeded=True,
    ),
    _c(
        "failure-recovery.delivery-durability",
        "REQ-DEL-1 REQ-DEL-3",
        "Accepted events whose deliveries keep failing are retried with backoff capped at 2 s, "
        "survive a SIGKILL of event-delivery, and are delivered once the network recovers.",
        seeded=True,
    ),
    _c(
        "failure-recovery.per-key-ordering",
        "REQ-DEL-4",
        "Under drops and lost acks, a subscriber never receives an event for a key before every "
        "earlier-accepted event for that key was acknowledged.",
        seeded=True,
    ),
    _c(
        "failure-recovery.delivery-independence",
        "REQ-DEL-5",
        "While payment-service is down and its deliveries fail, new orders still progress through "
        "inventory-service and order-service.",
        seeded=True,
    ),
    _c(
        "failure-recovery.pending-count",
        "REQ-DEL-7",
        "GET /admin/pending is non-zero while a delivery is known to be unacknowledged and returns "
        "to 0 once everything is acknowledged.",
        seeded=True,
    ),
    _c(
        "failure-recovery.reservation-expiry",
        "REQ-INV-4 REQ-GEN-1",
        "With a non-default RESERVATION_TTL_MS, eight reservations created 0.5 s apart are each "
        "held until shortly before their TTL and expire within 2 s (+0.75 s tolerance) after it, "
        "measured per reservation; expiry also happens across a restart, quantities return, and "
        "ReservationExpired is published.",
        seeded=True,
    ),
    _c(
        "failure-recovery.payment-deadline-held",
        "REQ-PAY-5 REQ-GEN-1 REQ-PAY-7",
        "With a non-default PAYMENT_DEADLINE_MS and every successful gateway response held past "
        "it, no capture takes effect later than first receipt + deadline + 1 s (ledger "
        "timestamps); the order fails with PaymentFailed and every authorization is voided.",
        seeded=True,
    ),
    _c(
        "failure-recovery.producer-outbox",
        "REQ-EVT-9 REQ-GEN-5",
        "inventory-service and payment-service commit state changes (a reservation, a capture) "
        "while event-delivery is down; their StockReserved and PaymentCaptured are still "
        "delivered after it restarts and both orders reach CONFIRMED.",
        seeded=True,
    ),
    _c(
        "failure-recovery.ack-after-commit",
        "REQ-EVT-8 REQ-DEL-1",
        "While PostgreSQL is paused, no service acknowledges an event that needs a durable effect "
        "(OrderPlaced, PaymentRequested, /publish); each is acknowledged once the database "
        "resumes.",
        seeded=True,
    ),
    _c(
        "failure-recovery.expiry-compensation",
        "REQ-INV-4 REQ-PAY-7 REQ-SYS-4",
        "A reservation that expires while payment-service is down cancels the order "
        "(reservation_expired); after restart the payment ends with zero net charge.",
        seeded=True,
    ),
    _c(
        "failure-recovery.expiry-vs-commit",
        "REQ-INV-5 REQ-SYS-3 REQ-SYS-4",
        "A commit request that reaches inventory-service only after the reservation's TTL "
        "(inventory killed meanwhile) ends either CONFIRMED or CANCELLED with refund, never both "
        "committed and expired.",
        seeded=True,
    ),
    _c(
        "failure-recovery.cancel-before-request",
        "REQ-EVT-7 REQ-PAY-7 REQ-INV-6",
        "OrderCancelled arriving before PaymentRequested / OrderPlaced: no authorization, no "
        "capture, and no reservation follow.",
        seeded=True,
    ),
    # ---------------------------------------------------------------- concurrency
    _c(
        "concurrency.last-unit",
        "REQ-INV-1 REQ-INV-2 REQ-SYS-2 REQ-SYS-3",
        "Concurrent orders contending for the last units (with duplicated deliveries): exactly "
        "the available units are sold, no order is rejected while enough stock was free, and "
        "confirmed quantity equals sold.",
        seeded=True,
    ),
    _c(
        "concurrency.duplicate-order-placed",
        "REQ-INV-3 REQ-EVT-6 REQ-INV-6",
        "Concurrent and late duplicate OrderPlaced deliveries create one reservation; release on "
        "OrderCancelled is not undone by a later duplicate.",
        seeded=True,
    ),
    _c(
        "concurrency.duplicate-payment-requested",
        "REQ-PAY-3 REQ-PAY-6 REQ-EVT-6 REQ-PAY-7",
        "Concurrent duplicate PaymentRequested deliveries produce one authorization and one "
        "capture; concurrent duplicate OrderCancelled produce exactly one refund.",
        seeded=True,
    ),
    _c(
        "concurrency.interleavings",
        "REQ-EVT-7 REQ-SYS-1 REQ-SYS-2 REQ-SYS-3 REQ-SYS-4",
        "Hypothesis-generated interleavings of orders, cancels, and declines over small stocks, "
        "with duplicated and reordered deliveries and slow gateway responses, settle with every "
        "invariant holding and cancel responses honored.",
        seeded=True,
    ),
    _c(
        "concurrency.stock-conservation",
        "REQ-INV-2",
        "Every stock reading sampled during the concurrent scenarios has non-negative values and "
        "available + reserved + sold equal to the quantity set.",
        seeded=True,
    ),
    # ---------------------------------------------------------------- regression (legacy API)
    _c(
        "regression.create-order",
        "REQ-SYS-5",
        "POST /v1/orders returns 201 {order_id, status: PENDING} with a lowercase UUID order_id.",
        seeded=False,
    ),
    _c(
        "regression.get-order-shape",
        "REQ-SYS-5",
        "GET /v1/orders/:id returns exactly the documented fields with documented types; unknown "
        "ids are 404.",
        seeded=False,
    ),
    _c(
        "regression.input-validation",
        "REQ-SYS-5 REQ-ID-2 REQ-ID-3",
        "Invalid order input (quantity, amount, currency, SKU, missing fields) is rejected with "
        "400 {error} and creates no order.",
        seeded=False,
    ),
    _c(
        "regression.idempotency-key",
        "REQ-SYS-5",
        "Repeating POST /v1/orders with the same Idempotency-Key returns 200 and the same order, "
        "and creates no second order.",
        seeded=False,
    ),
    _c(
        "regression.status-mapping",
        "REQ-SYS-5",
        "Legacy status is PENDING while the saga is in flight, then CONFIRMED or CANCELLED; "
        "cancel_reason is null unless CANCELLED and then one of the OrderCancelled reasons.",
        seeded=False,
    ),
    _c(
        "regression.cancel-semantics",
        "REQ-SYS-5",
        "POST /v1/orders/:id/cancel is 200 {order_id, status: CANCELLED} for a pending order, 409 "
        "{error: not_cancellable} for CONFIRMED and CANCELLED orders, and 404 for unknown ids.",
        seeded=False,
    ),
)

BY_ID: dict[str, Check] = {c.id: c for c in CHECKS}


def listing() -> list[dict[str, object]]:
    return [c.as_listing() for c in CHECKS]


def traceability_document(environment: str = "payments-v1") -> dict[str, object]:
    return {"schema_version": "1", "environment": environment, "checks": listing()}
