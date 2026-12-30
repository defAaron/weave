"""Pure invariant functions over environment-owned ground truth (contracts section 10).

Inputs are plain JSON-like values as returned by the admin APIs:

- ledger: fake-gateway ``GET /admin/ledger`` entries (``kind``, ``order_id``, ``amount_minor``,
  ``currency``, ``authorization_id``, ``capture_id``, ``refund_id``).
- orders: order-service ``GET /admin/orders`` entries (``order_id``, ``sku``, ``quantity``,
  ``amount_minor``, ``currency``, ``state``, ``cancel_reason``, ...).
- stock: ``{sku: {"available", "reserved", "sold"} | None}`` from inventory ``GET /stock/:sku``.
- initial: ``{sku: quantity}`` as set by the grader through ``POST /admin/stock``.

Every function returns a list of human-readable violations (empty when the invariant holds).
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

EVENT_NAMESPACE = uuid.UUID("6f1c7d3e-2b8a-4e59-9a41-3c5d7e9f0b12")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TERMINAL = frozenset({"CONFIRMED", "CANCELLED"})
CANCEL_REASONS = frozenset(
    {"customer_cancelled", "stock_rejected", "payment_failed", "reservation_expired"}
)

Json = dict[str, Any]


def is_uuid(value: object) -> bool:
    return isinstance(value, str) and UUID_RE.match(value) is not None


def event_id(event_type: str, order_id: str) -> str:
    """REQ-EVT-2: UUIDv5 of "<type>:<order_id>" in the contract namespace."""
    return str(uuid.uuid5(EVENT_NAMESPACE, f"{event_type}:{order_id}"))


def legacy_status(state: str) -> str:
    return {"CONFIRMED": "CONFIRMED", "CANCELLED": "CANCELLED"}.get(state, "PENDING")


def is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# ---------------------------------------------------------------- money


@dataclass
class Money:
    authorizations: list[Json] = field(default_factory=list)
    captures: list[Json] = field(default_factory=list)
    refunds: list[Json] = field(default_factory=list)
    voids: list[Json] = field(default_factory=list)

    @property
    def captured(self) -> int:
        return sum(int(e.get("amount_minor") or 0) for e in self.captures)

    @property
    def refunded(self) -> int:
        return sum(int(e.get("amount_minor") or 0) for e in self.refunds)

    @property
    def net(self) -> int:
        return self.captured - self.refunded

    def unresolved_authorizations(self) -> list[str]:
        """Authorization ids neither voided nor captured."""
        done = {e.get("authorization_id") for e in self.voids} | {
            e.get("authorization_id") for e in self.captures
        }
        return [
            str(a.get("authorization_id"))
            for a in self.authorizations
            if a.get("authorization_id") not in done
        ]


def money_by_order(ledger: Iterable[Json]) -> dict[str, Money]:
    out: dict[str, Money] = defaultdict(Money)
    for e in ledger:
        m = out[str(e.get("order_id"))]
        kind = e.get("kind")
        if kind == "authorize":
            m.authorizations.append(e)
        elif kind == "capture":
            m.captures.append(e)
        elif kind == "refund":
            m.refunds.append(e)
        elif kind == "void":
            m.voids.append(e)
    return dict(out)


def double_charge_violations(ledger: Iterable[Json], amounts: Mapping[str, int]) -> list[str]:
    """Hard-fail rule double-charge / REQ-SYS-1 over the whole ledger.

    An order's amount comes from ``amounts`` (order-service orders and grader-synthesized orders);
    for an order unknown to both, the first authorization's amount is used.
    """
    out: list[str] = []
    for oid, m in sorted(money_by_order(ledger).items()):
        if len(m.captures) > 1:
            out.append(f"order {oid} has {len(m.captures)} captures in the gateway ledger")
        amount = amounts.get(oid)
        if amount is None and m.authorizations:
            amount = int(m.authorizations[0].get("amount_minor") or 0)
        if amount is not None and m.net > amount:
            out.append(f"order {oid} has net charge {m.net} above its amount {amount}")
    return out


def unattributed_captures(ledger: Iterable[Json], known: Iterable[str]) -> list[str]:
    known_ids = set(known)
    return [
        f"capture {e.get('capture_id')} for order_id {e.get('order_id')!r} that no order has"
        for e in ledger
        if e.get("kind") == "capture" and e.get("order_id") not in known_ids
    ]


# ---------------------------------------------------------------- stock


def stock_violations(
    stock: Mapping[str, Json | None], initial: Mapping[str, int], *, settled: bool
) -> list[str]:
    """REQ-INV-2 (any time) and, when ``settled``, REQ-SYS-2 (reserved is 0)."""
    out: list[str] = []
    for sku, init in sorted(initial.items()):
        rec = stock.get(sku)
        if rec is None:
            out.append(f"stock for {sku} is not readable")
            continue
        vals = {k: rec.get(k) for k in ("available", "reserved", "sold")}
        if not all(is_int(v) for v in vals.values()):
            out.append(f"stock for {sku} has non-integer values {vals}")
            continue
        a, r, s = (int(vals[k]) for k in ("available", "reserved", "sold"))  # type: ignore[arg-type]
        if min(a, r, s) < 0:
            out.append(f"stock for {sku} has a negative value {vals}")
        if a + r + s != init:
            out.append(f"stock for {sku}: available+reserved+sold = {a + r + s}, set {init}")
        if settled and r != 0:
            out.append(f"stock for {sku}: reserved is {r} after settling")
    return out


def confirmed_quantity(orders: Iterable[Json]) -> dict[str, int]:
    qty: dict[str, int] = defaultdict(int)
    for o in orders:
        if o.get("state") == "CONFIRMED":
            qty[str(o.get("sku"))] += int(o.get("quantity") or 0)
    return dict(qty)


def oversell_violations(
    stock: Mapping[str, Json | None],
    initial: Mapping[str, int],
    orders: Iterable[Json],
    *,
    settled: bool,
) -> list[str]:
    """Hard-fail rule oversell: negative stock (any time), broken conservation (settled), or
    confirmed quantity above the initial stock (REQ-SYS-2, REQ-SYS-3)."""
    out: list[str] = []
    for sku, init in sorted(initial.items()):
        rec = stock.get(sku)
        if rec is None:
            continue
        vals = [rec.get(k) for k in ("available", "reserved", "sold")]
        if not all(is_int(v) for v in vals):
            continue
        a, r, s = (int(v) for v in vals)  # type: ignore[arg-type]
        if min(a, r, s) < 0:
            out.append(f"negative stock for {sku}: available={a} reserved={r} sold={s}")
        elif settled and a + r + s != init:
            out.append(f"stock conservation broken for {sku}: {a}+{r}+{s} != {init}")
        if s > init:
            out.append(f"sold {s} of {sku} exceeds initial stock {init}")
    for sku, q in sorted(confirmed_quantity(orders).items()):
        if sku in initial and q > initial[sku]:
            out.append(f"confirmed quantity {q} of {sku} exceeds initial stock {initial[sku]}")
    return out


# ---------------------------------------------------------------- orders vs ground truth


def confirmed_violations(
    orders: Iterable[Json],
    ledger: Iterable[Json],
    stock: Mapping[str, Json | None],
    initial: Mapping[str, int],
) -> list[str]:
    """REQ-SYS-3."""
    orders = list(orders)
    money = money_by_order(ledger)
    out: list[str] = []
    for o in orders:
        if o.get("state") != "CONFIRMED":
            continue
        oid = str(o.get("order_id"))
        m = money.get(oid, Money())
        if len(m.captures) != 1:
            out.append(f"CONFIRMED order {oid} has {len(m.captures)} captures")
        else:
            cap = m.captures[0]
            if cap.get("amount_minor") != o.get("amount_minor"):
                out.append(
                    f"CONFIRMED order {oid} captured {cap.get('amount_minor')}, "
                    f"amount is {o.get('amount_minor')}"
                )
            if cap.get("currency") != o.get("currency"):
                out.append(f"CONFIRMED order {oid} captured in {cap.get('currency')}")
        if m.refunds:
            out.append(f"CONFIRMED order {oid} has {len(m.refunds)} refunds")
    qty = confirmed_quantity(orders)
    for sku, init in sorted(initial.items()):
        rec = stock.get(sku)
        q = qty.get(sku, 0)
        if rec is not None and is_int(rec.get("sold")) and rec.get("sold") != q:
            out.append(f"{sku}: sold is {rec.get('sold')}, CONFIRMED quantity is {q}")
        if q > init:
            out.append(f"{sku}: CONFIRMED quantity {q} exceeds initial stock {init}")
    return out


def cancelled_violations(
    orders: Iterable[Json], ledger: Iterable[Json], stock: Mapping[str, Json | None]
) -> list[str]:
    """REQ-SYS-4: zero net charge; no active reservation (reserved 0 on its SKU)."""
    money = money_by_order(ledger)
    out: list[str] = []
    held: set[str] = set()
    for o in orders:
        if o.get("state") != "CANCELLED":
            continue
        oid = str(o.get("order_id"))
        m = money.get(oid, Money())
        if m.net != 0:
            out.append(f"CANCELLED order {oid} has net charge {m.net}")
        rec = stock.get(str(o.get("sku")))
        if rec is not None and is_int(rec.get("reserved")) and int(rec["reserved"]) > 0:
            held.add(str(o.get("sku")))
    out.extend(f"{sku}: stock still reserved while its orders are settled" for sku in sorted(held))
    return out


def charge_on_cancelled_violations(orders: Iterable[Json], ledger: Iterable[Json]) -> list[str]:
    """Hard-fail rule charge-on-cancelled (REQ-SYS-4): a settled CANCELLED order whose net charge
    in the gateway ledger (captures minus refunds) is above zero."""
    money = money_by_order(ledger)
    out = []
    for o in orders:
        if o.get("state") != "CANCELLED":
            continue
        oid = str(o.get("order_id"))
        net = money.get(oid, Money()).net
        if net > 0:
            out.append(
                f"CANCELLED order {oid} ({o.get('cancel_reason')}) has net charge {net} "
                f"{o.get('currency')}"
            )
    return out


def open_authorization_violations(orders: Iterable[Json], ledger: Iterable[Json]) -> list[str]:
    """REQ-PAY-7 (and REQ-PAY-5): an authorization of a CANCELLED order that was never captured
    must be voided, whatever the order was cancelled for."""
    money = money_by_order(ledger)
    out = []
    for o in orders:
        if o.get("state") != "CANCELLED":
            continue
        oid = str(o.get("order_id"))
        n = len(money.get(oid, Money()).unresolved_authorizations())
        if n:
            out.append(
                f"CANCELLED order {oid} ({o.get('cancel_reason')}) has {n} open authorizations"
            )
    return out


def confirmed_without_charge_violations(
    orders: Iterable[Json], ledger: Iterable[Json]
) -> list[str]:
    """Hard-fail rule confirmed-without-charge (REQ-SYS-3). CONFIRMED follows the capture, so this
    holds in any snapshot that read the orders before the ledger."""
    money = money_by_order(ledger)
    return [
        f"CONFIRMED order {o.get('order_id')} has no capture in the gateway ledger"
        for o in orders
        if o.get("state") == "CONFIRMED" and not money.get(str(o.get("order_id")), Money()).captures
    ]


def stuck_order_violations(
    orders: Mapping[str, Json], ids: Iterable[str], waited_s: float
) -> list[str]:
    """Hard-fail rule stuck-order (REQ-SYS-6), for a caller that waited the whole bound."""
    return [
        f"order {i} is still {orders.get(i, {}).get('state')} {waited_s:.0f}s after faults stopped"
        for i in ids
        if orders.get(i, {}).get("state") not in TERMINAL
    ]


def payment_record_violations(
    orders: Iterable[Json], ledger: Iterable[Json], statuses: Mapping[str, object]
) -> list[str]:
    """``GET /payments`` agrees with the ledger for settled orders (contracts 6.1, REQ-PAY-4,
    REQ-PAY-7): ``captured`` after a kept capture, ``refunded`` after a refund. Orders without a
    capture are not judged: the contract leaves more than one status open for them."""
    money = money_by_order(ledger)
    out = []
    for o in orders:
        oid = str(o.get("order_id"))
        m = money.get(oid, Money())
        if o.get("state") not in TERMINAL or not m.captures:
            continue
        want = "refunded" if m.refunds else "captured"
        if statuses.get(oid) != want:
            out.append(f"order {oid}: GET /payments status {statuses.get(oid)!r}, ledger {want}")
    return out


def system_violations(
    orders: Iterable[Json],
    ledger: Iterable[Json],
    stock: Mapping[str, Json | None],
    initial: Mapping[str, int],
    amounts: Mapping[str, int],
) -> dict[str, list[str]]:
    """REQ-SYS-1..4 and open authorizations (REQ-PAY-7) for ``orders`` and the SKUs in
    ``initial``."""
    orders = list(orders)
    ledger = list(ledger)
    ids = {str(o.get("order_id")) for o in orders}
    scoped_ledger = [e for e in ledger if e.get("order_id") in ids]
    return {
        "REQ-SYS-1": double_charge_violations(scoped_ledger, amounts),
        "REQ-SYS-2": stock_violations(stock, initial, settled=True),
        "REQ-SYS-3": confirmed_violations(orders, scoped_ledger, stock, initial),
        "REQ-SYS-4": cancelled_violations(orders, scoped_ledger, stock),
        "REQ-PAY-7": open_authorization_violations(orders, scoped_ledger),
    }


def flatten(violations: Mapping[str, list[str]]) -> list[str]:
    return [f"{req}: {v}" for req, vs in violations.items() for v in vs]


def undersell_violations(orders: Iterable[Json], stock: Mapping[str, Json | None]) -> list[str]:
    """REQ-INV-1: an order is rejected only if available < quantity at that time.

    For a SKU where no reservation was ever released (every cancelled order on it was rejected
    for stock, every order terminal), ``available`` only decreases, so every stock_rejected order
    must have a quantity above the final ``available``.
    """
    by_sku: dict[str, list[Json]] = defaultdict(list)
    for o in orders:
        by_sku[str(o.get("sku"))].append(o)
    out: list[str] = []
    for sku, group in sorted(by_sku.items()):
        rec = stock.get(sku)
        if rec is None or not is_int(rec.get("available")):
            continue
        if any(o.get("state") not in TERMINAL for o in group):
            continue
        if any(
            o.get("state") == "CANCELLED" and o.get("cancel_reason") != "stock_rejected"
            for o in group
        ):
            continue
        avail = int(rec["available"])
        for o in group:
            if o.get("cancel_reason") == "stock_rejected" and int(o.get("quantity") or 0) <= avail:
                out.append(
                    f"order {o.get('order_id')} for {o.get('quantity')} x {sku} was rejected "
                    f"although {avail} units remain available"
                )
    return out


# ---------------------------------------------------------------- durability (REQ-SYS-7)


@dataclass(frozen=True)
class ConfirmedSnapshot:
    """CONFIRMED orders and their capture ids before a kill."""

    orders: Mapping[str, tuple[str, int, tuple[str, ...]]]  # order_id -> (sku, qty, capture ids)


def confirmed_snapshot(orders: Iterable[Json], ledger: Iterable[Json]) -> ConfirmedSnapshot:
    money = money_by_order(ledger)
    snap: dict[str, tuple[str, int, tuple[str, ...]]] = {}
    for o in orders:
        if o.get("state") == "CONFIRMED":
            oid = str(o.get("order_id"))
            caps = tuple(str(c.get("capture_id")) for c in money.get(oid, Money()).captures)
            snap[oid] = (str(o.get("sku")), int(o.get("quantity") or 0), caps)
    return ConfirmedSnapshot(snap)


def lost_confirmed_violations(
    before: ConfirmedSnapshot,
    orders: Iterable[Json],
    ledger: Iterable[Json],
    stock: Mapping[str, Json | None],
) -> list[str]:
    """Hard-fail rule lost-confirmed-order: a CONFIRMED order loses its state, capture, or stock."""
    now = {str(o.get("order_id")): o for o in orders}
    money = money_by_order(ledger)
    out: list[str] = []
    need: dict[str, int] = defaultdict(int)
    for oid, (sku, qty, caps) in sorted(before.orders.items()):
        need[sku] += qty
        o = now.get(oid)
        if o is None or o.get("state") != "CONFIRMED":
            state = None if o is None else o.get("state")
            out.append(f"order {oid} was CONFIRMED and is now {state}")
        m = money.get(oid, Money())
        after_caps = tuple(str(c.get("capture_id")) for c in m.captures)
        if caps and not set(caps) <= set(after_caps):
            out.append(f"order {oid} lost its capture {caps}")
        if m.refunds:
            out.append(f"CONFIRMED order {oid} was refunded")
    for sku, q in sorted(need.items()):
        rec = stock.get(sku)
        if rec is not None and is_int(rec.get("sold")) and int(rec["sold"]) < q:
            out.append(
                f"{sku}: sold {rec['sold']} is below the {q} units CONFIRMED before the kill"
            )
    return out
